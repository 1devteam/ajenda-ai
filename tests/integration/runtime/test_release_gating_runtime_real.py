from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from backend.domain.audit_event import AuditEvent
from backend.domain.enums import ExecutionTaskState, WorkerLeaseState
from backend.domain.execution_task import ExecutionTask
from backend.domain.governance_event import GovernanceEvent
from backend.domain.mission import Mission
from backend.domain.runtime_queue_dispatch import RuntimeQueueDispatch
from backend.domain.tenant import Tenant
from backend.domain.worker_lease import WorkerLease
from backend.queue.base import QueueMessage, QueueOperationResult
from backend.services.execution_coordinator import ExecutionCoordinator
from backend.services.quota_enforcement import QuotaEnforcementService
from backend.services.runtime_maintainer import RuntimeMaintainer
from backend.services.runtime_queue_dispatcher import RuntimeQueueDispatchService
from backend.services.worker_runtime_service import WorkerRuntimeService
from backend.workers import task_dispatcher as task_dispatcher_module
from backend.workers.task_dispatcher import TaskDispatcher

pytestmark = pytest.mark.integration


def _create_tenant(pg_session, tenant_id: str) -> Tenant:
    tenant = Tenant(
        id=uuid.UUID(tenant_id),
        name=f"Tenant-{tenant_id[:8]}",
        slug=f"tenant-{tenant_id[:8]}",
        plan="free",
    )
    pg_session.add(tenant)
    pg_session.flush()
    return tenant


def _create_task(
    pg_session,
    tenant_id: str,
    *,
    status: ExecutionTaskState = ExecutionTaskState.PLANNED,
    **kwargs,
) -> ExecutionTask:
    mission = Mission(tenant_id=tenant_id, objective="RG mission", status="running")
    pg_session.add(mission)
    pg_session.flush()
    task = ExecutionTask(
        tenant_id=tenant_id,
        mission_id=mission.id,
        title=kwargs.get("title", "RG task"),
        description=kwargs.get("description", "RG task description"),
        status=status.value,
        metadata_json=kwargs.get("metadata_json", {}),
        compliance_category=kwargs.get("compliance_category", "operational"),
        jurisdiction=kwargs.get("jurisdiction", "US-ALL"),
        requires_human_review=kwargs.get("requires_human_review", False),
    )
    pg_session.add(task)
    pg_session.flush()
    return task


def _audit_actions(pg_session, tenant_id: str) -> list[str]:
    rows = pg_session.scalars(select(AuditEvent).where(AuditEvent.tenant_id == tenant_id)).all()
    return [row.action for row in rows]


def _prime_processing_payload(
    queue_adapter,
    *,
    tenant_id: str,
    task_id,
    mission_id,
    worker_id: str,
) -> None:
    message = QueueMessage(
        tenant_id=tenant_id,
        task_id=task_id,
        mission_id=mission_id,
        fleet_id=None,
        branch_id=None,
        payload={},
        enqueued_at=datetime.now(UTC),
    )
    enqueue_result = queue_adapter.enqueue_task(message)
    assert enqueue_result.ok is True
    claimed = queue_adapter.claim_task(tenant_id=tenant_id, worker_id=worker_id)
    assert claimed is not None
    assert claimed.task_id == task_id


def test_rg_queue_admission_end_to_end(durable_pg_session, queue_adapter, redis_client) -> None:
    pg_session = durable_pg_session
    tenant_id = str(uuid.uuid4())
    _create_tenant(pg_session, tenant_id)
    task = _create_task(pg_session, tenant_id)

    QuotaEnforcementService(pg_session).check_and_record_task_creation(uuid.UUID(tenant_id))
    result = ExecutionCoordinator(pg_session, queue_adapter).queue_task(tenant_id=tenant_id, task_id=task.id)
    pg_session.flush()

    assert result.ok is True
    pg_session.refresh(task)
    assert task.status == ExecutionTaskState.QUEUED.value

    # Redis delivery follows the committed durable outbox, never the uncommitted queue call.
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:pending") == 0
    pg_session.commit()
    pending_len = redis_client.llen(f"ajenda:queue:{tenant_id}:pending")
    assert pending_len >= 1
    assert "queued" in _audit_actions(pg_session, tenant_id)


