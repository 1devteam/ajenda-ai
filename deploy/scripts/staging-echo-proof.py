#!/usr/bin/env python3
"""Diagnostic echo workload using existing API admission and actual worker execution.

Run only in a dedicated proof deployment. This is not a customer mission proof.
The host wrappers stream this source into the selected existing containers.
"""
from __future__ import annotations

import argparse
import json
import time
import uuid
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def select_tenant(mode: str, configured: str) -> uuid.UUID:
    """Multi-tenant workers discover a fresh fixture; single workers use their pin."""
    if mode == "multi":
        return uuid.uuid4()
    if mode != "single":
        raise ValueError("Unsupported worker tenant mode")
    return uuid.UUID(configured)


def queue_target(url: str) -> tuple[str, str | None, int | None, str]:
    """Compare routing, not passwords; never serialize credentials."""
    parsed = urlsplit(url)
    require(parsed.scheme in {"redis", "rediss"} and bool(parsed.hostname), "Invalid Redis routing")
    return parsed.scheme, parsed.hostname, parsed.port, parsed.path


def metric_value(body: str, name: str) -> int:
    samples = [line.split()[1:] for line in body.splitlines() if line.split() and line.split()[0] == name]
    require(len(samples) == 1 and len(samples[0]) == 1, f"Missing or ambiguous metric: {name}")
    value = int(samples[0][0])
    require(value >= 0, f"Negative metric: {name}")
    return value


def metrics() -> tuple[int, int]:
    # This runs inside the selected API container, not against an arbitrary host port.
    with build_opener(ProxyHandler({})).open("http://127.0.0.1:8000/v1/observability/metrics", timeout=10) as response:
        body = response.read().decode()
    return metric_value(body, "ajenda_dead_letter_count"), metric_value(body, "ajenda_active_leases")


def database_target(runtime: Any) -> list[str | int]:
    from sqlalchemy import text

    with runtime.session_context() as session:
        row = session.execute(text("SELECT current_database(), host(inet_server_addr()), inet_server_port()")).one()
        return list(row)


def worker_identity() -> dict[str, Any]:
    from backend.app.config import get_settings
    from backend.db.session import DatabaseRuntime

    settings = get_settings()
    require(settings.required_database_role("worker", settings.database_url) == "ajenda_worker",
            "Restricted worker identity required")
    require(settings.queue_adapter == "redis" and bool(settings.queue_url), "Redis worker required")
    runtime = DatabaseRuntime(settings, process="worker")
    try:
        return {"database": database_target(runtime), "queue": queue_target(settings.queue_url),
                "mode": settings.worker_tenant_mode, "tenant": settings.worker_tenant_id}
    finally:
        runtime.dispose()


