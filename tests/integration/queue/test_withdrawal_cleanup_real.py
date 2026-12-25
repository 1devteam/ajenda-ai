"""Redis safety checks for withdrawn processing payload cleanup."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from backend.queue.base import QueueAdapter, QueueMessage

pytestmark = pytest.mark.integration


def test_discard_requires_missing_owner_and_exact_payload(queue_adapter: QueueAdapter, redis_client) -> None:
    """Even a maintainer must never steal an active claim or touch another delivery."""
    tenant = f"withdraw-{uuid4()}"
    task_id = uuid4()
    msg = QueueMessage(tenant, task_id, uuid4(), None, None, {}, datetime.now(UTC))
    assert queue_adapter.enqueue_task(msg).ok
    assert queue_adapter.claim_task(tenant_id=tenant, worker_id="w") is not None
    args = {"tenant_id": tenant, "task_id": task_id}
    assert not queue_adapter.discard_unowned_processing(**args).ok
    assert queue_adapter.heartbeat(**args, worker_id="w").ok
    assert len(queue_adapter.list_processing(tenant_id=tenant)) == 1
    assert redis_client.delete(f"ajenda:queue:{tenant}:lease:{task_id}") == 1
    assert queue_adapter.discard_unowned_processing(tenant_id="other", task_id=task_id).ok
    assert queue_adapter.discard_unowned_processing(tenant_id=tenant, task_id=uuid4()).ok
    assert len(queue_adapter.list_processing(tenant_id=tenant)) == 1
    assert queue_adapter.discard_unowned_processing(**args).ok
    assert queue_adapter.discard_unowned_processing(**args).ok
    assert not queue_adapter.list_processing(tenant_id=tenant)
    assert queue_adapter.pending_depth(tenant_id=tenant) == 0
    assert not queue_adapter.list_dead_letter(tenant_id=tenant)
