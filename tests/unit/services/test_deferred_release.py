"""Verify durable dependency deferral with real transactions and injected queue outcomes."""

from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.domain.execution_task import ExecutionTask
from backend.domain.worker_lease import WorkerLease
from backend.queue.base import QueueAdapter, QueueOperationResult
from backend.services.worker_runtime_service import WorkerRuntimeService


@pytest.mark.parametrize("outcome", ["ok", "rejected", "timeout", "commit_failure"])
def test_deferred_claim_releases_once(outcome: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject unacknowledged releases without publishing a second release attempt."""
    engine = create_engine("sqlite://", connect_args={"autocommit": False})
    monkeypatch.setattr(engine.dialect.type_compiler_instance, "visit_JSONB", lambda *a, **kw: "JSON", raising=False)
    for model in (ExecutionTask, WorkerLease):
        model.__table__.create(engine)
    task_id = uuid4()
    with Session(engine) as db:
        db.add(
            ExecutionTask(
                id=task_id,
                mission_id=uuid4(),
                tenant_id="a",
                title="report",
                description="test",
                status="queued",
                metadata_json={"dependency_keys": ["source"]},
            )
        )
        db.commit()
    queue = Mock(spec=QueueAdapter)
    queue.claim_task.return_value = SimpleNamespace(task_id=task_id)
    if outcome == "timeout":
        queue.release_lease.side_effect = TimeoutError("unknown ack")
    else:
        queue.release_lease.return_value = QueueOperationResult(
            ok=outcome != "rejected", reason="owner mismatch" if outcome == "rejected" else None
        )
    with Session(engine) as db, patch("backend.services.worker_runtime_service.MissionRepository") as repo:
        repo.return_value.get_for_tenant.return_value = None
        service = WorkerRuntimeService(db, queue)
        if outcome == "commit_failure":
            monkeypatch.setattr(db, "commit", Mock(side_effect=RuntimeError("commit failed")))
            with pytest.raises(RuntimeError, match="commit failed"):
                service.claim_next_task(tenant_id="a", worker_id="w")
            assert not db.in_transaction()
        elif outcome == "ok":
            assert service.claim_next_task(tenant_id="a", worker_id="w") is None
        else:
            with pytest.raises(
                TimeoutError if outcome == "timeout" else ValueError, match=r"unknown ack|owner mismatch"
            ):
                service.claim_next_task(tenant_id="a", worker_id="w")
            assert not db.in_transaction()
    queue.release_lease.assert_called_once_with(tenant_id="a", task_id=task_id, worker_id="w")
    with Session(engine) as fresh:
        task = fresh.get(ExecutionTask, task_id)
        assert task and task.status == "queued"
        assert "worker_lease_id" not in task.metadata_json
        leases = list(fresh.scalars(select(WorkerLease)))
        if outcome == "ok":
            assert [lease.status for lease in leases] == ["released"]
            assert task.metadata_json["dependency_deferral"]["pending_keys"] == ["source"]
        else:
            assert leases == []
            assert task.metadata_json == {"dependency_keys": ["source"]}
