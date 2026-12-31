from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.domain.enums import ExecutionTaskState
from backend.domain.mission import (
    MISSION_RUNTIME_QUEUE_ADMISSION_METADATA_KEY,
    MISSION_RUNTIME_TASK_MATERIALIZATION_METADATA_KEY,
)
from backend.queue.base import QueueOperationResult
from backend.services.abilities.catalog import ABILITY_MANIFESTS_BY_ACTION
from backend.services.abilities.runtime_governance import ability_authorized
from backend.services.execution_coordinator import ExecutionCoordinator
from backend.services.tools.schemas import side_effect_authorized, tool_invocation_sha256


def _allowed_decision() -> SimpleNamespace:
    return SimpleNamespace(execution_allowed=True, mode="NORMAL", reason=None)


def _policy_allowed() -> SimpleNamespace:
    return SimpleNamespace(allowed=True, reason=None)


def _task(*, tenant_id: str, status: str = ExecutionTaskState.PLANNED.value) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        mission_id=uuid.uuid4(),
        fleet_id=None,
        branch_id=None,
        status=status,
        metadata_json={"task_type": "echo"},
        compliance_category="operational",
        jurisdiction="US-ALL",
        requires_human_review=False,
    )


def _coordinator_with_task(*, task: SimpleNamespace, queue: MagicMock | None = None) -> ExecutionCoordinator:
    session = MagicMock()
    session.scalar.return_value = SimpleNamespace(
        id=task.mission_id,
        tenant_id=task.tenant_id,
        status="running",
        metadata_json={
            MISSION_RUNTIME_QUEUE_ADMISSION_METADATA_KEY: {
                "queued_execution_task_ids": [],
                "admitted_execution_task_ids": [],
                "pending_review_execution_task_ids": [str(task.id)],
                "blocked_execution_task_ids": [str(task.id)],
                "blockers": [{"task_id": str(task.id), "code": "pending_review"}],
            }
        },
    )
    queue = queue or MagicMock()
    coordinator = ExecutionCoordinator(session, queue)
    coordinator._tasks = MagicMock()
    coordinator._tasks.get.return_value = task
    coordinator._tasks.get_for_update.return_value = task
    coordinator._governor = MagicMock()
    coordinator._governor.evaluate.return_value = _allowed_decision()
    coordinator._policy = MagicMock()
    coordinator._policy.evaluate_task.return_value = _policy_allowed()
    coordinator._governance = MagicMock()
    coordinator._audit = MagicMock()
    # Actual outbox behavior is exercised in real PostgreSQL integration tests.
    coordinator._dispatches = MagicMock()
    return coordinator


def test_require_task_raises_when_task_missing() -> None:
    session = MagicMock()
    queue = MagicMock()
    coordinator = ExecutionCoordinator(session, queue)
    coordinator._tasks = MagicMock()
    coordinator._tasks.get.return_value = None

    with pytest.raises(ValueError, match="task not found for tenant"):
        coordinator._require_task(task_id=uuid.uuid4(), tenant_id=str(uuid.uuid4()))


def test_require_task_raises_when_task_belongs_to_other_tenant() -> None:
    session = MagicMock()
    queue = MagicMock()
    coordinator = ExecutionCoordinator(session, queue)
    coordinator._tasks = MagicMock()

    task = MagicMock()
    task.tenant_id = str(uuid.uuid4())
    coordinator._tasks.get.return_value = task

    with pytest.raises(ValueError, match="task not found for tenant"):
        coordinator._require_task(task_id=uuid.uuid4(), tenant_id=str(uuid.uuid4()))


def test_require_task_returns_task_for_matching_tenant() -> None:
    session = MagicMock()
    queue = MagicMock()
    coordinator = ExecutionCoordinator(session, queue)
    coordinator._tasks = MagicMock()

    tenant_id = str(uuid.uuid4())
    task = MagicMock()
    task.tenant_id = tenant_id
    coordinator._tasks.get.return_value = task

    result = coordinator._require_task(task_id=uuid.uuid4(), tenant_id=tenant_id)

    assert result is task


