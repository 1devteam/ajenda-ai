"""Owner-safe queue contract for the original Redis-list recovery architecture."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from backend.queue.base import QueueMessage
from backend.queue.local_adapter import LocalQueueAdapter


def _message(*, tenant_id: str, task_id: uuid.UUID) -> QueueMessage:
    return QueueMessage(
        tenant_id=tenant_id,
        task_id=task_id,
        mission_id=uuid.uuid4(),
        fleet_id=None,
        branch_id=None,
        payload={"task_type": "echo"},
        enqueued_at=datetime.now(UTC),
    )


def test_local_idempotent_publish_and_legacy_pending_adoption() -> None:
    queue = LocalQueueAdapter()
    tenant_id = str(uuid.uuid4())
    task_id = uuid.uuid4()
    message = _message(tenant_id=tenant_id, task_id=task_id)
    assert queue.enqueue_task_idempotent(message, idempotency_key="generation-zero").ok
    assert queue.enqueue_task_idempotent(message, idempotency_key="generation-zero").ok
    assert queue.enqueue_task_idempotent(message, idempotency_key="different-key").ok
    assert queue.pending_depth(tenant_id=tenant_id) == 1

    claimed = queue.claim_task(tenant_id=tenant_id, worker_id="owner")
    assert claimed is not None and claimed.task_id == task_id
    assert queue.enqueue_task_idempotent(message, idempotency_key="third-key").ok
    assert queue.pending_depth(tenant_id=tenant_id) == 0


def test_local_cancellation_cannot_override_claimed_owner_or_other_tenant() -> None:
    queue = LocalQueueAdapter()
    tenant_id = str(uuid.uuid4())
    other_tenant = str(uuid.uuid4())
    task_id = uuid.uuid4()
    message = _message(tenant_id=tenant_id, task_id=task_id)
    other_message = _message(tenant_id=other_tenant, task_id=task_id)
    assert queue.enqueue_task_idempotent(message, idempotency_key="key").ok
    assert queue.enqueue_task_idempotent(other_message, idempotency_key="key").ok
    assert queue.cancel_task(tenant_id=tenant_id, task_id=task_id).ok
    assert queue.pending_depth(tenant_id=tenant_id) == 0
    assert queue.pending_depth(tenant_id=other_tenant) == 1
    assert queue.claim_task(tenant_id=other_tenant, worker_id="owner") is not None
    denied = queue.cancel_task(tenant_id=other_tenant, task_id=task_id)
    assert not denied.ok and "owner" in (denied.reason or "")


def test_local_empty_idempotency_key_denied() -> None:
    queue = LocalQueueAdapter()
    result = queue.enqueue_task_idempotent(
        _message(tenant_id="tenant", task_id=uuid.uuid4()), idempotency_key=" "
    )
    assert result.ok is False
