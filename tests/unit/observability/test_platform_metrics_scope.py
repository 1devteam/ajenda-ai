"""Prove tenant selection, grouped metric semantics and SQLAlchemy session isolation.

SQLite records tenant binding and executes real filtered SQL; it does not
emulate PostgreSQL RLS. Restricted-role proof remains an integration gate.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from backend.api.routes import observability
from backend.domain.assurance_snapshot import AssuranceMetricState
from backend.domain.tenant import Tenant


@pytest.fixture
def scoped_metrics_db(tmp_path: Path) -> Iterator[tuple[sessionmaker[Session], list[str], tuple[str, ...]]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'metrics.db'}", poolclass=QueuePool, pool_size=1, max_overflow=0)
    bindings: list[str] = []

    @event.listens_for(engine, "connect")
    def install(dbapi_connection: Any, _record: Any) -> None:
        def set_config(name: str, tenant_id: str, local: int) -> str:
            assert name == "app.current_tenant_id" and local == 1
            bindings.append(tenant_id)
            return tenant_id

        dbapi_connection.create_function("set_config", 3, set_config)

    Tenant.__table__.create(engine)
    AssuranceMetricState.__table__.create(engine)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE execution_tasks (tenant_id TEXT NOT NULL, status TEXT NOT NULL)"))
        connection.execute(text("CREATE TABLE worker_leases (tenant_id TEXT NOT NULL, status TEXT NOT NULL)"))
    factory = sessionmaker(bind=engine)
    ids = tuple(str(uuid.uuid4()) for _ in range(3))
    with factory.begin() as session:
        for tenant_id, status in zip(ids, ("active", "suspended", "deleted"), strict=True):
            session.add(Tenant(id=uuid.UUID(tenant_id), name=tenant_id, slug=tenant_id, status=status, plan="free"))
        session.add(AssuranceMetricState(id=1, snapshot_count=7, tenant_failure_count=2))
        session.execute(
            text("INSERT INTO execution_tasks VALUES (:tenant, :status)"),
            [
                {"tenant": ids[0], "status": "queued"},
                {"tenant": ids[0], "status": "completed"},
                {"tenant": ids[1], "status": "queued"},
                {"tenant": ids[1], "status": "failed"},
                {"tenant": ids[2], "status": "dead_lettered"},
            ],
        )
        session.execute(
            text("INSERT INTO worker_leases VALUES (:tenant, :status)"),
            [
                {"tenant": ids[0], "status": "active"},
                {"tenant": ids[0], "status": "released"},
                {"tenant": ids[1], "status": "claimed"},
                {"tenant": ids[1], "status": "released"},
                {"tenant": ids[2], "status": "expired"},
                {"tenant": ids[2], "status": "released"},
            ],
        )
    try:
        yield factory, bindings, ids
    finally:
        assert isinstance(engine.pool, QueuePool)
        assert engine.pool.checkedout() == 0
        engine.dispose()


def test_platform_metrics_count_every_registered_tenant_once(
    scoped_metrics_db: tuple[sessionmaker[Session], list[str], tuple[str, ...]],
) -> None:
    factory, bindings, ids = scoped_metrics_db
    statements: list[str] = []

    @event.listens_for(factory.kw["bind"], "before_cursor_execute")
    def record(_connection: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    snapshot = observability._collect_snapshot(factory)

    assert snapshot.tasks_queued == snapshot.queued_tasks == 2
    assert snapshot.tasks_completed == snapshot.tasks_failed == snapshot.dead_letter_count == 1
    assert snapshot.active_leases == 2
    assert snapshot.lease_expirations == 1
    assert snapshot.released_leases == 3
    assert snapshot.worker_utilization == 0.4
    assert snapshot.assurance_snapshot_count == 7
    assert snapshot.assurance_tenant_failure_count == 2
    assert snapshot.tenant_id is None
    assert sorted(bindings) == sorted(ids)
    counts = [stmt for stmt in statements if "count(" in stmt.lower()]
    assert len(counts) == 6
    assert all("tenant_id = ?" in stmt and "GROUP BY" in stmt for stmt in counts)
    assert all(stmt.lstrip().upper().startswith("SELECT") for stmt in statements)


def test_partial_metrics_collection_failure_never_exports_partial_counts(
    scoped_metrics_db: tuple[sessionmaker[Session], list[str], tuple[str, ...]],
) -> None:
    factory, bindings, _ = scoped_metrics_db
    engine = factory.kw["bind"]

    @event.listens_for(engine, "before_cursor_execute")
    def fail(_connection: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if len(bindings) == 2 and "FROM execution_tasks" in statement:
            raise RuntimeError("private database diagnostic")

    app = FastAPI()
    app.state.database_runtime = SimpleNamespace(session_factory=factory)
    app.include_router(observability.router, prefix="/v1")
    client = TestClient(app)
    failed = client.get("/v1/observability/metrics")
    assert failed.status_code == 503
    assert failed.text == "# metrics collection failed\n"
    assert len(bindings) == 2
    event.remove(engine, "before_cursor_execute", fail)
    recovered = client.get("/v1/observability/metrics")
    assert recovered.status_code == 200
    assert "ajenda_tasks_queued 2" in recovered.text
    assert "tenant_id=" not in recovered.text
