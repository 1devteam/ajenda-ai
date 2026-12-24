"""Exercise committed delivery and recovery with real ORM sessions and a queue spy."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.domain.execution_task import ExecutionTask
from backend.domain.runtime_queue_dispatch import RuntimeQueueDispatch
from backend.queue.base import QueueAdapter, QueueOperationResult
from backend.services.runtime_queue_dispatcher import RuntimeQueueDispatchService


@pytest.mark.parametrize(
    "state", ["pending_review", "failed", "cancelled", "missing", "malformed", "completed", "independent"]
)
@pytest.mark.parametrize("review", [False, True])
def test_publication_waits_for_own_mission_dependencies(
    state: str, review: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approved child waits without spending delivery attempts or creating a new generation."""
    engine = create_engine("sqlite://")
    # Local type compilation and tenant-setting stub only. This does not test PostgreSQL RLS.
    monkeypatch.setattr(engine.dialect.type_compiler_instance, "visit_JSONB", lambda *a, **kw: "JSON", raising=False)
    with engine.connect() as conn:
        conn.connection.driver_connection.create_function("set_config", 3, lambda *args: args[1])
    for model in (ExecutionTask, RuntimeQueueDispatch):
        model.__table__.create(engine)
    queue = Mock(spec=QueueAdapter)
    queue.enqueue_task_idempotent.return_value = QueueOperationResult(ok=True)
    mission = uuid4()

    def parent(tenant: str, status: str) -> ExecutionTask:
        return ExecutionTask(
            tenant_id=tenant,
            mission_id=mission,
            title="source",
            description="test",
            status=status,
            metadata_json={"graph_node_key": "source"},
        )

    with Session(engine, expire_on_commit=False) as session:
        source = parent("a", state if state not in {"missing", "malformed", "independent"} else "completed")
        child = ExecutionTask(
            tenant_id="a",
            mission_id=mission,
            title="report",
            description="test",
            status="pending_review" if review else "queued",
            metadata_json={"dependency_keys": "source" if state == "malformed" else ["source"]},
        )
        if state == "independent":
            child.metadata_json = {}
        session.add_all([child, parent("b", "completed")])
        if state != "missing":
            session.add(source)
        session.flush()
        service = RuntimeQueueDispatchService(session, queue)
        dispatch, _ = service.admit(task=child, held_for_review=review)
        session.commit()
        if review:
            assert dispatch.status == "held_review"
            queue.enqueue_task_idempotent.assert_not_called()
            child.status = "queued"
            service.admit(task=child, held_for_review=False)
            session.commit()
        session.refresh(dispatch)
        if state in {"completed", "independent"}:
            assert dispatch.status == "published"
            assert dispatch.attempt_count == 1
            queue.enqueue_task_idempotent.assert_called_once()
            return
        queue.enqueue_task_idempotent.assert_not_called()
        assert dispatch.status == "pending" and dispatch.attempt_count == 0
        assert dispatch.last_error
        dispatch.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
        assert service.publish_due().published_count == 0
        queue.enqueue_task_idempotent.assert_not_called()
        assert dispatch.attempt_count == 0
        if state in {"malformed", "cancelled"}:
            return
        source.status = "completed"
        session.add(source)
        dispatch.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
        assert service.publish_due().published_count == 1
        assert service.publish_due().published_count == 0
        queue.enqueue_task_idempotent.assert_called_once()
        assert queue.enqueue_task_idempotent.call_args.kwargs["idempotency_key"] == str(dispatch.id)


def test_real_rollup_wakes_pending_dispatch_only_after_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Parent completion wakes the original admission without waiting for the daemon tick."""
    from backend.domain.mission import Mission
    from backend.queue.local_adapter import LocalQueueAdapter
    from backend.services.worker_runtime_service import WorkerRuntimeService

    engine = create_engine("sqlite://")
    monkeypatch.setattr(engine.dialect.type_compiler_instance, "visit_JSONB", lambda *a, **kw: "JSON", raising=False)
    with engine.connect() as conn:
        conn.connection.driver_connection.create_function("set_config", 3, lambda *args: args[1])
    for model in (Mission, ExecutionTask, RuntimeQueueDispatch):
        model.__table__.create(engine)
    mid = uuid4()
    queue = LocalQueueAdapter()
    with Session(engine, expire_on_commit=False) as db:
        db.add(Mission(id=mid, tenant_id="a", objective="test", status="running"))
        source = ExecutionTask(
            tenant_id="a",
            mission_id=mid,
            title="source",
            description="test",
            status="running",
            metadata_json={"graph_node_key": "source"},
        )
        child = ExecutionTask(
            tenant_id="a",
            mission_id=mid,
            title="child",
            description="test",
            status="queued",
            metadata_json={"dependency_keys": ["source"]},
        )
        db.add_all([source, child])
        db.flush()
        dispatch, _ = RuntimeQueueDispatchService(db, queue).admit(task=child, held_for_review=False)
        db.commit()
        assert queue.pending_depth(tenant_id="a") == 0
        runtime = WorkerRuntimeService(db, queue)
        for commit in [False, True]:
            source.status = "completed"
            db.flush()
            runtime._maybe_rollup_mission_status(task=source, worker_id="worker")
            assert queue.pending_depth(tenant_id="a") == 0
            if commit:
                db.commit()
            else:
                db.rollback()
        assert queue.pending_depth(tenant_id="a") == 1
        db.refresh(dispatch)
        assert dispatch.status == "published"
        assert dispatch.attempt_count == 1
        assert "_runtime_queue_retry_generation" not in dispatch.payload_json
