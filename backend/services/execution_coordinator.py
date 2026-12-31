from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from backend.domain.audit_event import AuditEvent
from backend.domain.enums import ExecutionTaskState, MissionState
from backend.domain.execution_task import ExecutionTask
from backend.domain.governance_event import GovernanceEvent
from backend.domain.mission import (
    MISSION_RUNTIME_QUEUE_ADMISSION_METADATA_KEY,
    MISSION_RUNTIME_TASK_MATERIALIZATION_METADATA_KEY,
)
from backend.queue.base import QueueAdapter
from backend.repositories.audit_event_repository import AuditEventRepository
from backend.repositories.execution_task_repository import ExecutionTaskRepository
from backend.repositories.governance_event_repository import GovernanceEventRepository
from backend.repositories.mission_repository import MissionRepository
from backend.runtime.transitions import transition_mission, transition_task
from backend.services.abilities.catalog import ABILITY_MANIFESTS_BY_ACTION
from backend.services.abilities.runtime_governance import (
    AbilityAuthorizationV1,
    ability_authorized,
    manifest_fingerprint,
    manifest_requires_human_approval,
)
from backend.services.mission_bridge.queue_admission import record_reviewed_task_admission
from backend.services.operating_charter import OperatingCharterViolation, assert_task_mission_scope
from backend.services.policy_guardian import PolicyGuardian
from backend.services.runtime_governor import RuntimeGovernor
from backend.services.runtime_queue_dispatcher import RuntimeQueueDispatchService
from backend.services.tools.action_registry import get_default_action_registry
from backend.services.tools.mission_input_binding import (
    DependencyNotReadyError,
    InputBindingError,
    apply_input_bindings,
    pending_dependency_keys,
)
from backend.services.tools.schemas import ToolInvocation, side_effect_authorized, tool_invocation_sha256

logger = logging.getLogger("ajenda.execution_coordinator")


@dataclass(frozen=True, slots=True)
class CoordinationResult:
    ok: bool
    task_id: uuid.UUID
    state: str
    reason: str | None = None