def test_queue_task_fails_closed_before_audit_when_outbox_write_fails() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.PLANNED.value)
    queue = MagicMock()

    coordinator = _coordinator_with_task(task=task, queue=queue)

    coordinator._dispatches.admit.side_effect = ValueError("outbox unavailable")
    with pytest.raises(ValueError, match="outbox unavailable"):
        coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)

    # The caller's SQL rollback, not a second app-level mutation, reverts it.
    assert task.status == ExecutionTaskState.QUEUED.value
    queue.enqueue_task.assert_not_called()
    coordinator._audit.append.assert_not_called()


def test_queue_task_records_outbox_before_commit_without_publishing() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.PLANNED.value)
    queue = MagicMock()
    queue.enqueue_task.return_value = QueueOperationResult(ok=True)
    coordinator = _coordinator_with_task(task=task, queue=queue)

    result = coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)

    assert result.ok is True
    assert result.state == ExecutionTaskState.QUEUED.value
    assert task.status == ExecutionTaskState.QUEUED.value
    coordinator._dispatches.admit.assert_called_once_with(task=task, held_for_review=False)
    queue.enqueue_task.assert_not_called()
    coordinator._audit.append.assert_called_once()


def test_queue_task_does_not_publish_on_outbox_write_failure() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.FAILED.value)
    queue = MagicMock()
    coordinator = _coordinator_with_task(task=task, queue=queue)

    coordinator._dispatches.admit.side_effect = ValueError("dispatch unavailable")
    with pytest.raises(ValueError, match="dispatch unavailable"):
        coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)

    queue.enqueue_task.assert_not_called()
    coordinator._audit.append.assert_not_called()


def test_approve_review_queues_pending_review_task() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.PENDING_REVIEW.value)
    queue = MagicMock()
    queue.enqueue_task.return_value = QueueOperationResult(ok=True)
    coordinator = _coordinator_with_task(task=task, queue=queue)

    result = coordinator.approve_review_and_queue(tenant_id=tenant_id, task_id=task.id, actor="admin-test")

    assert result.ok is True
    assert result.state == ExecutionTaskState.QUEUED.value
    assert coordinator._tasks.get_for_update.call_count == 2
    assert all(call.args == (task.id,) for call in coordinator._tasks.get_for_update.call_args_list)
    coordinator._dispatches.admit.assert_called_once_with(task=task, held_for_review=False)
    queue.enqueue_task.assert_not_called()
    assert coordinator._governance.append.call_args.args[0].event_type == "human_review_approved"
    assert coordinator._audit.append.call_count == 2
    receipt = coordinator._session.scalar.return_value.metadata_json[MISSION_RUNTIME_QUEUE_ADMISSION_METADATA_KEY]
    assert receipt["admitted_execution_task_ids"] == [str(task.id)]
    assert receipt["pending_review_execution_task_ids"] == []


def test_reviewed_queue_admission_receipt_is_not_updated_when_outbox_fails() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.PENDING_REVIEW.value)
    queue = MagicMock()
    coordinator = _coordinator_with_task(task=task, queue=queue)

    before = copy.deepcopy(coordinator._session.scalar.return_value.metadata_json)
    coordinator._dispatches.admit.side_effect = ValueError("outbox unavailable")
    with pytest.raises(ValueError, match="outbox unavailable"):
        coordinator.approve_review_and_queue(tenant_id=tenant_id, task_id=task.id, actor="admin-test")

    # The approval and admission each recheck canonical current task identity.
    # No receipt lookup or mutation may occur after the outbox fails.
    assert coordinator._session.scalar.call_count == 2
    for call in coordinator._session.scalar.call_args_list:
        assert set(call.args[0].compile().params.values()) == {task.mission_id, tenant_id}
    assert coordinator._session.scalar.return_value.metadata_json == before
    coordinator._session.add.assert_not_called()
    queue.enqueue_task.assert_not_called()


