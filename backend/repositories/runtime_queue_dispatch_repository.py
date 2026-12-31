from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import and_, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.domain.runtime_queue_dispatch import RuntimeQueueDispatch

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class QueuePublicationObservation:
    """Safe fields from the latest durable dispatch row, not current Redis state."""

    id: uuid.UUID
    tenant_id: str
    mission_id: uuid.UUID
    task_id: uuid.UUID
    status: str
    attempt_count: int
    published_at: datetime | None
    cancelled_at: datetime | None
    updated_at: datetime | None


class RuntimeQueueDispatchRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_for_task(self, *, tenant_id: str, task_id: uuid.UUID) -> RuntimeQueueDispatch | None:
        stmt = select(RuntimeQueueDispatch).where(
            RuntimeQueueDispatch.tenant_id == tenant_id,
            RuntimeQueueDispatch.task_id == task_id,
        )
        return self._session.scalar(stmt)

    def stage_cancellation(self, *, tenant_id: str, task_id: uuid.UUID) -> RuntimeQueueDispatch | None:
        """Persist cancellation; published deliveries are cleaned by the existing dispatcher."""
        dispatch = self.get_for_task(tenant_id=tenant_id, task_id=task_id)
        if dispatch is None or dispatch.status == "cancelled":
            return dispatch
        now = datetime.now(UTC)
        dispatch.status = "cancelled"
        dispatch.last_error = None
        dispatch.next_attempt_at = now
        if dispatch.published_at is None:
            dispatch.cancelled_at = now
        self._session.flush()
        return dispatch

    def observe_mission_publication(
        self, *, tenant_id: str, mission_id: uuid.UUID
    ) -> list[QueuePublicationObservation] | None:
        """Read committed dispatch facts if the existing role may see every safe field.

        None means observation unavailable, not absence of queue publication.
        Do not select payload_json or last_error, acquire locks, or expand ACLs.
        """
        columns = (
            RuntimeQueueDispatch.id,
            RuntimeQueueDispatch.tenant_id,
            RuntimeQueueDispatch.mission_id,
            RuntimeQueueDispatch.task_id,
            RuntimeQueueDispatch.status,
            RuntimeQueueDispatch.attempt_count,
            RuntimeQueueDispatch.published_at,
            RuntimeQueueDispatch.cancelled_at,
            RuntimeQueueDispatch.updated_at,
        )
        # These consumers use PostgreSQL with a tenant-bound session. Optional
        # observer reads must not poison their enclosing read/assurance transaction.
        try:
            connection = self._session.connection()
            # A connection savepoint avoids Session.begin_nested()'s unconditional ORM flush.
            with connection.begin_nested():
                allowed = connection.scalar(
                    select(
                        and_(
                            *(
                                func.has_column_privilege("public.runtime_queue_dispatches", column.key, "SELECT")
                                for column in columns
                            )
                        )
                    )
                )
                if allowed is not True:
                    return None
                statement = select(*columns).where(
                    RuntimeQueueDispatch.tenant_id == tenant_id,
                    RuntimeQueueDispatch.mission_id == mission_id,
                )
                return [QueuePublicationObservation(*row) for row in connection.execute(statement).tuples()]
        except SQLAlchemyError as exc:
            logger.warning("queue_publication_observation_unavailable", extra={"error_type": type(exc).__name__})
            return None

    def add(self, dispatch: RuntimeQueueDispatch) -> RuntimeQueueDispatch:
        self._session.add(dispatch)
        self._session.flush()
        return dispatch

    def list_due_pending(
        self, *, now: datetime, limit: int = 25, tenant_id: str | None = None
    ) -> list[RuntimeQueueDispatch]:
        stmt = (
            select(RuntimeQueueDispatch)
            .where(
                RuntimeQueueDispatch.status == "pending",
                RuntimeQueueDispatch.next_attempt_at <= now,
            )
            .order_by(RuntimeQueueDispatch.next_attempt_at.asc(), RuntimeQueueDispatch.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        if tenant_id is not None:
            stmt = stmt.where(RuntimeQueueDispatch.tenant_id == tenant_id)
        return list(self._session.scalars(stmt))

    def list_cancelled_for_cleanup(
        self, *, now: datetime, limit: int = 25, tenant_id: str | None = None
    ) -> list[RuntimeQueueDispatch]:
        stmt = (
            select(RuntimeQueueDispatch)
            .where(
                RuntimeQueueDispatch.status == "cancelled",
                RuntimeQueueDispatch.published_at.is_not(None),
                RuntimeQueueDispatch.cancelled_at.is_(None),
                RuntimeQueueDispatch.next_attempt_at <= now,
            )
            .order_by(RuntimeQueueDispatch.updated_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        if tenant_id is not None:
            stmt = stmt.where(RuntimeQueueDispatch.tenant_id == tenant_id)
        return list(self._session.scalars(stmt))