def test_rg_queue_interruption_rolls_back_authoritative_state(
    durable_pg_session,
    queue_adapter,
    monkeypatch,
) -> None:
    pg_session = durable_pg_session
    tenant_id = str(uuid.uuid4())
    _create_tenant(pg_session, tenant_id)
    task = _create_task(pg_session, tenant_id)

    QuotaEnforcementService(pg_session).check_and_record_task_creation(uuid.UUID(tenant_id))

    def interrupted_enqueue(*args, **kwargs) -> QueueOperationResult:
        return QueueOperationResult(ok=False, reason="redis unavailable during enqueue")

    monkeypatch.setattr(queue_adapter, "enqueue_task_idempotent", interrupted_enqueue)

    coordinator = ExecutionCoordinator(pg_session, queue_adapter)
    assert coordinator.queue_task(tenant_id=tenant_id, task_id=task.id).ok
    assert queue_adapter.pending_depth(tenant_id=tenant_id) == 0
    pg_session.commit()

    pg_session.refresh(task)
    actions = _audit_actions(pg_session, tenant_id)
    dispatch = pg_session.scalar(select(RuntimeQueueDispatch).where(RuntimeQueueDispatch.task_id == task.id))
    assert task.status == ExecutionTaskState.QUEUED.value
    assert task.retry_count == 0
    assert actions.count("queued") == 1
    assert "task_pending_review" not in actions
    assert dispatch is not None
    assert dispatch.status == "pending"
    assert dispatch.attempt_count == 1
    assert "redis unavailable during enqueue" in (dispatch.last_error or "")
    assert queue_adapter.pending_depth(tenant_id=tenant_id) == 0


def test_rg_queue_retry_after_transient_interruption_succeeds_cleanly(
    durable_pg_session,
    queue_adapter,
    redis_client,
    monkeypatch,
) -> None:
    pg_session = durable_pg_session
    tenant_id = str(uuid.uuid4())
    _create_tenant(pg_session, tenant_id)
    task = _create_task(pg_session, tenant_id)

    QuotaEnforcementService(pg_session).check_and_record_task_creation(uuid.UUID(tenant_id))

    original_enqueue = queue_adapter.enqueue_task_idempotent
    attempts = {"count": 0}

    def flaky_enqueue(message, *, idempotency_key):
        attempts["count"] += 1
        if attempts["count"] == 1:
            return QueueOperationResult(ok=False, reason="redis unavailable during enqueue")
        return original_enqueue(message, idempotency_key=idempotency_key)

    monkeypatch.setattr(queue_adapter, "enqueue_task_idempotent", flaky_enqueue)

    coordinator = ExecutionCoordinator(pg_session, queue_adapter)
    assert coordinator.queue_task(tenant_id=tenant_id, task_id=task.id).ok
    assert queue_adapter.pending_depth(tenant_id=tenant_id) == 0
    pg_session.commit()

    dispatch = pg_session.scalar(select(RuntimeQueueDispatch).where(RuntimeQueueDispatch.task_id == task.id))
    assert dispatch is not None
    assert dispatch.status == "pending"
    assert dispatch.attempt_count == 1
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:pending") == 0

    # Retry the durable pending outbox, not the already-admitted task.
    dispatch.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
    pg_session.commit()
    summary = RuntimeQueueDispatchService(pg_session, queue_adapter, tenant_id=tenant_id).publish_due()
    pg_session.refresh(task)
    actions = _audit_actions(pg_session, tenant_id)

    assert summary.published_count == 1
    assert attempts["count"] == 2
    assert task.status == ExecutionTaskState.QUEUED.value
    assert actions.count("queued") == 1
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:pending") == 1