def test_reviewed_queue_admission_fails_closed_when_receipt_is_missing() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.PENDING_REVIEW.value)
    queue = MagicMock()
    queue.enqueue_task.return_value = QueueOperationResult(ok=True)
    coordinator = _coordinator_with_task(task=task, queue=queue)
    coordinator._session.scalar.return_value.metadata_json = {
        MISSION_RUNTIME_TASK_MATERIALIZATION_METADATA_KEY: {
            "materialization_status": "materialized",
            "created_execution_task_ids": [str(task.id)],
        }
    }

    with pytest.raises(ValueError, match="runtime queue admission receipt is missing"):
        coordinator.approve_review_and_queue(tenant_id=tenant_id, task_id=task.id, actor="admin-test")

    coordinator._dispatches.admit.assert_called_once_with(task=task, held_for_review=False)
    queue.enqueue_task.assert_not_called()
    assert coordinator._governance.append.call_count == 0


def test_direct_tenant_task_review_does_not_require_mission_graph_receipt() -> None:
    """Standalone task review retains authorization without forged graph lineage."""

    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.PENDING_REVIEW.value)
    coordinator = _coordinator_with_task(task=task)
    mission = coordinator._session.scalar.return_value
    mission.metadata_json = {"unrelated_metadata": "untouched"}

    approved = coordinator.approve_review_and_queue(
        tenant_id=tenant_id, task_id=task.id, actor="authenticated-reviewer"
    )

    assert approved.ok is True
    assert task.status == ExecutionTaskState.QUEUED.value
    assert mission.metadata_json == {"unrelated_metadata": "untouched"}
    coordinator._dispatches.admit.assert_called_once_with(task=task, held_for_review=False)
    assert coordinator._governance.append.call_args.args[0].event_type == "human_review_approved"


def test_side_effect_task_requires_review_then_approval_issues_exact_action_grant() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.PLANNED.value)
    task.metadata_json = {
        "task_type": "tool.invoke",
        "tool_invocation": {
            "schema_version": 1,
            "action": "gtm.email_send",
            "input": {"to": "lead@example.com", "subject": "Hello", "body": "Draft"},
        },
    }
    queue = MagicMock()
    queue.enqueue_task.return_value = QueueOperationResult(ok=True)
    coordinator = _coordinator_with_task(task=task, queue=queue)

    review = coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)

    assert review.ok is False
    assert task.status == ExecutionTaskState.PENDING_REVIEW.value
    queue.enqueue_task.assert_not_called()
    coordinator._tasks.get_for_update.return_value = task

    approved = coordinator.approve_review_and_queue(
        tenant_id=tenant_id,
        task_id=task.id,
        actor="admin:user-123",
        approval_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )

    assert approved.ok is True
    grant = task.metadata_json["execution_constraints"]["side_effect_authorization"]
    assert grant["schema_version"] == 2
    assert grant["tenant_id"] == tenant_id
    assert grant["task_id"] == str(task.id)
    assert grant["allowed_action"] == "gtm.email_send"
    assert grant["invocation_sha256"].startswith("sha256:")
    assert grant["reason"] == "human_review_approved"
    assert grant["approved_by"] == "admin:user-123"
    assert grant["revoked_at"] is None
    coordinator._dispatches.admit.assert_any_call(task=task, held_for_review=False)
    queue.enqueue_task.assert_not_called()
    assert side_effect_authorized(
        task.metadata_json,
        "gtm.email_send",
        tenant_id=tenant_id,
        task_id=task.id,
    )

    revoked = coordinator.revoke_side_effect_approval(
        tenant_id=tenant_id,
        task_id=task.id,
        actor="admin:user-123",
        reason="recipient requested cancellation",
    )

    assert revoked.reason == "approval_revoked"
    revoked_grant = task.metadata_json["execution_constraints"]["side_effect_authorization"]
    assert revoked_grant["revoked_by"] == "admin:user-123"
    assert revoked_grant["revocation_reason"] == "recipient requested cancellation"
    assert not side_effect_authorized(
        task.metadata_json,
        "gtm.email_send",
        tenant_id=tenant_id,
        task_id=task.id,
    )


