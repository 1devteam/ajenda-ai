"""Verify the active runtime consumers use the existing tenant-bound session contract.

Recording SQLite transport tests transaction callbacks, not PostgreSQL RLS or grants.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from backend.db.tenant_session import activate_tenant_session
from backend.domain.assurance_snapshot import AssuranceMetricState
from backend.domain.execution_task import ExecutionTask
from backend.workers import assurance_loop, task_dispatcher, worker_loop
from backend.workers.task_dispatcher import TaskDispatcher, TaskHandlerContext
from backend.workers.worker_loop import WorkerLoop


@pytest.fixture
def recording_factories() -> Iterator[tuple[sessionmaker[Session], sessionmaker[Session], list[tuple[str, str]]]]:
    calls: list[tuple[str, str]] = []
    engines: list[Engine] = []

    def build(label: str) -> sessionmaker[Session]:
        engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=1, max_overflow=0)
        engines.append(engine)

        @event.listens_for(engine, "connect")
        def install(connection: Any, _record: Any) -> None:
            def set_config(_name: str, value: str, local: int) -> str:
                assert local == 1
                calls.append((label, value))
                return value

            connection.create_function("set_config", 3, set_config)

        return sessionmaker(bind=engine, expire_on_commit=False)

    try:
        yield build("primary"), build("vector"), calls
    finally:
        for engine in engines:
            assert isinstance(engine.pool, QueuePool)
            assert engine.pool.checkedout() == 0
            engine.dispose()


def test_claim_heartbeat_start_keep_tenant_after_internal_commits(
    recording_factories: tuple[sessionmaker[Session], sessionmaker[Session], list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary, _, calls = recording_factories
    task_id, lease_id = uuid.uuid4(), uuid.uuid4()

    class RuntimeStub:
        def __init__(self, session: Session, _queue: object) -> None:
            self.session = session

        def claim_next_task(self, *, tenant_id: str, worker_id: str) -> SimpleNamespace:
            assert tenant_id == "tenant-a"
            self.session.execute(text("SELECT 1"))
            self.session.commit()
            return SimpleNamespace(id=task_id, metadata_json={"worker_lease_id": str(lease_id)})

        def heartbeat(self, **_kwargs: Any) -> None:
            self.session.execute(text("SELECT 1"))
            self.session.commit()

        def start_execution(self, **_kwargs: Any) -> None:
            self.session.execute(text("SELECT 1"))
            self.session.commit()

    monkeypatch.setattr(worker_loop, "WorkerRuntimeService", RuntimeStub)
    loop = WorkerLoop(session_factory=primary, queue=cast(Any, object()), worker_id="worker", tenant_id="tenant-a")
    assert loop._claim_and_start_task() == (task_id, lease_id)
    assert calls == [("primary", "tenant-a")] * 3


def test_dispatcher_passes_bound_primary_and_vector_factories_to_handler(
    recording_factories: tuple[sessionmaker[Session], sessionmaker[Session], list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary, vector, calls = recording_factories
    task_id, lease_id = uuid.uuid4(), uuid.uuid4()
    task = ExecutionTask(id=task_id, tenant_id="tenant-a", metadata_json={"task_type": "bound-test"})
    completed: list[uuid.UUID] = []

    def handler(_task: ExecutionTask, context: TaskHandlerContext) -> dict[str, Any]:
        for key in ("session_factory", "vector_session_factory"):
            factory = context[key]  # type: ignore[literal-required]
            with factory() as session:
                session.commit()
                session.execute(text("SELECT 1"))
                with pytest.raises(ValueError, match="cannot change"):
                    activate_tenant_session(session, "tenant-b")
                session.rollback()
                session.execute(text("SELECT 1"))
        return {"handler": "bound-test", "status": "completed"}

    monkeypatch.setitem(task_dispatcher._HANDLER_REGISTRY, "bound-test", handler)
    monkeypatch.setattr(TaskDispatcher, "_load_task", lambda self, task_id: task)
    monkeypatch.setattr(TaskDispatcher, "_heartbeat_loop", lambda self, lease_id, stop: None)
    monkeypatch.setattr(TaskDispatcher, "_complete", lambda self, **kwargs: completed.append(kwargs["lease_id"]))
    monkeypatch.setattr(TaskDispatcher, "_fail", lambda self, **kwargs: pytest.fail(str(kwargs)))
    dispatcher = TaskDispatcher(
        session_factory=primary,
        vector_session_factory=vector,
        queue=cast(Any, object()),
        worker_id="worker",
        tenant_id="tenant-a",
    )
    dispatcher.execute(task_id=task_id, lease_id=lease_id)
    assert completed == [lease_id]
    assert calls == [("primary", "tenant-a")] * 3 + [("vector", "tenant-a")] * 3


def test_assurance_binds_observations_without_binding_roster_or_metrics(
    recording_factories: tuple[sessionmaker[Session], sessionmaker[Session], list[tuple[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary, _, calls = recording_factories
    AssuranceMetricState.__table__.create(primary.kw["bind"])

    class RosterStub:
        def __init__(self, session: Session) -> None:
            self.session = session

        def list_active_tenant_ids(self) -> list[str]:
            self.session.execute(text("SELECT 1"))
            assert calls == []
            return ["tenant-a", "tenant-b"]

    class AssuranceStub:
        def __init__(self, session: Session) -> None:
            self.session = session

        def run_tenant(self, *, tenant_id: str) -> list[Any]:
            self.session.execute(text("SELECT 1"))
            self.session.commit()
            self.session.execute(text("SELECT 1"))
            with pytest.raises(ValueError, match="cannot change"):
                activate_tenant_session(self.session, "foreign")
            return []

    monkeypatch.setattr(assurance_loop, "TenantRepository", RosterStub)
    monkeypatch.setattr(assurance_loop, "ContinuousAssuranceService", AssuranceStub)
    runtime = cast(Any, SimpleNamespace(session_factory=primary))
    assert assurance_loop.run_once(runtime) == 0
    assert calls == [("primary", "tenant-a")] * 2 + [("primary", "tenant-b")] * 2
    with primary() as session:
        metrics = session.get(AssuranceMetricState, 1)
        assert metrics is not None
        assert metrics.tenant_failure_count == 0
        assert calls == [("primary", "tenant-a")] * 2 + [("primary", "tenant-b")] * 2
