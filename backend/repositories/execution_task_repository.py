from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.domain.enums import ExecutionTaskState
from backend.domain.execution_task import ExecutionTask
from backend.repositories.runtime_queue_dispatch_repository import RuntimeQueueDispatchRepository
from backend.runtime.transitions import transition_task


class MaterializationInFlightError(ValueError):
    """The current graph has claimed/running/recovering work; it must finish or stop first."""


class ExecutionTaskRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, task: ExecutionTask) -> ExecutionTask:
        self._session.add(task)
        self._session.flush()
        self._session.refresh(task)
        return task

    def get(self, task_id: uuid.UUID) -> ExecutionTask | None:
        return cast(ExecutionTask | None, self._session.get(ExecutionTask, task_id))

    def get_for_tenant(self, *, task_id: uuid.UUID, tenant_id: str) -> ExecutionTask | None:
        """Resolve a task without exposing the existence of another tenant's row."""

        stmt = select(ExecutionTask).where(
            ExecutionTask.id == task_id,
            ExecutionTask.tenant_id == tenant_id,
        )
        return self._session.scalar(stmt)

    def get_for_update(self, task_id: uuid.UUID) -> ExecutionTask | None:
        stmt = (
            select(ExecutionTask)
            .where(ExecutionTask.id == task_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        # Lightweight contract fakes may only implement ``Session.get``. The
        # production SQLAlchemy session always takes the locking scalar path;
        # this fallback keeps the repository boundary usable for those fakes
        # without weakening the real row-locking behavior.
        scalar = getattr(self._session, "scalar", None)
        if callable(scalar):
            return cast(ExecutionTask | None, scalar(stmt))
        return self._session.get(ExecutionTask, task_id)

    def list_for_mission(self, mission_id: uuid.UUID) -> list[ExecutionTask]:
        stmt = select(ExecutionTask).where(ExecutionTask.mission_id == mission_id)
        return list(self._session.scalars(stmt))

    def list_for_mission_for_tenant(
        self,
        *,
        mission_id: uuid.UUID,
        tenant_id: str,
    ) -> list[ExecutionTask]:
        """List mission tasks without relying on globally unique mission identity for tenancy."""

        stmt = (
            select(ExecutionTask)
            .where(
                ExecutionTask.mission_id == mission_id,
                ExecutionTask.tenant_id == tenant_id,
            )
            .order_by(ExecutionTask.created_at.asc(), ExecutionTask.id.asc())
        )
        return list(self._session.scalars(stmt))

    def list_pending_review_for_tenant(self, *, tenant_id: str, limit: int = 50) -> list[ExecutionTask]:
        stmt = (
            select(ExecutionTask)
            .where(
                ExecutionTask.tenant_id == tenant_id,
                ExecutionTask.status == ExecutionTaskState.PENDING_REVIEW.value,
                ExecutionTask.requires_human_review.is_(True),
            )
            .order_by(ExecutionTask.created_at.asc(), ExecutionTask.id.asc())
            .limit(limit)
        )
        return list(self._session.scalars(stmt))

    def cancel_superseded_by_ids_for_mission(
        self, *, tenant_id: str, mission_id: uuid.UUID, task_ids: list[uuid.UUID]
    ) -> list[ExecutionTask]:
        """Retire only unstarted tasks from the exact superseded materialization.

        Lock all referenced rows before inspecting their state. A claim may
        have won immediately before recompilation; never start a replacement
        generation while its predecessor can still produce side effects.
        """
        if not task_ids:
            return []
        stmt = (
            select(ExecutionTask)
            .where(
                ExecutionTask.id.in_(task_ids),
                ExecutionTask.tenant_id == tenant_id,
                ExecutionTask.mission_id == mission_id,
            )
            .order_by(ExecutionTask.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        owned = list(self._session.scalars(stmt))
        if any(task.status in {"claimed", "running", "recovering"} for task in owned):
            raise MaterializationInFlightError(
                "Current materialization still has executing work; wait or stop it before replacing."
            )
        retired = [task for task in owned if task.status in {"planned", "queued", "pending_review"}]
        dispatches = RuntimeQueueDispatchRepository(self._session)
        now = datetime.now(UTC).isoformat()
        for task in retired:
            previous = task.status
            transition_task(task, ExecutionTaskState.CANCELLED)
            task.metadata_json = {
                **(task.metadata_json or {}),
                "cancel_reason": "materialization_superseded",
                "superseded_previous_status": previous,
                "superseded_at": now,
            }
            dispatches.stage_cancellation(tenant_id=tenant_id, task_id=task.id)
            self._session.add(task)
        self._session.flush()
        for task in retired:
            self._session.refresh(task)
        return retired