def test_side_effect_approval_binds_dependency_outputs_before_hashing_and_queueing() -> None:
    tenant_id = str(uuid.uuid4())
    mission_id = uuid.uuid4()
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.PENDING_REVIEW.value)
    task.mission_id = mission_id
    task.metadata_json = {
        "task_type": "tool.invoke",
        "graph_node_key": "ability-record-write",
        "dependency_keys": ["ability-web-research", "ability-research-observe_contacts"],
        "input_bindings": [
            {
                "from_step": "ability-web-research",
                "output_path": "$.prospect_candidates",
                "input_path": "$.input.context.prospect_candidates",
            },
            {
                "from_step": "ability-research-observe_contacts",
                "output_path": "$.observed_contacts",
                "input_path": "$.input.context.observed_contacts",
            },
        ],
        "tool_invocation": {
            "schema_version": 1,
            "action": "record.write",
            "input": {
                "record_type": "contact",
                "data": {},
                "context": {
                    "binding_required": True,
                    "prospect_candidates": [],
                    "observed_contacts": [],
                },
            },
        },
    }
    prospect = {"prospect_id": "prospect-1", "company": "Acme Roofing", "domain": "acme.test"}
    contact = {"prospect_id": "prospect-1", "email": "owner@acme.test"}
    upstream_research = _task(tenant_id=tenant_id, status=ExecutionTaskState.COMPLETED.value)
    upstream_research.mission_id = mission_id
    upstream_research.metadata_json = {
        "graph_node_key": "ability-web-research",
        "handler_result": {"output": {"prospect_candidates": [prospect]}},
    }
    upstream_contacts = _task(tenant_id=tenant_id, status=ExecutionTaskState.COMPLETED.value)
    upstream_contacts.mission_id = mission_id
    upstream_contacts.metadata_json = {
        "graph_node_key": "ability-research-observe_contacts",
        "handler_result": {"output": {"observed_contacts": [contact]}},
    }
    queue = MagicMock()
    queue.enqueue_task.return_value = QueueOperationResult(ok=True)
    coordinator = _coordinator_with_task(task=task, queue=queue)
    coordinator._tasks.list_for_mission_for_tenant.return_value = [
        upstream_research,
        upstream_contacts,
        task,
    ]

    result = coordinator.approve_review_and_queue(
        tenant_id=tenant_id,
        task_id=task.id,
        actor="admin:user-123",
        approval_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )

    assert result.ok is True
    invocation = task.metadata_json["tool_invocation"]
    assert invocation["input"]["context"]["prospect_candidates"] == [prospect]
    assert invocation["input"]["context"]["observed_contacts"] == [contact]
    grant = task.metadata_json["execution_constraints"]["side_effect_authorization"]
    assert grant["invocation_sha256"] == tool_invocation_sha256(invocation)
    assert side_effect_authorized(
        task.metadata_json,
        "record.write",
        tenant_id=tenant_id,
        task_id=task.id,
    )
    coordinator._dispatches.admit.assert_called_once_with(task=task, held_for_review=False)
    assert task.metadata_json["tool_invocation"] == invocation
    queue.enqueue_task.assert_not_called()


def test_side_effect_approval_fails_closed_before_dependencies_complete() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.PENDING_REVIEW.value)
    task.metadata_json = {
        "task_type": "tool.invoke",
        "dependency_keys": ["ability-web-research"],
        "input_bindings": [
            {
                "from_step": "ability-web-research",
                "output_path": "$.prospect_candidates",
                "input_path": "$.input.context.prospect_candidates",
            }
        ],
        "tool_invocation": {
            "schema_version": 1,
            "action": "record.write",
            "input": {"record_type": "contact", "data": {}, "context": {"prospect_candidates": []}},
        },
    }
    coordinator = _coordinator_with_task(task=task)
    coordinator._tasks.list_for_mission_for_tenant.return_value = [task]

    with pytest.raises(
        ValueError,
        match="side-effect approval input binding failed: ability dependencies not complete",
    ):
        coordinator.approve_review_and_queue(
            tenant_id=tenant_id,
            task_id=task.id,
            actor="admin:user-123",
            approval_expires_at=datetime.now(UTC) + timedelta(hours=1),
        )

    assert task.status == ExecutionTaskState.PENDING_REVIEW.value
    assert "execution_constraints" not in task.metadata_json
    coordinator._queue.enqueue_task.assert_not_called()


