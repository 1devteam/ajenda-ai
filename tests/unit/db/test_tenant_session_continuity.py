"""Exercise real SQLAlchemy transaction events with a recording SQL transport.

SQLite's set_config function is a recorder, not a PostgreSQL RLS simulation.
"""

from __future__ import annotations

from collections.abc import Iterator
from inspect import signature
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from backend.app.dependencies.db import get_tenant_db_session
from backend.app.dependencies.services import get_business_profile_repository
from backend.db.session import DatabaseRuntime
from backend.db.tenant_session import activate_tenant_session, bind_tenant_session, open_tenant_session
from backend.db.vector_session import VectorDatabaseRuntime
from backend.services.mission_bridge.worker_run import tenant_aware_dispatcher_session_factory

RecordingEngine = tuple[Engine, list[tuple[str, str, int]]]


@pytest.fixture
def recording_engine() -> Iterator[RecordingEngine]:
    calls: list[tuple[str, str, int]] = []
    engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=1, max_overflow=0)

    @event.listens_for(engine, "connect")
    def install(dbapi_connection: Any, _record: Any) -> None:
        def set_config(name: str, value: str, local: int) -> str:
            calls.append((name, value, local))
            return value

        dbapi_connection.create_function("set_config", 3, set_config)

    try:
        yield engine, calls
    finally:
        engine.dispose()


def test_bound_session_restores_context_after_commit_rollback_and_savepoint(recording_engine: RecordingEngine) -> None:
    engine, calls = recording_engine
    expected = ("app.current_tenant_id", "tenant-a", 1)
    with Session(engine) as session:
        bind_tenant_session(session, "tenant-a")
        assert calls == [expected]
        session.execute(text("SELECT 1"))
        session.commit()
        session.execute(text("SELECT 1"))
        assert calls == [expected] * 2
        with session.begin_nested() as nested:
            session.execute(text("SELECT 1"))
            nested.rollback()
        assert calls == [expected] * 2
        session.rollback()
        session.execute(text("SELECT 1"))
        assert calls == [expected] * 3


def test_bound_session_rejects_foreign_tenant_through_both_helpers(recording_engine: RecordingEngine) -> None:
    engine, calls = recording_engine
    with Session(engine) as session:
        bind_tenant_session(session, "tenant-a")
        session.commit()
        with pytest.raises(ValueError, match="cannot change"):
            bind_tenant_session(session, "tenant-b")
        with pytest.raises(ValueError, match="cannot change"):
            activate_tenant_session(session, "tenant-b")
        assert not session.in_transaction()
        session.execute(text("SELECT 1"))
        assert [call[1] for call in calls] == ["tenant-a", "tenant-a"]


def test_unbound_control_plane_remains_explicit_and_pooled_sessions_do_not_inherit_binding(
    recording_engine: RecordingEngine,
) -> None:
    engine, calls = recording_engine
    with Session(engine) as session:
        bind_tenant_session(session, "tenant-a")
        session.commit()
    with Session(engine) as session:
        session.execute(text("SELECT 1"))
        assert [call[1] for call in calls] == ["tenant-a"]
        activate_tenant_session(session, "tenant-b")
        session.commit()
        session.execute(text("SELECT 1"))
        assert [call[1] for call in calls] == ["tenant-a", "tenant-b"]
        activate_tenant_session(session, "tenant-c")
        assert [call[1] for call in calls] == ["tenant-a", "tenant-b", "tenant-c"]


def test_binding_requires_fresh_session_and_nonempty_identity(recording_engine: RecordingEngine) -> None:
    engine, calls = recording_engine
    with Session(engine) as session:
        with pytest.raises(ValueError, match="required"):
            bind_tenant_session(session, " ")
        session.execute(text("SELECT 1"))
        with pytest.raises(ValueError, match="fresh"):
            bind_tenant_session(session, "tenant-a")
        assert calls == []


@pytest.mark.parametrize("runtime_type", [DatabaseRuntime, VectorDatabaseRuntime])
def test_existing_runtime_scope_retains_binding_and_closes(
    runtime_type: type[DatabaseRuntime] | type[VectorDatabaseRuntime], recording_engine: RecordingEngine
) -> None:
    engine, calls = recording_engine
    runtime = runtime_type.__new__(runtime_type)
    runtime._session_factory = sessionmaker(bind=engine)
    with runtime.tenant_session_context("tenant-a") as session:
        session.commit()
        session.execute(text("SELECT 1"))
    assert [call[1] for call in calls] == ["tenant-a", "tenant-a"]
    assert not session.in_transaction()


def test_profile_repository_uses_existing_tenant_dependency() -> None:
    dependency = signature(get_business_profile_repository).parameters["db"].default
    assert dependency.dependency is get_tenant_db_session


def test_compatibility_factory_keeps_tenant_binding(recording_engine: RecordingEngine) -> None:
    engine, calls = recording_engine
    runtime = SimpleNamespace(session_factory=sessionmaker(bind=engine))
    request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(database_runtime=runtime))))
    factory = tenant_aware_dispatcher_session_factory(request=request, tenant_id="tenant-a")
    with factory() as session:
        session.commit()
        session.execute(text("SELECT 1"))
        assert [call[1] for call in calls] == ["tenant-a", "tenant-a"]
        assert session._ajenda_tenant_id == "tenant-a"  # type: ignore[attr-defined]


@pytest.mark.parametrize("runtime_type", [DatabaseRuntime, VectorDatabaseRuntime])
def test_runtime_closes_session_when_context_activation_fails(
    runtime_type: type[DatabaseRuntime] | type[VectorDatabaseRuntime], recording_engine: RecordingEngine
) -> None:
    engine, _ = recording_engine
    runtime = runtime_type.__new__(runtime_type)
    runtime._session_factory = sessionmaker(bind=engine)

    @event.listens_for(engine, "before_cursor_execute")
    def reject_setting(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if "set_config" in statement:
            raise RuntimeError("tenant setting failed")

    with pytest.raises(RuntimeError, match="tenant setting failed"):
        with runtime.tenant_session_context("tenant-a"):
            pytest.fail("unbound session must not be yielded")
    assert isinstance(engine.pool, QueuePool)
    assert engine.pool.checkedout() == 0


def test_open_tenant_session_binds_fresh_factory_sessions(recording_engine: RecordingEngine) -> None:
    engine, calls = recording_engine
    factory = sessionmaker(bind=engine)
    with open_tenant_session(factory, "tenant-a") as session:
        session.commit()
        session.execute(text("SELECT 1"))
        session.rollback()
        session.execute(text("SELECT 1"))
    with open_tenant_session(factory, "tenant-b") as session:
        session.execute(text("SELECT 1"))
    with factory() as session:
        session.execute(text("SELECT 1"))
    assert [call[1] for call in calls] == ["tenant-a", "tenant-a", "tenant-a", "tenant-b"]
    assert isinstance(engine.pool, QueuePool)
    assert engine.pool.checkedout() == 0


def test_open_tenant_session_closes_failed_binding(recording_engine: RecordingEngine) -> None:
    engine, _ = recording_engine
    factory = sessionmaker(bind=engine)

    @event.listens_for(engine, "before_cursor_execute")
    def reject_setting(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if "set_config" in statement:
            raise RuntimeError("tenant setting failed")

    with pytest.raises(RuntimeError, match="tenant setting failed"):
        open_tenant_session(factory, "tenant-a")
    assert isinstance(engine.pool, QueuePool)
    assert engine.pool.checkedout() == 0
