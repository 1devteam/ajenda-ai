"""Withdrawal, stale claim and orphan processing invariants."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from backend.domain.execution_task import ExecutionTask
from backend.queue.base import QueueAdapter, QueueOperationResult
from backend.services.execution_coordinator import ExecutionCoordinator
from backend.services.runtime_maintainer import RuntimeMaintainer
from backend.services.worker_runtime_service import WorkerRuntimeService


def test_revocation_withdraws_only_delivery_then_allows_governed_review() -> None:
    """Only a fresh approval may rearm a withdrawn task."""
    session, queue = MagicMock(), MagicMock(spec=QueueAdapter)
    task = ExecutionTask(
        id=uuid4(),
        tenant_id="a",
        mission_id=uuid4(),
        status="queued",
        metadata_json={
            "task_type": "tool.invoke",
            "tool_invocation": {
                "action": "gtm.email_send",
                "input": {"to": "lead@example.com", "subject": "Hello", "body": "Draft"},
            },
            "execution_constraints": {"side_effect_authorization": {"schema_version": 2, "grant_id": str(uuid4())}},
        },
    )
    service = ExecutionCoordinator(session, queue)
    service._tasks = MagicMock()
    service._tasks.get_for_update.return_value = task
    service._tasks.get.return_value = task
    service._dispatches = MagicMock()
    service._governor = MagicMock()
    service._policy = MagicMock()
    service._governor.evaluate.return_value.execution_allowed = True
    service._policy.evaluate_task.return_value.allowed = True
    args = dict(tenant_id="a", task_id=task.id, actor="operator")
    service.revoke_side_effect_approval(**args, reason="stop")
    service._dispatches.cancel.assert_called_once_with(task=task)
    assert task.status == "pending_review"
    queue.release_lease.assert_not_called()
    queue.cancel_task.assert_not_called()
    with patch.object(service, "_record_reviewed_queue_admission"):
        assert service.approve_review_and_queue(**args, approval_expires_at=datetime.now(UTC) + timedelta(hours=1)).ok
    assert task.status == "queued"
    assert task.metadata_json["execution_constraints"]["side_effect_authorization"]["revoked_at"] is None
    assert [c.kwargs["held_for_review"] for c in service._dispatches.admit.call_args_list] == [True, False]


@pytest.mark.parametrize("state", ["pending_review", "queued"])
def test_stale_revoked_delivery_never_acquires_lease(state: str) -> None:
    """A delivery already moved to processing cannot resurrect a grant."""
    task = ExecutionTask(
        id=uuid4(),
        tenant_id="a",
        mission_id=uuid4(),
        status=state,
        metadata_json={
            "execution_constraints": {"ability_authorization": {"schema_version": 1, "revoked_at": "2026-12-19"}}
        },
    )
    queue = MagicMock(spec=QueueAdapter)
    queue.claim_task.return_value = SimpleNamespace(task_id=task.id)
    queue.complete_task.return_value = QueueOperationResult(ok=True)
    service = WorkerRuntimeService(MagicMock(), queue)
    service._tasks = MagicMock()
    service._tasks.get.return_value = task
    service._leases = MagicMock()
    assert service.claim_next_task(tenant_id="a", worker_id="w") is None
    service._leases.add.assert_not_called()
    queue.complete_task.assert_called_once_with(tenant_id="a", task_id=task.id, worker_id="w")
    queue.release_lease.assert_not_called()
    queue.fail_task.assert_not_called()


@pytest.mark.parametrize("owner", ["database", "redis", "expired"])
def test_cancelled_orphan_respects_both_owners(owner: str) -> None:
    """Maintenance may only discard unowned processing residue."""
    db, queue = MagicMock(), MagicMock(spec=QueueAdapter)
    task = ExecutionTask(id=uuid4(), tenant_id="a", status="cancelled")
    db.get.return_value = task
    db.scalars.return_value.first.return_value = object() if owner == "database" else None
    queue.list_processing.return_value = [
        SimpleNamespace(error=None, message=SimpleNamespace(tenant_id="a", task_id=task.id))
    ]
    if hasattr(queue, "discard_unowned_processing"):
        queue.discard_unowned_processing.return_value = QueueOperationResult(ok=owner == "expired")
    result = RuntimeMaintainer(db, queue, tenant_id="a")._reconcile_queue_processing_payloads()
    assert result.mismatched_state_count == int(owner == "redis")
    assert queue.discard_unowned_processing.call_count == int(owner != "database")
    queue.recover_task_for_retry.assert_not_called()
    queue.complete_task.assert_not_called()


@pytest.mark.parametrize("state", ["planned", "queued", "pending_review"])
def test_cancelled_dependencies_block_transitively_without_reviving_reviews(state: str) -> None:
    """Keep cancellation distinct from retryable dependency failures."""
    from backend.domain.mission import Mission

    mission = Mission(id=uuid4(), tenant_id="a", objective="testing", status="running", metadata_json={})

    def node(key: str, status: str, deps: list[str]) -> ExecutionTask:
        return ExecutionTask(
            id=uuid4(),
            tenant_id="a",
            mission_id=mission.id,
            status=status,
            metadata_json={"dependency_keys": deps, "graph_node_key": key},
        )

    source = node("source", "cancelled", [])
    child = node("child", state, ["source"])
    report = node("report", "queued", ["child"])
    independent = node("other", "queued", [])
    s = WorkerRuntimeService(MagicMock(), MagicMock())
    s._audit = MagicMock()
    s._dispatches = MagicMock()
    s._tasks = MagicMock()
    s._tasks.list_for_mission.return_value = [report, child, source, independent]
    with patch("backend.services.worker_runtime_service.MissionRepository") as repo:
        repo.return_value.get_for_tenant.return_value = mission
        s._maybe_rollup_mission_status(task=source, worker_id="w")
    for item in (child, report):
        assert item.status == "blocked"
        assert item.metadata_json["failure"] == {"code": "DEPENDENCY_CANCELLED", "retryable": False}
        s._dispatches.cancel.assert_any_call(task=item)
    assert independent.status == "queued"
    s._dispatches.retry.assert_not_called()


@pytest.mark.parametrize("withdrawal", ["reconcile", "stale_claim"])
def test_commit_withdraw_and_reapprove_local_delivery(monkeypatch: pytest.MonkeyPatch, withdrawal: str) -> None:
    """Check real coordinator, review, outbox, local queue and worker with synthetic inputs."""
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from backend.domain.audit_event import AuditEvent
    from backend.domain.governance_event import GovernanceEvent
    from backend.domain.mission import Mission
    from backend.domain.runtime_queue_dispatch import RuntimeQueueDispatch
    from backend.domain.worker_lease import WorkerLease
    from backend.queue.local_adapter import LocalQueueAdapter
    from backend.services.runtime_queue_dispatcher import RuntimeQueueDispatchService

    engine = create_engine("sqlite://")
    monkeypatch.setattr(engine.dialect.type_compiler_instance, "visit_JSONB", lambda *a, **kw: "JSON", raising=False)
    with engine.connect() as conn:
        conn.connection.driver_connection.create_function("set_config", 3, lambda *args: args[1])
    for model in (Mission, ExecutionTask, RuntimeQueueDispatch, WorkerLease, GovernanceEvent, AuditEvent):
        model.__table__.create(engine)
    queue = LocalQueueAdapter()
    mid, tid = uuid4(), uuid4()
    ids = {"tenant_id": "a", "task_id": tid}
    args = dict(**ids, actor="reviewer", approval_expires_at=datetime.now(UTC) + timedelta(hours=1))
    with Session(engine, expire_on_commit=False) as db:
        db.add(Mission(id=mid, tenant_id="a", objective="test", status="running"))
        db.add(
            ExecutionTask(
                id=tid,
                tenant_id="a",
                mission_id=mid,
                title="synthetic",
                description="review",
                status="planned",
                metadata_json={
                    "task_type": "tool.invoke",
                    "tool_invocation": {
                        "action": "gtm.email_send",
                        "input": {"to": "lead@example.com", "subject": "Test", "body": "Draft"},
                    },
                },
            )
        )
        db.commit()
        c = ExecutionCoordinator(db, queue)
        monkeypatch.setattr(
            c._governor._health_checker, "assess_foundation_health", lambda: SimpleNamespace(continuity_floor_met=True)
        )
        assert not c.queue_task(**ids).ok
        db.commit()
        assert (
            db.scalars(select(AuditEvent).where(AuditEvent.action == "task_pending_review")).one().actor
            == "execution_coordinator"
        )
        assert c.approve_review_and_queue(**args).ok
        assert queue.pending_depth(tenant_id="a") == 0
        db.commit()
        assert queue.pending_depth(tenant_id="a") == 1
        assert c.revoke_side_effect_approval(**ids, actor="reviewer", reason="test").ok
        db.commit()
        if withdrawal == "reconcile":
            assert RuntimeQueueDispatchService(db, queue).reconcile_cancelled() == (1, 0)
        else:
            assert WorkerRuntimeService(db, queue).claim_next_task(tenant_id="a", worker_id="w") is None
        assert not queue.list_processing(tenant_id="a")
        assert not queue.pending_depth(tenant_id="a")
        assert not db.scalars(select(WorkerLease)).all()
        assert c.approve_review_and_queue(**args).ok
        db.commit()
        assert queue.pending_depth(tenant_id="a") == 1
        worker = WorkerRuntimeService(db, queue)
        claimed = worker.claim_next_task(tenant_id="a", worker_id="w")
        assert claimed is not None and claimed.id == tid
        worker.cancel_task(**ids, actor="reviewer", reason="no execution")
        lease = db.scalars(select(WorkerLease)).one()
        worker.start_execution(tenant_id="a", lease_id=lease.id, worker_id="w")
        assert not queue.list_processing(tenant_id="a")
        assert not queue.pending_depth(tenant_id="a")
    with Session(engine) as fresh:
        assert fresh.get(ExecutionTask, tid).status == "cancelled"
        assert fresh.scalars(select(WorkerLease)).one().status == "released"