def test_composition_issued_grant_does_not_bypass_side_effect_review() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id)
    task.metadata_json = {
        "task_type": "tool.invoke",
        "tool_invocation": {
            "schema_version": 1,
            "action": "gtm.email_send",
            "input": {"to": "lead@example.com"},
        },
        "execution_constraints": {
            "side_effect_authorization": {
                "schema_version": 1,
                "allowed_actions": ["gtm.email_send"],
                "reason": "compiled",
                "approved_by": "mission_composition_engine",
            }
        },
    }
    queue = MagicMock()
    coordinator = _coordinator_with_task(task=task, queue=queue)

    result = coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)

    assert result.state == ExecutionTaskState.PENDING_REVIEW.value
    queue.enqueue_task.assert_not_called()


def test_approve_review_rejects_already_queued_task_without_enqueueing() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.QUEUED.value)
    queue = MagicMock()
    coordinator = _coordinator_with_task(task=task, queue=queue)

    with pytest.raises(ValueError, match="expected status 'pending_review', got 'queued'"):
        coordinator.approve_review_and_queue(tenant_id=tenant_id, task_id=task.id, actor="admin-test")

    coordinator._tasks.get_for_update.assert_called_once_with(task.id)
    queue.enqueue_task.assert_not_called()
    coordinator._governance.append.assert_not_called()
    coordinator._audit.append.assert_not_called()


def test_mark_dead_letter_restores_previous_state_when_queue_move_fails() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.FAILED.value)
    queue = MagicMock()
    queue.move_to_dead_letter.return_value = QueueOperationResult(ok=False, reason="redis dead-letter unavailable")
    coordinator = _coordinator_with_task(task=task, queue=queue)

    with pytest.raises(ValueError, match="redis dead-letter unavailable"):
        coordinator.mark_dead_letter(
            tenant_id=tenant_id,
            task_id=task.id,
            reason="retry budget exhausted",
        )

    assert task.status == ExecutionTaskState.FAILED.value
    coordinator._governance.append.assert_not_called()


def test_mark_dead_letter_moves_task_to_dead_letter_and_emits_governance_evidence() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.FAILED.value)
    queue = MagicMock()
    queue.move_to_dead_letter.return_value = QueueOperationResult(ok=True)
    coordinator = _coordinator_with_task(task=task, queue=queue)

    result = coordinator.mark_dead_letter(
        tenant_id=tenant_id,
        task_id=task.id,
        reason="retry budget exhausted",
    )

    assert result.ok is True
    assert result.task_id == task.id
    assert result.state == ExecutionTaskState.DEAD_LETTERED.value
    assert task.status == ExecutionTaskState.DEAD_LETTERED.value
    queue.move_to_dead_letter.assert_called_once_with(
        tenant_id=tenant_id,
        task_id=task.id,
        reason="retry budget exhausted",
    )

    coordinator._governance.append.assert_called_once()
    governance_event = coordinator._governance.append.call_args.args[0]
    assert governance_event.tenant_id == tenant_id
    assert governance_event.mission_id == task.mission_id
    assert governance_event.event_type == "dead_letter"
    assert governance_event.actor == "execution_coordinator"
    assert governance_event.decision == "retry budget exhausted"
    assert governance_event.payload_json == {"task_id": str(task.id)}
    assert coordinator._session.flush.call_count == 2


def test_retry_task_reenters_admission_and_canonical_queue_boundary() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.FAILED.value)
    queue = MagicMock()
    queue.list_dead_letter.return_value = []
    queue.recover_task_for_retry.return_value = QueueOperationResult(
        ok=False,
        reason="task not found in processing or pending queue",
    )
    queue.enqueue_task.return_value = QueueOperationResult(ok=True)
    coordinator = _coordinator_with_task(task=task, queue=queue)

    result = coordinator.retry_task(tenant_id=tenant_id, task_id=task.id)

    assert result.ok is True
    assert task.status == ExecutionTaskState.QUEUED.value
    coordinator._governor.evaluate.assert_called_once()
    coordinator._policy.evaluate_task.assert_called_once_with(task)
    coordinator._dispatches.retry.assert_called_once_with(task=task)
    queue.enqueue_task.assert_not_called()


