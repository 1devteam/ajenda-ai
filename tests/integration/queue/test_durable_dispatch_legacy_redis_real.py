"""Proof that durable dispatch uses original list-based, owner-safe Redis semantics."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from backend.queue.base import QueueMessage

pytestmark = pytest.mark.integration


def _message(tenant_id: str, task_id: uuid.UUID) -> QueueMessage:
    return QueueMessage(
        tenant_id=tenant_id,
        task_id=task_id,
        mission_id=uuid.uuid4(),
        fleet_id=None,
        branch_id=None,
        payload={"task_type": "echo"},
        enqueued_at=datetime.now(UTC),
    )


def test_atomic_legacy_list_publish_and_owner_safe_cancel(queue_adapter, redis_client) -> None:
    tenant = str(uuid.uuid4())
    task_id = uuid.uuid4()
    message = _message(tenant, task_id)

    assert queue_adapter.enqueue_task_idempotent(message, idempotency_key="dispatch-a").ok
    assert queue_adapter.enqueue_task_idempotent(message, idempotency_key="dispatch-a").ok
    assert queue_adapter.enqueue_task_idempotent(message, idempotency_key="dispatch-other").ok
    assert queue_adapter.pending_depth(tenant_id=tenant) == 1
    # Existing live list storage must be used; never rewrite into indexed hashes.
    assert redis_client.llen(f"ajenda:queue:{tenant}:pending") == 1

    another_tenant = str(uuid.uuid4())
    another = _message(another_tenant, task_id)
    assert queue_adapter.enqueue_task_idempotent(another, idempotency_key="dispatch-a").ok
    assert queue_adapter.pending_depth(tenant_id=another_tenant) == 1

    claimed = queue_adapter.claim_task(tenant_id=tenant, worker_id="claimant")
    assert claimed is not None and claimed.task_id == task_id
    denied = queue_adapter.cancel_task(tenant_id=tenant, task_id=task_id)
    assert denied.ok is False
    assert "owner" in (denied.reason or "")
    assert queue_adapter.pending_depth(tenant_id=tenant) == 0

    assert queue_adapter.cancel_task(tenant_id=another_tenant, task_id=task_id).ok
    assert queue_adapter.pending_depth(tenant_id=another_tenant) == 0
    assert queue_adapter.enqueue_task_idempotent(
        _message(another_tenant, uuid.uuid4()), idempotency_key=" "
    ).ok is False


def test_existing_legacy_payload_is_adopted_without_duplicate(queue_adapter, redis_client) -> None:
    tenant = str(uuid.uuid4())
    message = _message(tenant, uuid.uuid4())
    assert queue_adapter.enqueue_task(message).ok
    assert queue_adapter.enqueue_task_idempotent(message, idempotency_key="legacy-adoption").ok
    assert queue_adapter.pending_depth(tenant_id=tenant) == 1
    assert redis_client.llen(f"ajenda:queue:{tenant}:pending") == 1


def test_corrupt_list_prevents_unsafe_dedupe(queue_adapter, redis_client) -> None:
    tenant = str(uuid.uuid4())
    redis_client.rpush(f"ajenda:queue:{tenant}:pending", "{not-json")
    denied = queue_adapter.enqueue_task_idempotent(
        _message(tenant, uuid.uuid4()), idempotency_key="corrupt"
    )
    assert denied.ok is False
    assert "unreadable" in (denied.reason or "")
    assert queue_adapter.pending_depth(tenant_id=tenant) == 1
