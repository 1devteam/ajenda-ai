"""Terminal cleanup contracts for a stale clarification claimed from the queue."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from backend.domain.execution_task import ExecutionTask
from backend.queue.base import QueueAdapter, QueueOperationResult
from backend.services.worker_runtime_service import WorkerRuntimeService


@pytest.mark.parametrize("outcome", ["success", "rejected", "exception", "commit_failure"])
def test_stale_claim_terminal_cleanup(outcome: str) -> None:
    """Commit cancellation before owner-scoped cleanup and never return it to pending."""
    session = MagicMock()
    queue = MagicMock(spec=QueueAdapter)
    task = ExecutionTask(id=uuid4(), tenant_id="tenant", mission_id=uuid4(), status="queued", metadata_json={})
    queue.claim_task.return_value = SimpleNamespace(task_id=task.id)
    runtime = WorkerRuntimeService(session, queue)
    runtime._tasks = MagicMock()
    runtime._tasks.get.return_value = task
    runtime._audit = MagicMock()
    runtime._leases = MagicMock()
    timeline = MagicMock()
    timeline.attach_mock(session, "db")
    timeline.attach_mock(queue, "queue")
    if outcome == "exception":
        queue.complete_task.side_effect = TimeoutError("ack timed out")
    elif outcome == "commit_failure":
        session.commit.side_effect = RuntimeError("commit failed")
    else:
        queue.complete_task.return_value = QueueOperationResult(
            ok=outcome == "success", reason=None if outcome == "success" else "owner mismatch"
        )
    with (
        patch("backend.services.worker_runtime_service.MissionRepository") as repo,
        patch.object(runtime, "_maybe_rollup_mission_status"),
    ):
        repo.return_value.get_for_tenant.return_value.metadata_json = {
            "composition": {
                "instruction": "Restate the complete mission. I cannot compose this mission reliably because the requested outcome was unclear."
            }
        }
        if outcome == "commit_failure":
            with pytest.raises(RuntimeError, match="commit failed"):
                runtime.claim_next_task(tenant_id="tenant", worker_id="worker")
            queue.complete_task.assert_not_called()
        else:
            assert runtime.claim_next_task(tenant_id="tenant", worker_id="worker") is None
            assert task.status == "cancelled"
            queue.complete_task.assert_called_once_with(tenant_id="tenant", task_id=task.id, worker_id="worker")
            calls = [call[0] for call in timeline.mock_calls]
            assert calls.index("db.commit") < calls.index("queue.complete_task")
            first, cleanup = [call.args[0] for call in runtime._audit.append.call_args_list]
            assert first.action == "stale_task_cancelled"
            assert cleanup.payload_json["requeue_allowed"] is False
            assert cleanup.payload_json["cleanup_succeeded"] is (outcome == "success")
            assert session.commit.call_count == 2
    queue.release_lease.assert_not_called()
    queue.fail_task.assert_not_called()
    runtime._leases.add.assert_not_called()