def test_retry_side_effect_without_current_grant_returns_to_review() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.DEAD_LETTERED.value)
    task.metadata_json = {
        "task_type": "tool.invoke",
        "tool_invocation": {
            "schema_version": 1,
            "action": "gtm.email_send",
            "input": {"to": "lead@example.com"},
        },
    }
    queue = MagicMock()
    coordinator = _coordinator_with_task(task=task, queue=queue)

    result = coordinator.retry_task(tenant_id=tenant_id, task_id=task.id)

    assert result.ok is False
    assert result.state == ExecutionTaskState.PENDING_REVIEW.value
    assert "current independent human approval" in str(result.reason)
    queue.enqueue_task.assert_not_called()
    queue.retry_dead_letter.assert_not_called()


def test_queue_task_rejects_duplicate_already_queued_task_without_enqueuing() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.QUEUED.value)
    queue = MagicMock()
    coordinator = _coordinator_with_task(task=task, queue=queue)

    with pytest.raises(ValueError, match="Invalid task transition"):
        coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)

    queue.enqueue_task.assert_not_called()
    coordinator._audit.append.assert_not_called()


def test_queue_task_rejects_terminal_completed_task() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.COMPLETED.value)
    queue = MagicMock()
    coordinator = _coordinator_with_task(task=task, queue=queue)

    with pytest.raises(ValueError, match="Invalid task transition"):
        coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)

    queue.enqueue_task.assert_not_called()


def test_social_publication_moves_from_draft_to_reviewed_to_authorized() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status=ExecutionTaskState.PLANNED.value)
    task.metadata_json = {
        "task_type": "tool.invoke",
        "social_publication_state": "draft",
        "tool_invocation": {
            "schema_version": 1,
            "action": "gtm.social_publish",
            "input": {"platform": "x", "content": "Draft"},
        },
    }
    queue = MagicMock()
    queue.enqueue_task.return_value = QueueOperationResult(ok=True)
    coordinator = _coordinator_with_task(task=task, queue=queue)

    review = coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)
    assert review.ok is False
    assert task.metadata_json["social_publication_state"] == "reviewed"

    coordinator._tasks.get_for_update.return_value = task
    approved = coordinator.approve_review_and_queue(
        tenant_id=tenant_id,
        task_id=task.id,
        actor="admin:user-123",
        approval_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    assert approved.ok is True
    assert task.metadata_json["social_publication_state"] == "authorized"


def test_read_only_manifest_approval_is_distinct_from_side_effect_grant() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id)
    task.metadata_json = {
        "task_type": "tool.invoke",
        "tool_invocation": {
            "action": "research.verify_public_candidates",
            "input": {"prospects": [], "collect_contacts": False},
        },
    }
    queue = MagicMock()
    coordinator = _coordinator_with_task(task=task, queue=queue)
    reviewed = coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)
    assert not reviewed.ok
    assert task.status == ExecutionTaskState.PENDING_REVIEW.value
    assert "ability manifest" in (reviewed.reason or "")
    coordinator._dispatches.admit.assert_called_once_with(task=task, held_for_review=True)
    queue.enqueue_task.assert_not_called()

    approved = coordinator.approve_review_and_queue(
        tenant_id=tenant_id,
        task_id=task.id,
        actor="operator-reviewer",
        approval_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    assert approved.ok
    assert task.status == ExecutionTaskState.QUEUED.value
    constraints = task.metadata_json["execution_constraints"]
    assert "side_effect_authorization" not in constraints
    assert constraints["ability_authorization"]["approved_by"] == "operator-reviewer"
    manifest = ABILITY_MANIFESTS_BY_ACTION["research.verify_public_candidates"]
    assert ability_authorized(task.metadata_json, manifest=manifest, tenant_id=tenant_id, task_id=task.id)
    coordinator._dispatches.admit.assert_called_with(task=task, held_for_review=False)
    queue.enqueue_task.assert_not_called()

    revoked = coordinator.revoke_side_effect_approval(
        tenant_id=tenant_id,
        task_id=task.id,
        actor="operator-reviewer",
        reason="review withdrawn",
    )
    assert revoked.reason == "approval_revoked"
    assert not ability_authorized(task.metadata_json, manifest=manifest, tenant_id=tenant_id, task_id=task.id)


def test_local_fixture_read_still_requires_manifest_approval() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id)
    task.metadata_json = {
        "task_type": "tool.invoke",
        "tool_invocation": {
            "action": "research.verify_public_candidates",
            "input": {
                "prospects": [],
                "collect_contacts": False,
                "local_fixture_only": True,
            },
        },
    }
    coordinator = _coordinator_with_task(task=task)

    result = coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)

    assert not result.ok
    assert result.state == ExecutionTaskState.PENDING_REVIEW.value
    assert result.reason == "ability manifest requires independent human approval"
    coordinator._dispatches.admit.assert_called_once_with(task=task, held_for_review=True)