def prove(worker: dict[str, Any], count: int, timeout: int, poll: int) -> None:
    from sqlalchemy import select
    from backend.app.config import get_settings
    from backend.db.session import DatabaseRuntime
    from backend.domain.enums import ExecutionTaskState, WorkerLeaseState
    from backend.domain.execution_task import ExecutionTask
    from backend.domain.lineage_record import LineageRecord
    from backend.domain.mission import Mission
    from backend.domain.runtime_queue_dispatch import RuntimeQueueDispatch
    from backend.domain.tenant import Tenant
    from backend.domain.worker_lease import WorkerLease
    from backend.queue import build_queue_adapter
    from backend.services.execution_coordinator import ExecutionCoordinator
    from backend.services.quota_enforcement import QuotaEnforcementService

    require(count > 0 and timeout > 0 and poll > 0, "Positive count, timeout and poll required")
    settings = get_settings()
    require(settings.required_database_role("api", settings.database_url) == "ajenda_api",
            "Restricted API identity required")
    require(settings.queue_adapter == "redis" and bool(settings.queue_url), "Redis API required")
    runtime = DatabaseRuntime(settings, process="api")
    try:
        require(database_target(runtime) == worker["database"], "API and worker database targets differ")
        require(list(queue_target(settings.queue_url)) == worker["queue"], "API and worker queue targets differ")
        queue = build_queue_adapter(settings)
        require(queue.ping(), "Queue not ready")
        tenant_uuid = select_tenant(worker["mode"], worker["tenant"])
        tenant_id = str(tenant_uuid)
        require(queue.pending_depth(tenant_id=tenant_id) == 0 and not queue.list_processing(tenant_id=tenant_id)
                and not queue.list_dead_letter(tenant_id=tenant_id), "Proof tenant queue is not empty")
        before_dead, before_active = metrics()
        # Never reuse an existing tenant, including a configured single-tenant pin.
        with runtime.session_context() as session:
            require(session.get(Tenant, tenant_uuid) is None, "Proof tenant already exists; refusing mutation")
            session.add(Tenant(id=tenant_uuid, name="Staging echo proof", slug=f"echo-proof-{tenant_uuid.hex}", plan="free"))
        print(f"Synthetic tenant: {tenant_id}; baseline dead_letters={before_dead} active_leases={before_active}", flush=True)
        expected: dict[uuid.UUID, str] = {}
        with runtime.tenant_session_context(tenant_id) as session:
            quota = QuotaEnforcementService(session)
            quota.check_and_record_mission_creation(tenant_uuid)
            quota.check_and_record_task_creation(tenant_uuid, count=count)
            mission = Mission(tenant_id=tenant_id, objective="staging echo proof", status="running")
            session.add(mission)
            session.flush()
            coordinator = ExecutionCoordinator(session, queue)
            for index in range(count):
                message = f"proof-{index}"
                task = ExecutionTask(tenant_id=tenant_id, mission_id=mission.id, title=f"Echo proof {index}",
                                     description="Synthetic diagnostic", status=ExecutionTaskState.PLANNED.value,
                                     metadata_json={"task_type": "echo", "input": {"message": message}},
                                     compliance_category="operational", jurisdiction="US-ALL", requires_human_review=False)
                session.add(task)
                session.flush()
                expected[task.id] = message
                result = coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)
                require(result.ok, f"Canonical admission denied: {result.reason}")
            require(queue.pending_depth(tenant_id=tenant_id) == 0, "Queue published before commit")
        print(f"PASS: API quota, tenant-scoped persistence and governed admission for {count} tasks", flush=True)
        deadline = time.monotonic() + timeout
        while True:
            with runtime.tenant_session_context(tenant_id) as session:
                tasks = session.scalars(select(ExecutionTask).where(ExecutionTask.id.in_(expected))).all()
                require(len(tasks) == count, "Proof task missing")
                require(all(task.status not in {"failed", "dead_lettered", "cancelled", "pending_review"} for task in tasks),
                        "Proof task failed or was held")
                done = sum(task.status == ExecutionTaskState.COMPLETED.value for task in tasks)
            print(f"Completed: {done}/{count}", flush=True)
            if done == count and queue.pending_depth(tenant_id=tenant_id) == 0 and not queue.list_processing(tenant_id=tenant_id):
                break
            require(time.monotonic() < deadline, "Proof deadline exceeded")
            time.sleep(poll)
        with runtime.tenant_session_context(tenant_id) as session:
            leases: set[uuid.UUID] = set()
            for task_id, message in expected.items():
                task = session.get(ExecutionTask, task_id)
                require(task is not None and task.status == ExecutionTaskState.COMPLETED.value, "Missing terminal task")
                lease_id = uuid.UUID(task.metadata_json["worker_lease_id"])
                require(lease_id not in leases, "Shared worker lease")
                leases.add(lease_id)
                lease = session.get(WorkerLease, lease_id)
                require(lease is not None and lease.task_id == task_id and lease.status == WorkerLeaseState.RELEASED.value,
                        "Lease ownership or release mismatch")
                dispatch = session.scalar(select(RuntimeQueueDispatch).where(RuntimeQueueDispatch.task_id == task_id))
                require(dispatch is not None and dispatch.status == "published" and dispatch.published_at is not None,
                        "Durable dispatch not acknowledged")
                lineage = session.scalars(select(LineageRecord).where(LineageRecord.task_id == task_id,
                    LineageRecord.worker_lease_id == lease_id, LineageRecord.relationship_type == "task_output")).all()
                require(len(lineage) == 1 and lineage[0].relationship_reason == "echo handler completed"
                        and lineage[0].metadata_json == {"handler": "echo", "input": {"message": message},
                                                        "output": {"message": message}, "status": "completed"},
                        "Echo lineage mismatch")
        require(not queue.list_dead_letter(tenant_id=tenant_id), "Proof tenant dead letters present")
        after_dead, after_active = metrics()
        require(after_dead == before_dead, "System-wide dead-letter count changed")
        print(f"PASS: {count} exact outputs, distinct released leases, durable dispatch and drained queue; active_leases={after_active}", flush=True)
    finally:
        runtime.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--worker-identity")
    parser.add_argument("--count", type=int, default=25)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--poll", type=int, default=2)
    args = parser.parse_args(argv)
    if args.worker:
        print(json.dumps(worker_identity()))
    else:
        require(bool(args.worker_identity), "Worker identity observation is required")
        prove(json.loads(args.worker_identity), args.count, args.timeout, args.poll)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
