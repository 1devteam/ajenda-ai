from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker

from backend.db.tenant_session import open_tenant_session
from backend.domain.enums import ExecutionTaskState, WorkerLeaseState
from backend.domain.execution_task import ExecutionTask
from backend.domain.mission import Mission
from backend.domain.tenant import Tenant
from backend.domain.worker_lease import WorkerLease
from backend.services.execution_coordinator import ExecutionCoordinator
from backend.services.quota_enforcement import QuotaEnforcementService
from backend.services.runtime_maintainer import RuntimeMaintainer
from backend.services.worker_runtime_service import WorkerRuntimeService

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


def _create_task(pg_session, tenant_id: str) -> ExecutionTask:
    mission = Mission(tenant_id=tenant_id, objective="RG mission", status="running")
    pg_session.add(mission)
    pg_session.flush()
    task = ExecutionTask(
        tenant_id=tenant_id,
        mission_id=mission.id,
        title="RG task",
        description="RG task description",
        status=ExecutionTaskState.PLANNED.value,
        metadata_json={},
        compliance_category="operational",
        jurisdiction="US-ALL",
        requires_human_review=False,
    )
    pg_session.add(task)
    pg_session.flush()
    return task


def _claim_concurrently(
    session_factory,
    queue_adapter,
    tenant_ids: tuple[str, str],
) -> dict[str, str | None]:
    barrier = threading.Barrier(2)
    results: dict[str, str | None] = {}

    def claim(tenant_id: str, worker_name: str) -> None:
        session = session_factory()
        try:
            runtime = WorkerRuntimeService(session, queue_adapter)
            barrier.wait(timeout=5.0)
            claimed = runtime.claim_next_task(
                tenant_id=tenant_id,
                worker_id=worker_name,
            )
            if claimed is not None:
                session.flush()
                results[tenant_id] = str(claimed.id)
                session.commit()
            else:
                results[tenant_id] = None
        finally:
            session.close()

    thread_a = threading.Thread(
        target=claim,
        args=(tenant_ids[0], "worker-rg-mixed-a"),
        daemon=True,
    )
    thread_b = threading.Thread(
        target=claim,
        args=(tenant_ids[1], "worker-rg-mixed-b"),
        daemon=True,
    )
    thread_a.start()
    thread_b.start()
    thread_a.join(timeout=5.0)
    thread_b.join(timeout=5.0)
    assert not thread_a.is_alive()
    assert not thread_b.is_alive()
    return results


