from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import fields

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db.tenant_session import open_tenant_session
from backend.domain.audit_event import AuditEvent
from backend.domain.enums import ExecutionTaskState
from backend.domain.execution_task import ExecutionTask
from backend.queue.base import QueueAdapter
from backend.repositories.audit_event_repository import AuditEventRepository
from backend.repositories.tenant_repository import TenantRepository
from backend.services.execution_coordinator import ExecutionCoordinator
from backend.services.runtime_maintainer import RecoverySummary, RuntimeMaintainer


class OperationsService:
    def __init__(
        self, session: Session, queue: QueueAdapter, *, session_factory: Callable[[], Session] | None = None
    ) -> None:
        self._session = session
        self._queue = queue
        self._audit = AuditEventRepository(session)
        self._session_factory = session_factory

    def inspect_dead_letter(self, *, tenant_id: str) -> list[dict[str, str]]:
        stmt = select(ExecutionTask).where(
            ExecutionTask.tenant_id == tenant_id,
            ExecutionTask.status == ExecutionTaskState.DEAD_LETTERED.value,
        )
        rows: dict[str, dict[str, str]] = {}
        for task in self._session.scalars(stmt):
            rows[str(task.id)] = {
                "task_id": str(task.id),
                "mission_id": str(task.mission_id),
                "status": task.status,
            }

        for entry in self._queue.list_dead_letter(tenant_id=tenant_id):
            if entry.task_id is None:
                rows[f"corrupt:{len(rows)}"] = {
                    "task_id": "",
                    "mission_id": "",
                    "status": "corrupt_dead_letter",
                }
                continue
            queue_task = self._session.get(ExecutionTask, entry.task_id)
            if queue_task is None or queue_task.tenant_id != tenant_id:
                continue
            rows.setdefault(
                str(queue_task.id),
                {
                    "task_id": str(queue_task.id),
                    "mission_id": str(queue_task.mission_id),
                    "status": queue_task.status,
                },
            )
        return list(rows.values())

    def retry_dead_letter(self, *, tenant_id: str, task_id: uuid.UUID) -> dict[str, str]:
        task = self._session.get(ExecutionTask, task_id)
        if task is None or task.tenant_id != tenant_id:
            raise ValueError("task not found for tenant")
        if task.status not in {ExecutionTaskState.DEAD_LETTERED.value, ExecutionTaskState.FAILED.value}:
            raise ValueError("task is not dead-lettered or failed")

        result = ExecutionCoordinator(self._session, self._queue, audit_repository=self._audit).retry_task(
            tenant_id=tenant_id,
            task_id=task_id,
        )
        return {"task_id": str(task.id), "status": result.state}

    def _record_recovery_event(self, *, factory: Callable[[], Session], event: AuditEvent) -> None:
        """Persist operator attribution in the actor's own tenant scope."""
        with open_tenant_session(factory, event.tenant_id) as session:
            AuditEventRepository(session).append(event)
            session.commit()

    def trigger_recovery(self, *, actor: str, actor_tenant_id: str) -> RecoverySummary:
        """Run the existing maintainer once per registered tenant under platform authority.

        The route owns authorization. This service never widens database authority,
        and a failed tenant pass is not represented as a successful global recovery.
        """
        factory = self._session_factory
        if factory is None:
            raise RuntimeError("global recovery requires the existing database session factory")
        if not actor.strip() or not actor_tenant_id.strip():
            raise ValueError("global recovery requires a human actor and tenant")
        context = {"scope": "platform", "executor": "runtime_maintainer", "trigger_source": "manual_api"}

        def record(action: str, details: str, payload: dict[str, object]) -> None:
            self._record_recovery_event(
                factory=factory,
                event=AuditEvent(
                    tenant_id=actor_tenant_id,
                    mission_id=None,
                    category="runtime_recovery",
                    action=action,
                    actor=actor,
                    details=details,
                    payload_json={**context, **payload},
                ),
            )

        record("global_recovery_requested", "Platform operator requested global expired-lease recovery.", {})
        totals = {field.name: 0 for field in fields(RecoverySummary)}
        completed = 0
        try:
            with factory() as roster_session:
                tenant_ids = TenantRepository(roster_session).list_tenant_ids()
            for tenant_id in tenant_ids:
                with open_tenant_session(factory, tenant_id) as session:
                    summary = RuntimeMaintainer(session, self._queue, tenant_id=tenant_id).recover_expired_leases()
                    # The maintainer owns its internal commits; finalize any remaining work.
                    session.commit()
                for field in totals:
                    totals[field] += getattr(summary, field)
                completed += 1
        except Exception as exc:
            record(
                "global_recovery_failed",
                "Platform-triggered global recovery failed; completed tenant passes remain committed.",
                {"error_type": type(exc).__name__, "completed_tenant_count": completed, **totals},
            )
            raise
        record(
            "global_recovery_completed",
            "Platform-triggered global recovery completed.",
            {"completed_tenant_count": completed, **totals},
        )
        return RecoverySummary(**totals)