def test_rg_queued_work_survives_service_restart_boundary_and_claims_once(
    pg_engine,
    queue_adapter,
    redis_client,
) -> None:
    tenant_id = str(uuid.uuid4())
    worker_id = "worker-rg-restart-boundary"
    session_factory = sessionmaker(
        bind=pg_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    setup_session = session_factory()
    try:
        _create_tenant(setup_session, tenant_id)
        task = _create_task(setup_session, tenant_id)
        task_id = task.id

        QuotaEnforcementService(setup_session).check_and_record_task_creation(uuid.UUID(tenant_id))
        result = ExecutionCoordinator(setup_session, queue_adapter).queue_task(
            tenant_id=tenant_id,
            task_id=task_id,
        )
        assert result.ok is True
        setup_session.commit()
    finally:
        setup_session.close()

    restart_session = session_factory()
    try:
        queued_task = restart_session.get(ExecutionTask, task_id)
        assert queued_task is not None
        assert queued_task.status == ExecutionTaskState.QUEUED.value
        assert redis_client.llen(f"ajenda:queue:{tenant_id}:pending") >= 1

        restarted_runtime = WorkerRuntimeService(restart_session, queue_adapter)
        claimed = restarted_runtime.claim_next_task(tenant_id=tenant_id, worker_id=worker_id)
        assert claimed is not None
        restart_session.flush()

        claimed_task = restart_session.get(ExecutionTask, task_id)
        lease_id = uuid.UUID(str(claimed.metadata_json["worker_lease_id"]))
        lease = restart_session.get(WorkerLease, lease_id)

        assert claimed_task is not None
        assert claimed_task.status == ExecutionTaskState.CLAIMED.value
        assert claimed_task.metadata_json["worker_lease_id"] == str(lease_id)
        assert lease is not None
        assert lease.status == WorkerLeaseState.CLAIMED.value
    finally:
        restart_session.close()

    second_restart_session = session_factory()
    try:
        second_runtime = WorkerRuntimeService(second_restart_session, queue_adapter)
        assert second_runtime.claim_next_task(tenant_id=tenant_id, worker_id="worker-rg-second-claim") is None
    finally:
        second_restart_session.close()


def test_rg_claimed_lease_survives_restart_boundary_and_completes_once(
    pg_engine,
    queue_adapter,
    redis_client,
) -> None:
    tenant_id = str(uuid.uuid4())
    worker_id = "worker-rg-claimed-restart"
    session_factory = sessionmaker(
        bind=pg_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    setup_session = session_factory()
    try:
        _create_tenant(setup_session, tenant_id)
        task = _create_task(setup_session, tenant_id)
        task_id = task.id

        QuotaEnforcementService(setup_session).check_and_record_task_creation(uuid.UUID(tenant_id))
        result = ExecutionCoordinator(setup_session, queue_adapter).queue_task(
            tenant_id=tenant_id,
            task_id=task_id,
        )
        assert result.ok is True

        setup_session.commit()
        runtime = WorkerRuntimeService(setup_session, queue_adapter)
        claimed = runtime.claim_next_task(tenant_id=tenant_id, worker_id=worker_id)
        assert claimed is not None
        lease_id = uuid.UUID(str(claimed.metadata_json["worker_lease_id"]))
        setup_session.commit()
    finally:
        setup_session.close()

    restart_session = session_factory()
    try:
        claimed_task = restart_session.get(ExecutionTask, task_id)
        lease = restart_session.get(WorkerLease, lease_id)
        assert claimed_task is not None
        assert lease is not None
        assert claimed_task.status == ExecutionTaskState.CLAIMED.value
        assert lease.status == WorkerLeaseState.CLAIMED.value

        restarted_runtime = WorkerRuntimeService(restart_session, queue_adapter)
        started = restarted_runtime.start_execution(
            tenant_id=tenant_id,
            lease_id=lease_id,
            worker_id=worker_id,
        )
        assert started.status == ExecutionTaskState.RUNNING.value

        completed = restarted_runtime.complete(
            tenant_id=tenant_id,
            lease_id=lease_id,
            worker_id=worker_id,
        )
        restart_session.flush()

        final_task = restart_session.get(ExecutionTask, task_id)
        final_lease = restart_session.get(WorkerLease, lease_id)
        actions = _audit_actions(restart_session, tenant_id)

        assert completed.status == ExecutionTaskState.COMPLETED.value
        assert final_task is not None
        assert final_task.status == ExecutionTaskState.COMPLETED.value
        assert final_lease is not None
        assert final_lease.status == WorkerLeaseState.RELEASED.value
        assert redis_client.llen(f"ajenda:queue:{tenant_id}:processing") == 0
        assert redis_client.get(f"ajenda:queue:{tenant_id}:lease:{task_id}") is None
        assert actions.count("task_completed") == 1
    finally:
        restart_session.close()

    second_restart_session = session_factory()
    try:
        second_runtime = WorkerRuntimeService(second_restart_session, queue_adapter)
        with pytest.raises(ValueError, match="completion requires the current active claim"):
            second_runtime.complete(
                tenant_id=tenant_id,
                lease_id=lease_id,
                worker_id=worker_id,
            )
        task_after_retry = second_restart_session.get(ExecutionTask, task_id)
        lease_after_retry = second_restart_session.get(WorkerLease, lease_id)
        assert task_after_retry is not None
        assert task_after_retry.status == ExecutionTaskState.COMPLETED.value
        assert lease_after_retry is not None
        assert lease_after_retry.status == WorkerLeaseState.RELEASED.value
        assert redis_client.llen(f"ajenda:queue:{tenant_id}:processing") == 0
        assert redis_client.get(f"ajenda:queue:{tenant_id}:lease:{task_id}") is None
        assert _audit_actions(second_restart_session, tenant_id).count("task_completed") == 1
    finally:
        second_restart_session.close()


def test_rg_concurrent_claim_timing_yields_one_claim_and_one_lease(
    pg_engine,
    queue_adapter,
) -> None:
    tenant_id = str(uuid.uuid4())
    session_factory = sessionmaker(
        bind=pg_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    setup_session = session_factory()
    try:
        _create_tenant(setup_session, tenant_id)
        task = _create_task(setup_session, tenant_id)
        task_id = task.id
        QuotaEnforcementService(setup_session).check_and_record_task_creation(uuid.UUID(tenant_id))
        result = ExecutionCoordinator(setup_session, queue_adapter).queue_task(
            tenant_id=tenant_id,
            task_id=task_id,
        )
        assert result.ok is True
        setup_session.commit()
    finally:
        setup_session.close()

    barrier = threading.Barrier(2)
    results: dict[str, object] = {}

    def claim(worker_name: str) -> None:
        session = session_factory()
        try:
            runtime = WorkerRuntimeService(session, queue_adapter)
            barrier.wait(timeout=5.0)
            claimed = runtime.claim_next_task(tenant_id=tenant_id, worker_id=worker_name)
            if claimed is not None:
                session.flush()
                results[worker_name] = str(claimed.id)
            else:
                results[worker_name] = None
        finally:
            session.close()

    thread_a = threading.Thread(target=claim, args=("worker-rg-race-a",), daemon=True)
    thread_b = threading.Thread(target=claim, args=("worker-rg-race-b",), daemon=True)
    thread_a.start()
    thread_b.start()
    thread_a.join(timeout=5.0)
    thread_b.join(timeout=5.0)
    assert not thread_a.is_alive()
    assert not thread_b.is_alive()

    success_ids = [value for value in results.values() if value is not None]
    assert success_ids == [str(task_id)]

    verify_session = session_factory()
    try:
        verified_task = verify_session.get(ExecutionTask, task_id)
        assert verified_task is not None
        assert verified_task.status == ExecutionTaskState.CLAIMED.value
        leases = verify_session.scalars(
            select(WorkerLease).where(
                WorkerLease.tenant_id == tenant_id,
                WorkerLease.task_id == task_id,
            )
        ).all()
        assert len(leases) == 1
        assert leases[0].status == WorkerLeaseState.CLAIMED.value
    finally:
        verify_session.close()


def test_rg_mixed_tenant_concurrent_claims_remain_isolated(
    pg_engine,
    queue_adapter,
) -> None:
    tenant_a = str(uuid.uuid4())
    tenant_b = str(uuid.uuid4())
    session_factory = sessionmaker(
        bind=pg_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    setup_session = session_factory()
    try:
        _create_tenant(setup_session, tenant_a)
        _create_tenant(setup_session, tenant_b)
        task_a = _create_task(setup_session, tenant_a)
        task_b = _create_task(setup_session, tenant_b)
        QuotaEnforcementService(setup_session).check_and_record_task_creation(uuid.UUID(tenant_a))
        QuotaEnforcementService(setup_session).check_and_record_task_creation(uuid.UUID(tenant_b))
        result_a = ExecutionCoordinator(setup_session, queue_adapter).queue_task(
            tenant_id=tenant_a,
            task_id=task_a.id,
        )
        result_b = ExecutionCoordinator(setup_session, queue_adapter).queue_task(
            tenant_id=tenant_b,
            task_id=task_b.id,
        )
        assert result_a.ok is True
        assert result_b.ok is True
        setup_session.commit()
    finally:
        setup_session.close()

    barrier = threading.Barrier(2)
    results: dict[str, str | None] = {}

    def claim(tenant_id: str, worker_name: str) -> None:
        session = session_factory()
        try:
            runtime = WorkerRuntimeService(session, queue_adapter)
            barrier.wait(timeout=5.0)
            claimed = runtime.claim_next_task(tenant_id=tenant_id, worker_id=worker_name)
            if claimed is not None:
                session.flush()
                results[tenant_id] = str(claimed.id)
            else:
                results[tenant_id] = None
        finally:
            session.close()

    thread_a = threading.Thread(target=claim, args=(tenant_a, "worker-rg-tenant-a"), daemon=True)
    thread_b = threading.Thread(target=claim, args=(tenant_b, "worker-rg-tenant-b"), daemon=True)
    thread_a.start()
    thread_b.start()
    thread_a.join(timeout=5.0)
    thread_b.join(timeout=5.0)
    assert not thread_a.is_alive()
    assert not thread_b.is_alive()

    assert results[tenant_a] == str(task_a.id)
    assert results[tenant_b] == str(task_b.id)

    verify_session = session_factory()
    try:
        verified_task_a = verify_session.get(ExecutionTask, task_a.id)
        verified_task_b = verify_session.get(ExecutionTask, task_b.id)
        assert verified_task_a is not None
        assert verified_task_b is not None
        assert verified_task_a.tenant_id == tenant_a
        assert verified_task_b.tenant_id == tenant_b
        assert verified_task_a.status == ExecutionTaskState.CLAIMED.value
        assert verified_task_b.status == ExecutionTaskState.CLAIMED.value

        leases_a = verify_session.scalars(
            select(WorkerLease).where(
                WorkerLease.tenant_id == tenant_a,
                WorkerLease.task_id == task_a.id,
            )
        ).all()
        leases_b = verify_session.scalars(
            select(WorkerLease).where(
                WorkerLease.tenant_id == tenant_b,
                WorkerLease.task_id == task_b.id,
            )
        ).all()
        assert len(leases_a) == 1
        assert len(leases_b) == 1
        assert leases_a[0].task_id == task_a.id
        assert leases_b[0].task_id == task_b.id
    finally:
        verify_session.close()


def test_rg_happy_execution_flow(durable_pg_session, queue_adapter, redis_client) -> None:
    pg_session = durable_pg_session
    tenant_id = str(uuid.uuid4())
    worker_id = "worker-rg-happy"
    _create_tenant(pg_session, tenant_id)
    task = _create_task(pg_session, tenant_id)

    QuotaEnforcementService(pg_session).check_and_record_task_creation(uuid.UUID(tenant_id))
    ExecutionCoordinator(pg_session, queue_adapter).queue_task(tenant_id=tenant_id, task_id=task.id)

    pg_session.commit()
    runtime = WorkerRuntimeService(pg_session, queue_adapter)
    claimed = runtime.claim_next_task(tenant_id=tenant_id, worker_id=worker_id)
    assert claimed is not None

    lease_id = uuid.UUID(str(claimed.metadata_json["worker_lease_id"]))
    runtime.heartbeat(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
    runtime.start_execution(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
    completed = runtime.complete(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
    pg_session.flush()

    assert completed.status == ExecutionTaskState.COMPLETED.value
    lease = pg_session.get(WorkerLease, lease_id)
    assert lease is not None
    assert lease.status == WorkerLeaseState.RELEASED.value
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:processing") == 0
    assert redis_client.get(f"ajenda:queue:{tenant_id}:lease:{task.id}") is None
    assert "task_completed" in _audit_actions(pg_session, tenant_id)


def test_rg_long_running_dispatcher_maintains_midflight_heartbeat(
    pg_engine,
    queue_adapter,
    monkeypatch,
) -> None:
    tenant_id = str(uuid.uuid4())
    worker_id = "worker-rg-long-running"
    task_type = "slow_success"
    session_factory = sessionmaker(
        bind=pg_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    setup_session = session_factory()
    try:
        _create_tenant(setup_session, tenant_id)
        task = _create_task(setup_session, tenant_id, metadata_json={"task_type": task_type})
        task_id = task.id

        QuotaEnforcementService(setup_session).check_and_record_task_creation(uuid.UUID(tenant_id))
        ExecutionCoordinator(setup_session, queue_adapter).queue_task(tenant_id=tenant_id, task_id=task_id)

        setup_session.commit()
        runtime = WorkerRuntimeService(setup_session, queue_adapter)
        claimed = runtime.claim_next_task(tenant_id=tenant_id, worker_id=worker_id)
        assert claimed is not None

        lease_id = uuid.UUID(str(claimed.metadata_json["worker_lease_id"]))
        runtime.heartbeat(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
        runtime.start_execution(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
        setup_session.commit()

        initial_lease = setup_session.get(WorkerLease, lease_id)
        assert initial_lease is not None
        initial_heartbeat_at = initial_lease.heartbeat_at
        assert initial_heartbeat_at is not None
    finally:
        setup_session.close()

    handler_started = threading.Event()
    handler_release = threading.Event()

    def slow_success_handler(task: ExecutionTask, context: dict[str, object]) -> dict[str, str]:
        handler_started.set()
        if not handler_release.wait(timeout=5.0):
            raise TimeoutError("slow_success handler timed out waiting for release signal")
        return {"status": "completed", "handler": "slow_success"}

    monkeypatch.setitem(task_dispatcher_module._HANDLER_REGISTRY, task_type, slow_success_handler)
    monkeypatch.setattr(task_dispatcher_module, "_HEARTBEAT_INTERVAL", 0.05)

    dispatcher = TaskDispatcher(
        session_factory=session_factory,
        queue=queue_adapter,
        worker_id=worker_id,
        tenant_id=tenant_id,
    )
    dispatch_thread = threading.Thread(
        target=dispatcher.execute,
        kwargs={"task_id": task_id, "lease_id": lease_id},
        daemon=True,
        name="dispatch-slow-success",
    )
    dispatch_thread.start()

    assert handler_started.wait(timeout=2.0)
    time.sleep(0.2)

    midflight_session = session_factory()
    try:
        midflight_task = midflight_session.get(ExecutionTask, task_id)
        midflight_lease = midflight_session.get(WorkerLease, lease_id)
        assert midflight_task is not None
        assert midflight_lease is not None
        assert midflight_task.status == ExecutionTaskState.RUNNING.value
        assert midflight_lease.status == WorkerLeaseState.ACTIVE.value
        assert midflight_lease.heartbeat_at is not None
        assert midflight_lease.heartbeat_at > initial_heartbeat_at
    finally:
        midflight_session.close()

    handler_release.set()
    dispatch_thread.join(timeout=5.0)
    assert not dispatch_thread.is_alive()

    final_session = session_factory()
    try:
        final_task = final_session.get(ExecutionTask, task_id)
        final_lease = final_session.get(WorkerLease, lease_id)
        assert final_task is not None
        assert final_lease is not None
        assert final_task.status == ExecutionTaskState.COMPLETED.value
        assert final_lease.status == WorkerLeaseState.RELEASED.value
        actions = _audit_actions(final_session, tenant_id)
        assert "task_completed" in actions
        assert "task_failed" not in actions
    finally:
        final_session.close()


def test_rg_started_work_interrupted_before_completion_recovers_safely(
    durable_pg_session,
    queue_adapter,
    redis_client,
) -> None:
    pg_session = durable_pg_session
    tenant_id = str(uuid.uuid4())
    worker_id = "worker-rg-interrupted"
    _create_tenant(pg_session, tenant_id)
    task = _create_task(pg_session, tenant_id)

    QuotaEnforcementService(pg_session).check_and_record_task_creation(uuid.UUID(tenant_id))
    ExecutionCoordinator(pg_session, queue_adapter).queue_task(tenant_id=tenant_id, task_id=task.id)

    pg_session.commit()
    runtime = WorkerRuntimeService(pg_session, queue_adapter)
    claimed = runtime.claim_next_task(tenant_id=tenant_id, worker_id=worker_id)
    assert claimed is not None

    lease_id = uuid.UUID(str(claimed.metadata_json["worker_lease_id"]))
    runtime.heartbeat(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
    started = runtime.start_execution(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
    assert started.status == ExecutionTaskState.RUNNING.value

    lease = pg_session.get(WorkerLease, lease_id)
    assert lease is not None
    lease.heartbeat_at = datetime.now(UTC) - timedelta(minutes=10)
    pg_session.flush()

    summary = RuntimeMaintainer(pg_session, queue_adapter, expiry_seconds=30, max_retries=3).recover_expired_leases()
    pg_session.flush()

    pg_session.refresh(task)
    pg_session.refresh(lease)
    actions = _audit_actions(pg_session, tenant_id)

    assert summary.expired_lease_count == 1
    assert summary.requeued_task_count == 1
    assert summary.dead_lettered_count == 0
    assert task.status == ExecutionTaskState.QUEUED.value
    assert task.retry_count == 1
    assert lease.status == WorkerLeaseState.EXPIRED.value, (
        "releasing the Redis processing claim must not relabel the expired database lease as released"
    )
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:pending") >= 1
    assert "lease_expired_task_requeued" in actions
    assert "task_completed" not in actions
    assert "task_failed" not in actions


def test_rg_duplicate_completion_rejected_without_processing_regression(
    durable_pg_session,
    queue_adapter,
    redis_client,
) -> None:
    pg_session = durable_pg_session
    tenant_id = str(uuid.uuid4())
    worker_id = "worker-rg-duplicate-complete"
    _create_tenant(pg_session, tenant_id)
    task = _create_task(pg_session, tenant_id)

    QuotaEnforcementService(pg_session).check_and_record_task_creation(uuid.UUID(tenant_id))
    ExecutionCoordinator(pg_session, queue_adapter).queue_task(tenant_id=tenant_id, task_id=task.id)

    pg_session.commit()
    runtime = WorkerRuntimeService(pg_session, queue_adapter)
    claimed = runtime.claim_next_task(tenant_id=tenant_id, worker_id=worker_id)
    assert claimed is not None

    lease_id = uuid.UUID(str(claimed.metadata_json["worker_lease_id"]))
    runtime.heartbeat(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
    runtime.start_execution(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
    runtime.complete(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
    pg_session.flush()

    first_completed_audit_count = len(
        [action for action in _audit_actions(pg_session, tenant_id) if action == "task_completed"]
    )

    with pytest.raises(ValueError, match="completion requires the current active claim"):
        runtime.complete(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)

    pg_session.refresh(task)
    lease = pg_session.get(WorkerLease, lease_id)
    assert lease is not None

    second_completed_audit_count = len(
        [action for action in _audit_actions(pg_session, tenant_id) if action == "task_completed"]
    )

    assert task.status == ExecutionTaskState.COMPLETED.value
    assert lease.status == WorkerLeaseState.RELEASED.value
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:processing") == 0
    assert redis_client.get(f"ajenda:queue:{tenant_id}:lease:{task.id}") is None
    assert first_completed_audit_count == 1
    assert second_completed_audit_count == 1


def test_rg_forced_failure_path(durable_pg_session, queue_adapter, redis_client) -> None:
    pg_session = durable_pg_session
    tenant_id = str(uuid.uuid4())
    worker_id = "worker-rg-fail"
    _create_tenant(pg_session, tenant_id)
    task = _create_task(pg_session, tenant_id, metadata_json={"task_type": "force_fail"})

    QuotaEnforcementService(pg_session).check_and_record_task_creation(uuid.UUID(tenant_id))
    ExecutionCoordinator(pg_session, queue_adapter).queue_task(tenant_id=tenant_id, task_id=task.id)

    pg_session.commit()
    runtime = WorkerRuntimeService(pg_session, queue_adapter)
    claimed = runtime.claim_next_task(tenant_id=tenant_id, worker_id=worker_id)
    assert claimed is not None
    lease_id = uuid.UUID(str(claimed.metadata_json["worker_lease_id"]))
    runtime.start_execution(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
    failed = runtime.fail(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id, reason="forced failure")
    pg_session.flush()

    assert failed.status == ExecutionTaskState.FAILED.value
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:dead_letter") >= 1
    assert "task_failed" in _audit_actions(pg_session, tenant_id)


def test_rg_claimed_recovery(pg_session, queue_adapter, redis_client) -> None:
    tenant_id = str(uuid.uuid4())
    _create_tenant(pg_session, tenant_id)
    task = _create_task(pg_session, tenant_id, status=ExecutionTaskState.CLAIMED)
    lease = WorkerLease(
        tenant_id=tenant_id,
        task_id=task.id,
        holder_identity="worker-stale",
        status=WorkerLeaseState.CLAIMED.value,
        heartbeat_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    pg_session.add(lease)
    pg_session.flush()
    _prime_processing_payload(
        queue_adapter,
        tenant_id=tenant_id,
        task_id=task.id,
        mission_id=task.mission_id,
        worker_id=lease.holder_identity,
    )

    summary = RuntimeMaintainer(pg_session, queue_adapter, expiry_seconds=30).recover_expired_leases()
    pg_session.flush()

    assert summary.expired_lease_count == 1
    assert summary.requeued_task_count == 1
    pg_session.refresh(task)
    pg_session.refresh(lease)
    assert task.status == ExecutionTaskState.QUEUED.value
    assert lease.status == WorkerLeaseState.EXPIRED.value
    assert "claimed_task_requeued_on_lease_expiry" in _audit_actions(pg_session, tenant_id)


def test_rg_running_recovery_and_retry_exhaustion(pg_session, queue_adapter) -> None:
    tenant_id = str(uuid.uuid4())
    _create_tenant(pg_session, tenant_id)

    requeue_task = _create_task(pg_session, tenant_id, status=ExecutionTaskState.RUNNING)
    exhaust_task = _create_task(pg_session, tenant_id, status=ExecutionTaskState.RUNNING)
    exhaust_task.retry_count = 3

    stale_a = WorkerLease(
        tenant_id=tenant_id,
        task_id=requeue_task.id,
        holder_identity="worker-a",
        status=WorkerLeaseState.ACTIVE.value,
        heartbeat_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    stale_b = WorkerLease(
        tenant_id=tenant_id,
        task_id=exhaust_task.id,
        holder_identity="worker-b",
        status=WorkerLeaseState.ACTIVE.value,
        heartbeat_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    pg_session.add_all([stale_a, stale_b])
    pg_session.flush()
    _prime_processing_payload(
        queue_adapter,
        tenant_id=tenant_id,
        task_id=requeue_task.id,
        mission_id=requeue_task.mission_id,
        worker_id=stale_a.holder_identity,
    )
    _prime_processing_payload(
        queue_adapter,
        tenant_id=tenant_id,
        task_id=exhaust_task.id,
        mission_id=exhaust_task.mission_id,
        worker_id=stale_b.holder_identity,
    )

    summary = RuntimeMaintainer(pg_session, queue_adapter, expiry_seconds=30, max_retries=3).recover_expired_leases()
    pg_session.flush()

    pg_session.refresh(requeue_task)
    pg_session.refresh(exhaust_task)
    assert summary.expired_lease_count == 2
    assert requeue_task.status == ExecutionTaskState.QUEUED.value
    assert requeue_task.retry_count == 1
    assert exhaust_task.status == ExecutionTaskState.DEAD_LETTERED.value


def test_rg_recovery_safety_only_stale_mutates(pg_session, queue_adapter) -> None:
    tenant_id = str(uuid.uuid4())
    _create_tenant(pg_session, tenant_id)

    stale = _create_task(pg_session, tenant_id, status=ExecutionTaskState.CLAIMED)
    healthy = _create_task(pg_session, tenant_id, status=ExecutionTaskState.RUNNING)

    stale_lease = WorkerLease(
        tenant_id=tenant_id,
        task_id=stale.id,
        holder_identity="worker-stale",
        status=WorkerLeaseState.ACTIVE.value,
        heartbeat_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    healthy_lease = WorkerLease(
        tenant_id=tenant_id,
        task_id=healthy.id,
        holder_identity="worker-healthy",
        status=WorkerLeaseState.ACTIVE.value,
        heartbeat_at=datetime.now(UTC) - timedelta(seconds=5),
    )
    pg_session.add_all([stale_lease, healthy_lease])
    pg_session.flush()
    _prime_processing_payload(
        queue_adapter,
        tenant_id=tenant_id,
        task_id=stale.id,
        mission_id=stale.mission_id,
        worker_id=stale_lease.holder_identity,
    )

    RuntimeMaintainer(pg_session, queue_adapter, expiry_seconds=60).recover_expired_leases()
    pg_session.flush()

    pg_session.refresh(stale)
    pg_session.refresh(healthy)
    pg_session.refresh(stale_lease)
    pg_session.refresh(healthy_lease)

    assert stale.status == ExecutionTaskState.QUEUED.value
    assert stale_lease.status == WorkerLeaseState.EXPIRED.value
    assert healthy.status == ExecutionTaskState.RUNNING.value
    assert healthy_lease.status == WorkerLeaseState.ACTIVE.value


def test_rg_duplicate_active_lease_claim_rejected_with_queue_compensation(
    durable_pg_session,
    queue_adapter,
    redis_client,
) -> None:
    pg_session = durable_pg_session
    tenant_id = str(uuid.uuid4())
    worker_id = "worker-duplicate-claim"
    _create_tenant(pg_session, tenant_id)
    task = _create_task(pg_session, tenant_id)

    QuotaEnforcementService(pg_session).check_and_record_task_creation(uuid.UUID(tenant_id))
    ExecutionCoordinator(pg_session, queue_adapter).queue_task(tenant_id=tenant_id, task_id=task.id)

    existing_lease = WorkerLease(
        tenant_id=tenant_id,
        task_id=task.id,
        holder_identity="worker-existing",
        status=WorkerLeaseState.ACTIVE.value,
        heartbeat_at=datetime.now(UTC),
    )
    pg_session.add(existing_lease)
    pg_session.flush()

    pg_session.commit()
    runtime = WorkerRuntimeService(pg_session, queue_adapter)
    with pytest.raises(ValueError, match="task already has an active lease"):
        runtime.claim_next_task(tenant_id=tenant_id, worker_id=worker_id)

    task = pg_session.get(ExecutionTask, task.id)
    assert task is not None
    leases = pg_session.scalars(
        select(WorkerLease).where(
            WorkerLease.tenant_id == tenant_id,
            WorkerLease.task_id == task.id,
        )
    ).all()

    assert task.status == ExecutionTaskState.QUEUED.value
    assert len(leases) == 1
    assert leases[0].id == existing_lease.id
    assert leases[0].status == WorkerLeaseState.ACTIVE.value
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:pending") >= 1
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:processing") == 0
    assert redis_client.get(f"ajenda:queue:{tenant_id}:lease:{task.id}") is None


def test_rg_pending_review_policy_gate(pg_session, queue_adapter, redis_client) -> None:
    tenant_id = str(uuid.uuid4())
    _create_tenant(pg_session, tenant_id)
    task = _create_task(
        pg_session,
        tenant_id,
        compliance_category="employment",
        jurisdiction="US-NY",
        requires_human_review=False,
        metadata_json={},
    )

    QuotaEnforcementService(pg_session).check_and_record_task_creation(uuid.UUID(tenant_id))
    result = ExecutionCoordinator(pg_session, queue_adapter).queue_task(tenant_id=tenant_id, task_id=task.id)
    pg_session.flush()

    assert result.ok is False
    pg_session.refresh(task)
    assert task.status == ExecutionTaskState.PENDING_REVIEW.value
    assert task.requires_human_review is True
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:pending") == 0

    actions = _audit_actions(pg_session, tenant_id)
    assert "task_pending_review" in actions


def test_rg_dead_letter_queue_interruption_rolls_back_authoritative_state(
    pg_session,
    queue_adapter,
    redis_client,
    monkeypatch,
) -> None:
    tenant_id = str(uuid.uuid4())
    _create_tenant(pg_session, tenant_id)
    task = _create_task(pg_session, tenant_id, status=ExecutionTaskState.FAILED)

    initial_dead_letter_len = redis_client.llen(f"ajenda:queue:{tenant_id}:dead_letter")

    def interrupted_dead_letter_move(*args, **kwargs) -> QueueOperationResult:
        return QueueOperationResult(ok=False, reason="redis unavailable during dead-letter move")

    monkeypatch.setattr(queue_adapter, "move_to_dead_letter", interrupted_dead_letter_move)

    coordinator = ExecutionCoordinator(pg_session, queue_adapter)
    with pytest.raises(ValueError, match="redis unavailable during dead-letter move"):
        coordinator.mark_dead_letter(
            tenant_id=tenant_id,
            task_id=task.id,
            reason="retry budget exhausted",
        )

    pg_session.refresh(task)
    governance_events = pg_session.scalars(
        select(GovernanceEvent).where(
            GovernanceEvent.tenant_id == tenant_id,
            GovernanceEvent.event_type == "dead_letter",
        )
    ).all()

    assert task.status == ExecutionTaskState.FAILED.value
    assert governance_events == []
    assert redis_client.llen(f"ajenda:queue:{tenant_id}:dead_letter") == initial_dead_letter_len