def test_public_library_composition_reaches_policy_without_manifest_hold() -> None:
    """Use actual compiler inputs, without a manual grant or live queue."""
    from backend.services.mission_composition.service import MissionCompositionService

    tenant_id = str(uuid.uuid4())
    proposal = MissionCompositionService(db=None).compose(
        tenant_id=tenant_id,
        instruction=(
            "Find one public library in Dallas, Texas. Verify its official website, street address, "
            "opening hours, and publicly listed services. Return a concise factual report with supporting source URLs."
        ),
    )
    assert proposal.ready_to_start
    assert set(proposal.allowed_actions) == {
        "web.research",
        "research.verify_public_candidates",
        "research.synthesize_report",
    }
    for step in proposal.planned_steps:
        if step.action_name == "web.research":
            assert step.tool_input["query"] == "one public library in Dallas, Texas"
            assert step.tool_input["company"] is None
            assert step.tool_input["public_only"] is True
        task = _task(tenant_id=tenant_id)
        task.metadata_json = {
            "task_type": "tool.invoke",
            "tool_invocation": {"action": step.action_name, "input": step.tool_input},
        }
        coordinator = _coordinator_with_task(task=task)
        result = coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)
        assert result.ok, result.reason
        coordinator._policy.evaluate_task.assert_called_once_with(task)
        assert not task.requires_human_review


def test_public_search_does_not_exempt_mixed_or_credentialed_work() -> None:
    for payload, extra in [
        ({"include_public_search": True}, {}),
        ({"include_public_search": True, "public_only": True}, {"credential_reference": {"provider": "crm"}}),
        ({"include_public_search": True, "public_only": True, "local_fixture_only": True}, {}),
    ]:
        task = _task(tenant_id=str(uuid.uuid4()))
        task.metadata_json = {
            "task_type": "tool.invoke",
            "tool_invocation": {"action": "web.research", "input": {"query": "Dallas", **payload}},
            **extra,
        }
        assert ExecutionCoordinator._requires_unapproved_ability_review(task)


def test_internal_web_research_requires_manifest_review() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id)
    task.metadata_json = {
        "task_type": "tool.invoke",
        "tool_invocation": {
            "action": "web.research",
            "input": {"query": "Acme competitors", "include_public_search": False},
        },
    }
    coordinator = _coordinator_with_task(task=task)

    result = coordinator.queue_task(tenant_id=tenant_id, task_id=task.id)

    assert not result.ok
    assert result.state == ExecutionTaskState.PENDING_REVIEW.value
    assert result.reason == "ability manifest requires independent human approval"
    coordinator._dispatches.admit.assert_called_once_with(task=task, held_for_review=True)


def test_historical_approval_never_creates_new_grant_or_delivery() -> None:
    tenant_id = str(uuid.uuid4())
    task = _task(tenant_id=tenant_id, status="pending_review")
    coordinator = _coordinator_with_task(task=task)
    coordinator._session.scalar.return_value.metadata_json[MISSION_RUNTIME_TASK_MATERIALIZATION_METADATA_KEY] = {
        "materialization_status": "materialized",
        "created_execution_task_ids": [str(uuid.uuid4())],
    }
    with pytest.raises(ValueError, match="superseded materialization"):
        coordinator.approve_review_and_queue(tenant_id=tenant_id, task_id=task.id, actor="reviewer")
    coordinator._dispatches.admit.assert_not_called()
    assert task.status == "pending_review"
