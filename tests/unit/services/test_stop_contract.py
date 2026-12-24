"""Exercise stop requests on either side of start and while handlers finish."""

from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.domain.execution_task import ExecutionTask
from backend.domain.worker_lease import WorkerLease
from backend.queue.base import QueueAdapter, QueueOperationResult
from backend.services.worker_runtime_service import WorkerRuntimeService
from backend.workers.worker_loop import WorkerLoop


@pytest.mark.parametrize("state", ["claimed", "running"])
@pytest.mark.parametrize("ack", [True, False])
def test_stop_committed_by_another_session(state: str, ack: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cached task must observe a stop and clean processing only after commit."""
    engine = create_engine("sqlite://")
    monkeypatch.setattr(engine.dialect.type_compiler_instance, "visit_JSONB", lambda *a, **kw: "JSON", raising=False)
    for model in (ExecutionTask, WorkerLease):
        model.__table__.create(engine)
    queue = MagicMock(spec=QueueAdapter)
    queue.complete_task.return_value = QueueOperationResult(ok=ack)
    tid, lid = uuid4(), uuid4()
    with Session(engine, expire_on_commit=False) as db:
        task = ExecutionTask(
            id=tid,
            tenant_id="a",
            mission_id=uuid4(),
            title="t",
            description="d",
            status=state,
            metadata_json={"worker_lease_id": str(lid), "task_type": "echo"},
        )
        db.add_all([task, WorkerLease(id=lid, task_id=tid, tenant_id="a", holder_identity="w", status="active")])
        db.commit()
        with Session(engine) as another:
            live = another.get(ExecutionTask, tid)
            assert live
            live.metadata_json = {**live.metadata_json, "cancel_requested": True}
            another.commit()
        service = WorkerRuntimeService(db, queue)
        service._dispatches = MagicMock()
        service._audit = MagicMock()
        with patch.object(service, "_maybe_rollup_mission_status"):
            kwargs = dict(tenant_id="a", worker_id="w", lease_id=lid)
            if state == "claimed":
                service.start_execution(**kwargs)
            else:
                service.complete(**kwargs)
        queue.complete_task.assert_called_once_with(tenant_id="a", task_id=tid, worker_id="w")
        queue.release_lease.assert_not_called()
        queue.fail_task.assert_not_called()
        assert service._audit.append.call_args.args[0].payload_json["cleanup_succeeded"] is ack
    with Session(engine) as fresh:
        assert fresh.get(ExecutionTask, tid).status == "cancelled"
        assert fresh.get(WorkerLease, lid).status == "released"


def test_loop_skips_cancelled_start() -> None:
    """A cancelled start must never reach dispatch or unstarted claim compensation."""
    session = MagicMock()
    loop = WorkerLoop(session_factory=MagicMock(return_value=session), queue=MagicMock(), worker_id="w", tenant_id="a")
    with (
        patch("backend.workers.worker_loop.bind_tenant_session"),
        patch("backend.workers.worker_loop.WorkerRuntimeService") as runtime,
    ):
        runtime.return_value.claim_next_task.return_value.metadata_json = {"worker_lease_id": str(uuid4())}
        runtime.return_value.start_execution.return_value.status = "cancelled"
        assert loop._claim_and_start_task() is None
        runtime.return_value.release.assert_not_called()


@pytest.mark.parametrize("effect", ["external_send", "external_write", "internal_write", "external_publish"])
def test_effect_receipt_survives_late_stop(effect: str) -> None:
    """A stop request cannot erase an already completed effect."""
    session, queue = MagicMock(), MagicMock()
    service = WorkerRuntimeService(session, queue)
    lid, tid = uuid4(), uuid4()
    task = ExecutionTask(
        id=tid,
        tenant_id="a",
        mission_id=uuid4(),
        status="running",
        metadata_json={"worker_lease_id": str(lid), "task_type": "tool.invoke", "cancel_requested": True},
    )
    lease = WorkerLease(id=lid, task_id=tid, tenant_id="a", holder_identity="w", status="active")
    service._tasks = MagicMock()
    service._leases = MagicMock()
    service._tasks.get.return_value = task
    service._leases.get.return_value = lease
    output = {
        "handler": "tool.invoke",
        "status": "completed",
        "side_effect_class": effect,
        "output": {"receipt": "effect-1"},
    }
    with (
        patch.object(service, "_maybe_rollup_mission_status"),
        patch.object(service, "_refresh_deliverable_completion_read_model"),
        patch("backend.services.worker_runtime_service.LineageRecordRepository") as lineage,
        patch("backend.services.worker_runtime_service.build_tool_action_evidence_records", return_value=[]),
    ):
        service.complete(tenant_id="a", lease_id=lid, worker_id="w", task_output=output)
        assert lineage.return_value.append.call_args.args[0].metadata_json == output
    assert task.status == "completed"
    assert task.metadata_json["cancel_requested"]
    assert task.metadata_json["handler_result"] == output
    queue.release_lease.assert_not_called()


def test_stop_observed_before_handler_prevents_dispatch() -> None:
    """A stop between start and handler load must prevent provider invocation."""
    from backend.workers.task_dispatcher import TaskDispatcher

    tid, lid = uuid4(), uuid4()
    runtime = TaskDispatcher(session_factory=MagicMock(), queue=MagicMock(), tenant_id="a", worker_id="w")
    task = ExecutionTask(
        id=tid,
        tenant_id="a",
        status="running",
        metadata_json={"task_type": "echo", "cancel_requested": True, "worker_lease_id": str(lid)},
    )
    handler = MagicMock()
    with (
        patch.object(TaskDispatcher, "_load_task", return_value=task),
        patch.object(TaskDispatcher, "_open_tenant_session", return_value=MagicMock()),
        patch("backend.workers.task_dispatcher.WorkerRuntimeService") as worker,
        patch.dict("backend.workers.task_dispatcher._HANDLER_REGISTRY", {"echo": handler}),
    ):
        runtime.execute(task_id=tid, lease_id=lid)
        handler.assert_not_called()
        worker.return_value.stop_before_handler.assert_called_once_with(
            tenant_id="a", worker_id="w", lease_id=lid, task_id=tid
        )


@pytest.mark.parametrize("initial", ["running", "paused"])
def test_mission_stop_is_one_commit_without_intermediate_rollup(initial: str) -> None:
    """A mission stop must not turn into a failed mission during per-task rollup."""
    from backend.domain.mission import Mission

    mission = Mission(id=uuid4(), tenant_id="a", objective="test stop", status=initial, metadata_json={})
    tasks = [
        ExecutionTask(id=uuid4(), tenant_id="a", mission_id=mission.id, status=status, metadata_json={})
        for status in ["queued", "pending_review", "claimed", "running"]
    ]
    session = MagicMock()
    runtime = WorkerRuntimeService(session, MagicMock())
    runtime._tasks = MagicMock()
    runtime._tasks.list_for_mission_for_tenant.return_value = tasks
    runtime._tasks.get_for_tenant.side_effect = lambda **kw: next(t for t in tasks if t.id == kw["task_id"])
    runtime._dispatches = MagicMock()
    runtime._audit = MagicMock()
    with (
        patch("backend.services.worker_runtime_service.MissionRepository") as repo,
        patch.object(runtime, "_maybe_rollup_mission_status") as rollup,
        patch("backend.services.worker_runtime_service.RuntimeQueueDispatchService"),
    ):
        repo.return_value.lock_for_tenant.return_value = mission
        result = runtime.cancel_mission(tenant_id="a", mission_id=mission.id, actor="reviewer", reason="stop")
        rollup.assert_not_called()
        session.commit.assert_called_once()
    assert result["status"] == "cancelled"
    assert result["cancelled_tasks"] == 2 and result["cancellation_requested_tasks"] == 2
    assert [t.status for t in tasks] == ["cancelled", "cancelled", "claimed", "running"]
    assert all(t.metadata_json["cancel_requested"] for t in tasks[2:])