class ExecutionCoordinator:
    def __init__(
        self,
        session: Session,
        queue: QueueAdapter,
        *,
        audit_repository: AuditEventRepository | None = None,
    ) -> None:
        self._session = session
        self._queue = queue
        self._tasks = ExecutionTaskRepository(session)
        self._audit = audit_repository or AuditEventRepository(session)
        self._governance = GovernanceEventRepository(session)
        self._governor = RuntimeGovernor(session)
        self._policy = PolicyGuardian(session)
        self._dispatches = RuntimeQueueDispatchService(session, queue)

    @staticmethod
    def delivery_blocker(session: Session, task: ExecutionTask) -> str | None:
        """Check outstanding constraints of an already admitted task without granting authority."""
        metadata = task.metadata_json
        keys = metadata.get("dependency_keys", []) if isinstance(metadata, dict) else None
        if not isinstance(keys, list) or any(not isinstance(key, str) or not key.strip() for key in keys):
            return "invalid dependency keys"
        if ExecutionCoordinator.approval_withdrawn(task):
            return "approval withdrawn"
        if not keys:
            return None
        siblings = ExecutionTaskRepository(session).list_for_mission_for_tenant(
            tenant_id=task.tenant_id, mission_id=task.mission_id
        )
        pending = pending_dependency_keys(task=task, mission_tasks=siblings)
        return f"waiting for {len(pending)} prerequisite(s)" if pending else None

    def queue_task(self, *, tenant_id: str, task_id: uuid.UUID) -> CoordinationResult:
        task = self._require_task_for_update(task_id=task_id, tenant_id=tenant_id)

        decision = self._governor.evaluate()
        logger.info(
            "governance_decision",
            extra={
                "task_id": str(task_id),
                "mode": decision.mode,
                "execution_allowed": decision.execution_allowed,
            },
        )

        if not decision.execution_allowed:
            self._emit_denial(task=task, tenant_id=tenant_id, reason=decision.reason)
            return CoordinationResult(
                ok=False,
                task_id=task.id,
                state=task.status,
                reason=decision.reason,
            )

        try:
            assert_task_mission_scope(session=self._session, task=task)
        except OperatingCharterViolation as exc:
            self._emit_denial(task=task, tenant_id=tenant_id, reason=exc.message)
            return CoordinationResult(False, task.id, task.status, exc.message)

        if self._requires_unapproved_side_effect_review(task):
            self._place_in_review(
                task=task,
                tenant_id=tenant_id,
                reason="side-effecting action requires independent human approval",
            )
            return CoordinationResult(
                ok=False,
                task_id=task.id,
                state=task.status,
                reason="side-effecting action requires independent human approval",
            )

        if self._requires_unapproved_ability_review(task):
            self._place_in_review(
                task=task,
                tenant_id=tenant_id,
                reason="ability manifest requires independent human approval",
            )
            return CoordinationResult(
                ok=False,
                task_id=task.id,
                state=task.status,
                reason="ability manifest requires independent human approval",
            )

        policy_decision = self._policy.evaluate_task(task)
        logger.info(
            "policy_decision",
            extra={
                "task_id": str(task_id),
                "allowed": policy_decision.allowed,
                "reason": policy_decision.reason,
            },
        )

        if not policy_decision.allowed:
            self._place_in_review(
                task=task, tenant_id=tenant_id, reason=policy_decision.reason, actor="policy_guardian"
            )
            return CoordinationResult(
                ok=False,
                task_id=task.id,
                state=task.status,
                reason=policy_decision.reason,
            )

        previous_state = task.status
        transition_task(task, ExecutionTaskState.QUEUED)
        self._session.flush()
        if previous_state == ExecutionTaskState.BLOCKED.value:
            # The coordinator re-authorized the recovered dependent. Re-publish
            # a new durable generation instead of resurrecting a stale queue
            # identity or bypassing policy from the worker rollup.
            self._dispatches.retry(task=task)
        else:
            self._dispatches.admit(task=task, held_for_review=False)

        self._audit.append(
            AuditEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                category="execution_task",
                action="queued",
                actor="execution_coordinator",
                details=f"Task {task.id} queued for execution.",
                payload_json={"task_id": str(task.id), "mode": decision.mode},
            )
        )
        self._session.flush()
        return CoordinationResult(ok=True, task_id=task.id, state=task.status)

    @staticmethod
    def _requires_unapproved_side_effect_review(task: ExecutionTask) -> bool:
        metadata = task.metadata_json or {}
        raw_invocation = metadata.get("tool_invocation")
        if not isinstance(raw_invocation, dict):
            return False
        try:
            invocation = ToolInvocation.model_validate(raw_invocation)
            action = get_default_action_registry().get(invocation.action)
        except (TypeError, ValueError):
            return False
        return action.side_effect_for(invocation).has_side_effect and not side_effect_authorized(
            metadata,
            action.name,
            tenant_id=task.tenant_id,
            task_id=task.id,
        )

    @staticmethod
    def _requires_unapproved_ability_review(task: ExecutionTask) -> bool:
        """Require a current grant when a manifest says human approval is mandatory."""
        metadata = task.metadata_json or {}
        invocation = metadata.get("tool_invocation")
        if not isinstance(invocation, dict):
            return False
        try:
            parsed_invocation = ToolInvocation.model_validate(invocation)
            action = get_default_action_registry().get(parsed_invocation.action)
        except (TypeError, ValueError):
            return False
        manifest = ABILITY_MANIFESTS_BY_ACTION.get(action.name)
        return bool(
            manifest is not None
            and manifest_requires_human_approval(
                manifest,
                invocation=parsed_invocation if metadata.get("credential_reference") is None else None,
                effective_side_effect_class=action.side_effect_for(parsed_invocation),
            )
            and not ability_authorized(metadata, manifest=manifest, tenant_id=task.tenant_id, task_id=task.id)
        )

    def _place_in_review(
        self, *, task: ExecutionTask, tenant_id: str, reason: str, actor: str = "execution_coordinator"
    ) -> None:
        transition_task(task, ExecutionTaskState.PENDING_REVIEW)
        task.requires_human_review = True
        metadata = dict(task.metadata_json or {})
        if metadata.get("social_publication_state") == "draft":
            metadata["social_publication_state"] = "reviewed"
            task.metadata_json = metadata
        self._session.flush()
        self._governance.append(
            GovernanceEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                event_type="compliance_review_required",
                actor=actor,
                decision=reason,
                payload_json={
                    "task_id": str(task.id),
                    "compliance_category": task.compliance_category,
                    "jurisdiction": task.jurisdiction,
                    "reason": reason,
                },
            )
        )
        self._audit.append(
            AuditEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                category="compliance",
                action="task_pending_review",
                actor=actor,
                details=f"Task {task.id} requires human review before execution. Reason: {reason}",
                payload_json={"task_id": str(task.id), "reason": reason},
            )
        )
        self._session.flush()
        self._dispatches.admit(task=task, held_for_review=True)

    def approve_review_and_queue(
        self,
        *,
        tenant_id: str,
        task_id: uuid.UUID,
        actor: str,
        approval_expires_at: datetime | None = None,
    ) -> CoordinationResult:
        """Approve a pending-review task and enqueue the runtime payload."""
        task = self._require_task_for_update(task_id=task_id, tenant_id=tenant_id)
        if task.status != ExecutionTaskState.PENDING_REVIEW.value:
            raise ValueError(f"expected status 'pending_review', got '{task.status}'")

        try:
            assert_task_mission_scope(session=self._session, task=task)
        except OperatingCharterViolation as exc:
            raise ValueError(exc.message) from exc

        was_withdrawn = self.approval_withdrawn(task)
        metadata = dict(task.metadata_json or {})
        invocation = metadata.get("tool_invocation")
        grant_payload: dict[str, object] | None = None
        ability_grant_payload: dict[str, object] | None = None
        if isinstance(invocation, dict):
            action_name = invocation.get("action")
            if not isinstance(action_name, str) or not action_name.strip():
                raise ValueError("pending-review tool task has no valid action to approve")
            try:
                parsed_invocation = ToolInvocation.model_validate(invocation)
                action = get_default_action_registry().get(parsed_invocation.action)
            except (TypeError, ValueError) as exc:
                raise ValueError("pending-review tool task has no valid action to approve") from exc
            constraints = dict(metadata.get("execution_constraints") or {})
            manifest = ABILITY_MANIFESTS_BY_ACTION.get(action.name)
            effective_side_effect_class = action.side_effect_for(parsed_invocation)
            approval_required = bool(
                manifest is not None
                and manifest_requires_human_approval(
                    manifest,
                    invocation=parsed_invocation if metadata.get("credential_reference") is None else None,
                    effective_side_effect_class=effective_side_effect_class,
                )
            )
            side_effecting = effective_side_effect_class.has_side_effect
            if side_effecting or approval_required:
                parsed_invocation, binding_audit = self._bind_side_effect_invocation_for_approval(
                    task=task,
                    metadata=metadata,
                    invocation=parsed_invocation,
                )
                metadata["tool_invocation"] = parsed_invocation.model_dump(mode="json")
                if binding_audit is not None:
                    metadata["input_binding_audit"] = binding_audit
                approved_at = datetime.now(UTC)
                if approval_expires_at is None or approval_expires_at.tzinfo is None:
                    raise ValueError("review approval requires a timezone-aware expiry")
                if approval_expires_at <= approved_at:
                    raise ValueError("review approval expiry must be in the future")
            if side_effecting:
                # The validated approval expiry is required for any side-effect grant.
                assert approval_expires_at is not None
                grant_payload = {
                    "schema_version": 2,
                    "grant_id": str(uuid.uuid4()),
                    "tenant_id": tenant_id,
                    "task_id": str(task.id),
                    "allowed_action": action.name,
                    "invocation_sha256": tool_invocation_sha256(parsed_invocation),
                    "reason": "human_review_approved",
                    "approved_by": actor,
                    "approved_at": approved_at.isoformat(),
                    "expires_at": approval_expires_at.isoformat(),
                    "revoked_at": None,
                }
                constraints["side_effect_authorization"] = grant_payload
            if approval_required:
                assert manifest is not None
                assert approval_expires_at is not None
                ability_grant_payload = AbilityAuthorizationV1(
                    grant_id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    task_id=task.id,
                    ability_id=manifest.ability_id,
                    manifest_fingerprint=manifest_fingerprint(manifest),
                    allowed_action=manifest.action_name,
                    invocation_sha256=tool_invocation_sha256(parsed_invocation),
                    reason="human_review_approved",
                    approved_by=actor,
                    approved_at=approved_at,
                    expires_at=approval_expires_at,
                ).model_dump(mode="json")
                constraints["ability_authorization"] = ability_grant_payload
            metadata["execution_constraints"] = constraints
            if parsed_invocation.action == "gtm.social_publish":
                metadata["social_publication_state"] = "authorized"
            task.metadata_json = metadata
        elif metadata.get("task_type") == "tool.invoke":
            raise ValueError("pending-review tool task has no valid action to approve")

        if was_withdrawn:
            if self.approval_withdrawn(task):
                raise ValueError("withdrawn approval requires a fresh grant")
            # Rebuild the held dispatch generation. Normal admission below
            # still owns review release and post-commit publication.
            self._dispatches.admit(task=task, held_for_review=True)
        previous_state = task.status
        self._session.flush()
        admission = self.queue_task(tenant_id=tenant_id, task_id=task.id)
        if not admission.ok:
            raise ValueError(admission.reason or "reviewed task failed runtime admission")

        self._record_reviewed_queue_admission(task=task, tenant_id=tenant_id)

        self._governance.append(
            GovernanceEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                event_type="human_review_approved",
                actor=actor,
                decision="approved",
                payload_json={
                    "task_id": str(task.id),
                    "previous_status": previous_state,
                    "approval_grant": grant_payload,
                    "ability_approval_grant": ability_grant_payload,
                },
            )
        )
        self._audit.append(
            AuditEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                category="compliance",
                action="task_review_approved",
                actor=actor,
                details=f"Task {task.id} approved by human review and queued for execution.",
                payload_json={
                    "task_id": str(task.id),
                    "previous_status": previous_state,
                    "approval_grant": grant_payload,
                    "ability_approval_grant": ability_grant_payload,
                },
            )
        )
        self._session.flush()
        return CoordinationResult(ok=True, task_id=task.id, state=task.status)

    def _record_reviewed_queue_admission(self, *, task: ExecutionTask, tenant_id: str) -> None:
        """Persist the canonical receipt after the coordinator enqueues a review."""

        if task.mission_id is None:
            return
        mission = MissionRepository(self._session).lock_for_tenant(
            mission_id=task.mission_id,
            tenant_id=tenant_id,
        )
        if mission is None:
            raise ValueError("reviewed task mission is not owned by tenant")
        metadata = dict(mission.metadata_json or {})
        receipt = metadata.get(MISSION_RUNTIME_QUEUE_ADMISSION_METADATA_KEY)
        if not isinstance(receipt, dict):
            # Direct tenant-owned tasks are legitimate queue/review entrants and
            # have no mission graph materialization receipt to reconcile.
            # Materialized mission tasks must retain the receipt: missing state
            # in that lane is a fail-closed integrity violation.
            if MISSION_RUNTIME_TASK_MATERIALIZATION_METADATA_KEY in metadata:
                raise ValueError("mission runtime queue admission receipt is missing")
            return
        metadata[MISSION_RUNTIME_QUEUE_ADMISSION_METADATA_KEY] = record_reviewed_task_admission(
            receipt,
            task_id=task.id,
            now=datetime.now(UTC).isoformat(),
        )
        reconciliation = metadata.get("runtime_reconciliation")
        if isinstance(reconciliation, dict) and reconciliation.get("reason") == "review_hold_without_active_tasks":
            metadata["runtime_reconciliation"] = {
                **reconciliation,
                "status": "aligned",
                "reason": "reviewed_task_admitted",
                "pending_review_task_count": 0,
                "reconciled_at": datetime.now(UTC).isoformat(),
            }
        MissionRepository(self._session).update_metadata(mission=mission, metadata_json=metadata)
        self._session.flush()

    def _bind_side_effect_invocation_for_approval(
        self,
        *,
        task: ExecutionTask,
        metadata: dict[str, object],
        invocation: ToolInvocation,
    ) -> tuple[ToolInvocation, dict[str, object] | None]:
        """Finalize graph-bound inputs before issuing a payload-bound grant.

        Dependency-produced values are part of the authorized payload. Approving
        the composition seed and binding later would correctly invalidate the V2
        invocation hash at worker promotion. The coordinator is the grant owner,
        so it binds from tenant-scoped durable sibling outputs before hashing.
        """

        raw_dependencies = metadata.get("dependency_keys")
        raw_bindings = metadata.get("input_bindings")
        has_dependencies = isinstance(raw_dependencies, list) and bool(raw_dependencies)
        has_bindings = isinstance(raw_bindings, list) and bool(raw_bindings)
        if task.mission_id is None or (not has_dependencies and not has_bindings):
            return invocation, None

        mission_tasks = self._tasks.list_for_mission_for_tenant(
            mission_id=task.mission_id,
            tenant_id=task.tenant_id,
        )
        try:
            bound_input, audit = apply_input_bindings(
                tool_input=invocation.input,
                task=task,
                mission_tasks=mission_tasks,
            )
        except (DependencyNotReadyError, InputBindingError) as exc:
            raise ValueError(f"side-effect approval input binding failed: {exc}") from exc

        rebound = invocation.model_copy(update={"input": bound_input})
        return rebound, audit

    def mark_dead_letter(self, *, tenant_id: str, task_id: uuid.UUID, reason: str) -> CoordinationResult:
        task = self._require_task(task_id=task_id, tenant_id=tenant_id)
        previous_state = task.status
        transition_task(task, ExecutionTaskState.DEAD_LETTERED)
        self._session.flush()

        move_result = self._queue.move_to_dead_letter(
            tenant_id=tenant_id,
            task_id=task.id,
            reason=reason,
        )
        if not move_result.ok:
            logger.error(
                "dead_letter_queue_move_failed_rolling_back",
                extra={"task_id": str(task_id), "reason": move_result.reason},
            )
            task.status = previous_state
            self._session.flush()
            raise ValueError(move_result.reason or "move to dead letter failed")

        self._governance.append(
            GovernanceEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                event_type="dead_letter",
                actor="execution_coordinator",
                decision=reason,
                payload_json={"task_id": str(task.id)},
            )
        )
        self._session.flush()
        return CoordinationResult(ok=True, task_id=task.id, state=task.status)

    def retry_task(self, *, tenant_id: str, task_id: uuid.UUID) -> CoordinationResult:
        """Re-admit failed/dead-lettered work through governor, policy, review, and queue authority."""
        task = self._require_task_for_update(task_id=task_id, tenant_id=tenant_id)
        if (task.metadata_json or {}).get("cancel_requested"):
            raise ValueError("stop-requested work cannot be retried")
        if task.status not in {ExecutionTaskState.DEAD_LETTERED.value, ExecutionTaskState.FAILED.value}:
            raise ValueError("task is not dead-lettered or failed")

        governor = self._governor.evaluate()
        if not governor.execution_allowed:
            self._emit_denial(task=task, tenant_id=tenant_id, reason=governor.reason)
            return CoordinationResult(False, task.id, task.status, governor.reason)
        try:
            assert_task_mission_scope(session=self._session, task=task)
        except OperatingCharterViolation as exc:
            self._emit_denial(task=task, tenant_id=tenant_id, reason=exc.message)
            return CoordinationResult(False, task.id, task.status, exc.message)

        if self._requires_unapproved_side_effect_review(task):
            self._place_in_review(
                task=task,
                tenant_id=tenant_id,
                reason="side-effecting retry requires a current independent human approval",
            )
            return CoordinationResult(
                False,
                task.id,
                task.status,
                "side-effecting retry requires a current independent human approval",
            )
        if self._requires_unapproved_ability_review(task):
            self._place_in_review(
                task=task,
                tenant_id=tenant_id,
                reason="ability retry requires a current independent human approval",
            )
            return CoordinationResult(
                False,
                task.id,
                task.status,
                "ability retry requires a current independent human approval",
            )
        policy = self._policy.evaluate_task(task)
        if not policy.allowed:
            self._place_in_review(task=task, tenant_id=tenant_id, reason=policy.reason, actor="policy_guardian")
            return CoordinationResult(False, task.id, task.status, policy.reason)

        previous_state = task.status
        self._preserve_retryable_failure(task=task, previous_state=previous_state)
        self._reopen_failed_mission_for_retry(task=task, tenant_id=tenant_id)
        transition_task(task, ExecutionTaskState.QUEUED)
        self._session.flush()
        # The queue only sees the *committed* task retry. The outbox retains
        # one durable admission per task and advances the delivery generation.
        self._dispatches.retry(task=task)

        self._audit.append(
            AuditEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                category="operations",
                action="retry_dead_letter",
                actor="execution_coordinator",
                details=f"Re-admitted retry task {task.id} through runtime gates.",
                payload_json={"task_id": str(task.id), "previous_status": previous_state},
            )
        )
        self._session.flush()
        return CoordinationResult(True, task.id, task.status)

    def _preserve_retryable_failure(self, *, task: ExecutionTask, previous_state: str) -> None:
        """Move the active failure projection into bounded retry history.

        Failure evidence and audits remain the durable explanation of the
        earlier attempt.  The task's ``failure`` field describes only its
        current state, so it must not survive a governed re-admission or a
        later successful completion.
        """

        metadata = dict(task.metadata_json or {})
        failure = metadata.pop("failure", None)
        if isinstance(failure, dict):
            raw_history = metadata.get("retry_history")
            history = list(raw_history) if isinstance(raw_history, list) else []
            history.append(
                {
                    "failure": dict(failure),
                    "previous_status": previous_state,
                    "retried_at": datetime.now(UTC).isoformat(),
                }
            )
            # This is a projection, not the canonical evidence history. Keep
            # it bounded while retained evidence and audits remain immutable.
            metadata["retry_history"] = history[-20:]
        task.metadata_json = metadata

    def _reopen_failed_mission_for_retry(self, *, task: ExecutionTask, tenant_id: str) -> None:
        """Restore current mission execution state through the coordinator.

        A task retry cannot rewrite the historical failed rollup.  It records
        that rollup as superseded by a new governed attempt, then lets the
        worker's existing rollup determine the new result after terminal work.
        """

        if task.mission_id is None:
            return
        mission = MissionRepository(self._session).lock_for_tenant(
            mission_id=task.mission_id,
            tenant_id=tenant_id,
        )
        if mission is None:
            raise ValueError("task mission is not owned by tenant")
        if mission.status != MissionState.FAILED.value:
            return
        metadata = dict(mission.metadata_json or {})
        prior_acceptance = metadata.pop("acceptance", None)
        raw_history = metadata.get("acceptance_history")
        history = list(raw_history) if isinstance(raw_history, list) else []
        if isinstance(prior_acceptance, dict):
            history.append(
                {
                    "acceptance": dict(prior_acceptance),
                    "superseded_by": "governed_task_retry",
                    "task_id": str(task.id),
                    "superseded_at": datetime.now(UTC).isoformat(),
                }
            )
            metadata["acceptance_history"] = history[-20:]
        metadata["runtime_recovery"] = {
            "schema_version": 1,
            "reason": "governed_task_retry",
            "retry_task_id": str(task.id),
            "previous_mission_status": MissionState.FAILED.value,
            "reopened_at": datetime.now(UTC).isoformat(),
        }
        mission.metadata_json = metadata
        transition_mission(mission, MissionState.RUNNING)
        self._session.add(mission)
        self._audit.append(
            AuditEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                category="mission",
                action="mission_reopened_for_retry",
                actor="execution_coordinator",
                details=f"Mission {task.mission_id} reopened after governed retry of task {task.id}.",
                payload_json={"task_id": str(task.id), "previous_status": MissionState.FAILED.value},
            )
        )

    @staticmethod
    def approval_withdrawn(task: ExecutionTask) -> bool:
        """Read the coordinator's existing withdrawal stamps, including legacy queued tasks."""
        constraints = (task.metadata_json or {}).get("execution_constraints")
        if not isinstance(constraints, dict):
            return False
        return any(
            isinstance(grant, dict) and grant.get("revoked_at") is not None
            for grant in (constraints.get("side_effect_authorization"), constraints.get("ability_authorization"))
        )

    def revoke_side_effect_approval(
        self,
        *,
        tenant_id: str,
        task_id: uuid.UUID,
        actor: str,
        reason: str,
    ) -> CoordinationResult:
        """Revoke a queued/pending task grant before worker execution begins."""
        task = self._require_task_for_update(task_id=task_id, tenant_id=tenant_id)
        if task.status not in {
            ExecutionTaskState.PENDING_REVIEW.value,
            ExecutionTaskState.QUEUED.value,
        }:
            raise ValueError(f"approval cannot be revoked from task status '{task.status}'")
        metadata = dict(task.metadata_json or {})
        constraints = dict(metadata.get("execution_constraints") or {})
        raw_side_effect_grant = constraints.get("side_effect_authorization")
        raw_ability_grant = constraints.get("ability_authorization")
        has_side_effect_grant = (
            isinstance(raw_side_effect_grant, dict) and raw_side_effect_grant.get("schema_version") == 2
        )
        has_ability_grant = isinstance(raw_ability_grant, dict) and raw_ability_grant.get("schema_version") == 1
        if not has_side_effect_grant and not has_ability_grant:
            raise ValueError("task has no revocable execution approval")
        grants = [grant for grant in (raw_side_effect_grant, raw_ability_grant) if isinstance(grant, dict)]
        if any(grant.get("revoked_at") is not None for grant in grants):
            raise ValueError("execution approval is already revoked")
        revoked_at = datetime.now(UTC).isoformat()
        grants_by_key = {
            "side_effect_authorization": raw_side_effect_grant,
            "ability_authorization": raw_ability_grant,
        }
        revoked_grant_ids: dict[str, object] = {}
        for key, raw_grant in grants_by_key.items():
            if not isinstance(raw_grant, dict):
                continue
            grant = dict(raw_grant)
            grant["revoked_at"] = revoked_at
            grant["revoked_by"] = actor
            grant["revocation_reason"] = reason
            constraints[key] = grant
            revoked_grant_ids[key] = grant.get("grant_id")
        metadata["execution_constraints"] = constraints
        task.metadata_json = metadata
        if task.status == ExecutionTaskState.QUEUED.value:
            transition_task(task, ExecutionTaskState.PENDING_REVIEW)
            task.requires_human_review = True
            self._dispatches.cancel(task=task)
        self._governance.append(
            GovernanceEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                event_type="human_review_revoked",
                actor=actor,
                decision="revoked",
                payload_json={
                    "task_id": str(task.id),
                    "grant_ids": revoked_grant_ids,
                    "reason": reason,
                    "revoked_at": revoked_at,
                },
            )
        )
        self._audit.append(
            AuditEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                category="compliance",
                action="task_review_revoked",
                actor=actor,
                details=f"Execution approval for task {task.id} was revoked before execution.",
                payload_json={
                    "task_id": str(task.id),
                    "grant_ids": revoked_grant_ids,
                    "reason": reason,
                    "revoked_at": revoked_at,
                },
            )
        )
        self._session.flush()
        return CoordinationResult(ok=True, task_id=task.id, state=task.status, reason="approval_revoked")

    def _emit_denial(self, *, task: ExecutionTask, tenant_id: str, reason: str) -> None:
        self._governance.append(
            GovernanceEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                event_type="dispatch_denied",
                actor="runtime_governor",
                decision=reason,
                payload_json={"task_id": str(task.id)},
            )
        )
        self._session.flush()

    def _require_task(self, *, task_id: uuid.UUID, tenant_id: str) -> ExecutionTask:
        task = self._tasks.get(task_id)
        if task is None or task.tenant_id != tenant_id:
            raise ValueError("task not found for tenant")
        return task

    def _require_task_for_update(self, *, task_id: uuid.UUID, tenant_id: str) -> ExecutionTask:
        task = self._tasks.get_for_update(task_id)
        if task is None or task.tenant_id != tenant_id:
            raise ValueError("task not found for tenant")
        return task