def test_rg_mixed_tenant_selective_recovery_leaves_healthy_claim_untouched(
    pg_engine,
    queue_adapter,
    redis_client,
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
        assert (
            ExecutionCoordinator(setup_session, queue_adapter)
            .queue_task(
                tenant_id=tenant_a,
                task_id=task_a.id,
            )
            .ok
            is True
        )
        assert (
            ExecutionCoordinator(setup_session, queue_adapter)
            .queue_task(
                tenant_id=tenant_b,
                task_id=task_b.id,
            )
            .ok
            is True
        )
        setup_session.commit()
    finally:
        setup_session.close()

    results = _claim_concurrently(session_factory, queue_adapter, (tenant_a, tenant_b))
    assert results[tenant_a] == str(task_a.id)
    assert results[tenant_b] == str(task_b.id)

    recovery_session = session_factory()
    try:
        task_row_a = recovery_session.get(ExecutionTask, task_a.id)
        task_row_b = recovery_session.get(ExecutionTask, task_b.id)
        assert task_row_a is not None
        assert task_row_b is not None
        lease_a = recovery_session.get(
            WorkerLease,
            uuid.UUID(str(task_row_a.metadata_json["worker_lease_id"])),
        )
        lease_b = recovery_session.get(
            WorkerLease,
            uuid.UUID(str(task_row_b.metadata_json["worker_lease_id"])),
        )
        assert lease_a is not None
        assert lease_b is not None
        lease_b.heartbeat_at = datetime.now(UTC) - timedelta(minutes=10)
        recovery_session.flush()

        summary = RuntimeMaintainer(
            recovery_session,
            queue_adapter,
            expiry_seconds=30,
            max_retries=3,
        ).recover_expired_leases()
        recovery_session.flush()
        assert summary.expired_lease_count == 1
        assert summary.requeued_task_count == 1
        assert summary.dead_lettered_count == 0
    finally:
        recovery_session.close()

    assert redis_client.llen(f"ajenda:queue:{tenant_a}:processing") == 1
    assert redis_client.get(f"ajenda:queue:{tenant_a}:lease:{task_a.id}") is not None
    assert redis_client.llen(f"ajenda:queue:{tenant_a}:pending") == 0
    assert redis_client.llen(f"ajenda:queue:{tenant_b}:processing") == 0
    assert redis_client.get(f"ajenda:queue:{tenant_b}:lease:{task_b.id}") is None
    assert redis_client.llen(f"ajenda:queue:{tenant_b}:pending") >= 1

    verify_session = session_factory()
    try:
        verified_a = verify_session.get(ExecutionTask, task_a.id)
        verified_b = verify_session.get(ExecutionTask, task_b.id)
        assert verified_a is not None
        assert verified_a.status == ExecutionTaskState.CLAIMED.value
        assert verified_a.retry_count == 0
        assert verified_b is not None
        assert verified_b.status == ExecutionTaskState.QUEUED.value
        assert verified_b.retry_count == 1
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
        assert leases_a[0].status == WorkerLeaseState.CLAIMED.value
        assert len(leases_b) == 1
        assert leases_b[0].status == WorkerLeaseState.EXPIRED.value
    finally:
        verify_session.close()


def test_rg_mixed_tenant_selective_recovery_dead_letters_only_expired_tenant(
    pg_engine,
    queue_adapter,
    redis_client,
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
        assert (
            ExecutionCoordinator(setup_session, queue_adapter)
            .queue_task(
                tenant_id=tenant_a,
                task_id=task_a.id,
            )
            .ok
            is True
        )
        assert (
            ExecutionCoordinator(setup_session, queue_adapter)
            .queue_task(
                tenant_id=tenant_b,
                task_id=task_b.id,
            )
            .ok
            is True
        )
        setup_session.commit()
    finally:
        setup_session.close()

    results = _claim_concurrently(session_factory, queue_adapter, (tenant_a, tenant_b))
    assert results[tenant_a] == str(task_a.id)
    assert results[tenant_b] == str(task_b.id)

    recovery_session = session_factory()
    try:
        task_row_a = recovery_session.get(ExecutionTask, task_a.id)
        task_row_b = recovery_session.get(ExecutionTask, task_b.id)
        assert task_row_a is not None
        assert task_row_b is not None
        lease_a = recovery_session.get(
            WorkerLease,
            uuid.UUID(str(task_row_a.metadata_json["worker_lease_id"])),
        )
        lease_b = recovery_session.get(
            WorkerLease,
            uuid.UUID(str(task_row_b.metadata_json["worker_lease_id"])),
        )
        assert lease_a is not None
        assert lease_b is not None
        task_row_b.retry_count = 3
        lease_b.heartbeat_at = datetime.now(UTC) - timedelta(minutes=10)
        recovery_session.flush()

        summary = RuntimeMaintainer(
            recovery_session,
            queue_adapter,
            expiry_seconds=30,
            max_retries=3,
        ).recover_expired_leases()
        recovery_session.flush()
        assert summary.expired_lease_count == 1
        assert summary.requeued_task_count == 0
        assert summary.dead_lettered_count == 1
    finally:
        recovery_session.close()

    assert redis_client.llen(f"ajenda:queue:{tenant_a}:processing") == 1
    assert redis_client.get(f"ajenda:queue:{tenant_a}:lease:{task_a.id}") is not None
    assert redis_client.llen(f"ajenda:queue:{tenant_a}:pending") == 0
    assert redis_client.llen(f"ajenda:queue:{tenant_b}:processing") == 0
    assert redis_client.get(f"ajenda:queue:{tenant_b}:lease:{task_b.id}") is None
    assert redis_client.llen(f"ajenda:queue:{tenant_b}:pending") == 0

    verify_session = session_factory()
    try:
        verified_a = verify_session.get(ExecutionTask, task_a.id)
        verified_b = verify_session.get(ExecutionTask, task_b.id)
        assert verified_a is not None
        assert verified_a.status == ExecutionTaskState.CLAIMED.value
        assert verified_a.retry_count == 0
        assert verified_b is not None
        assert verified_b.status == ExecutionTaskState.DEAD_LETTERED.value
        assert verified_b.retry_count == 3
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
        assert leases_a[0].status == WorkerLeaseState.CLAIMED.value
        assert len(leases_b) == 1
        assert leases_b[0].status == WorkerLeaseState.EXPIRED.value
    finally:
        verify_session.close()


def test_rg_mixed_tenant_selective_recovery_preserves_healthy_running_tenant(
    pg_engine,
    queue_adapter,
    redis_client,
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
        assert (
            ExecutionCoordinator(setup_session, queue_adapter)
            .queue_task(
                tenant_id=tenant_a,
                task_id=task_a.id,
            )
            .ok
            is True
        )
        assert (
            ExecutionCoordinator(setup_session, queue_adapter)
            .queue_task(
                tenant_id=tenant_b,
                task_id=task_b.id,
            )
            .ok
            is True
        )
        setup_session.commit()
    finally:
        setup_session.close()

    results = _claim_concurrently(session_factory, queue_adapter, (tenant_a, tenant_b))
    assert results[tenant_a] == str(task_a.id)
    assert results[tenant_b] == str(task_b.id)

    mutation_session = session_factory()
    try:
        runtime = WorkerRuntimeService(mutation_session, queue_adapter)
        task_row_a = mutation_session.get(ExecutionTask, task_a.id)
        task_row_b = mutation_session.get(ExecutionTask, task_b.id)
        assert task_row_a is not None
        assert task_row_b is not None
        lease_a = mutation_session.get(
            WorkerLease,
            uuid.UUID(str(task_row_a.metadata_json["worker_lease_id"])),
        )
        lease_b = mutation_session.get(
            WorkerLease,
            uuid.UUID(str(task_row_b.metadata_json["worker_lease_id"])),
        )
        assert lease_a is not None
        assert lease_b is not None

        runtime.start_execution(
            tenant_id=tenant_a,
            lease_id=lease_a.id,
            worker_id="worker-rg-mixed-a",
        )
        task_row_b.retry_count = 3
        lease_b.heartbeat_at = datetime.now(UTC) - timedelta(minutes=10)
        mutation_session.flush()

        summary = RuntimeMaintainer(
            mutation_session,
            queue_adapter,
            expiry_seconds=30,
            max_retries=3,
        ).recover_expired_leases()
        mutation_session.flush()
        assert summary.expired_lease_count == 1
        assert summary.requeued_task_count == 0
        assert summary.dead_lettered_count == 1
    finally:
        mutation_session.close()

    assert redis_client.llen(f"ajenda:queue:{tenant_a}:processing") == 1
    assert redis_client.get(f"ajenda:queue:{tenant_a}:lease:{task_a.id}") is not None
    assert redis_client.llen(f"ajenda:queue:{tenant_a}:pending") == 0
    assert redis_client.llen(f"ajenda:queue:{tenant_b}:processing") == 0
    assert redis_client.get(f"ajenda:queue:{tenant_b}:lease:{task_b.id}") is None
    assert redis_client.llen(f"ajenda:queue:{tenant_b}:pending") == 0

    verify_session = session_factory()
    try:
        verified_a = verify_session.get(ExecutionTask, task_a.id)
        verified_b = verify_session.get(ExecutionTask, task_b.id)
        assert verified_a is not None
        assert verified_a.status == ExecutionTaskState.RUNNING.value
        assert verified_a.retry_count == 0
        assert verified_b is not None
        assert verified_b.status == ExecutionTaskState.DEAD_LETTERED.value
        assert verified_b.retry_count == 3
        leases_a = verify_session.scalars(
            select(WorkerLease).where(
                WorkerLease.tenant_id == tenant_a,
                WorkerLease.task_id == task_a.id,
            )
        ).all()
        assert len(leases_a) == 1
        assert leases_a[0].status == WorkerLeaseState.ACTIVE.value
        leases_b = verify_session.scalars(
            select(WorkerLease).where(
                WorkerLease.tenant_id == tenant_b,
                WorkerLease.task_id == task_b.id,
            )
        ).all()
        assert len(leases_b) == 1
        assert leases_b[0].status == WorkerLeaseState.EXPIRED.value
    finally:
        verify_session.close()


def test_scoped_maintenance_does_not_recover_another_expired_tenant_under_privileged_connection(
    pg_engine, queue_adapter, redis_client,
) -> None:
    """Explicit query scoping must protect tenants even before role cutover."""
    tenant_a, tenant_b = str(uuid.uuid4()), str(uuid.uuid4())
    factory = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False)
    with factory.begin() as session:
        assert session.scalar(text(
            "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
        )) is True
        _create_tenant(session, tenant_a)
        _create_tenant(session, tenant_b)
        task_a = _create_task(session, tenant_a)
        task_b = _create_task(session, tenant_b)
        task_ids = (task_a.id, task_b.id)
        for tenant_id, task in ((tenant_a, task_a), (tenant_b, task_b)):
            QuotaEnforcementService(session).check_and_record_task_creation(uuid.UUID(tenant_id))
            assert ExecutionCoordinator(session, queue_adapter).queue_task(
                tenant_id=tenant_id, task_id=task.id
            ).ok

    assert _claim_concurrently(factory, queue_adapter, (tenant_a, tenant_b)) == {
        tenant_a: str(task_ids[0]), tenant_b: str(task_ids[1]),
    }
    lease_ids = []
    with factory.begin() as session:
        for task_id in task_ids:
            task = session.get(ExecutionTask, task_id)
            assert task is not None
            lease_id = uuid.UUID(str(task.metadata_json["worker_lease_id"]))
            lease = session.get(WorkerLease, lease_id)
            assert lease is not None
            lease.heartbeat_at = datetime.now(UTC) - timedelta(minutes=10)
            lease_ids.append(lease_id)

    with open_tenant_session(factory, tenant_a) as session:
        summary = RuntimeMaintainer(session, queue_adapter, tenant_id=tenant_a).recover_expired_leases()
        session.commit()
    assert summary.expired_lease_count == summary.requeued_task_count == 1
    with factory() as session:
        task_a, task_b = (session.get(ExecutionTask, task_id) for task_id in task_ids)
        lease_a, lease_b = (session.get(WorkerLease, lease_id) for lease_id in lease_ids)
        assert task_a is not None and task_b is not None
        assert lease_a is not None and lease_b is not None
        assert task_a.status == ExecutionTaskState.QUEUED.value
        assert task_b.status == ExecutionTaskState.CLAIMED.value and task_b.retry_count == 0
        assert lease_a.status == WorkerLeaseState.EXPIRED.value
        assert lease_b.status == WorkerLeaseState.CLAIMED.value
    assert redis_client.llen(f"ajenda:queue:{tenant_b}:processing") == 1
    assert redis_client.llen(f"ajenda:queue:{tenant_b}:pending") == 0

    with open_tenant_session(factory, tenant_b) as session:
        summary = RuntimeMaintainer(session, queue_adapter, tenant_id=tenant_b).recover_expired_leases()
        session.commit()
    assert summary.expired_lease_count == summary.requeued_task_count == 1
