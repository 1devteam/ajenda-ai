from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.domain.audit_event import AuditEvent
from backend.domain.enums import ExecutionTaskState, MissionState, WorkerLeaseState
from backend.domain.evidence import EVIDENCE_CONTRACT_SCHEMA_VERSION, EvidenceRecord
from backend.domain.execution_task import ExecutionTask
from backend.domain.lineage_record import LineageRecord
from backend.domain.outcome_review import OutcomeReview
from backend.domain.worker_lease import WorkerLease
from backend.queue.base import QueueAdapter
from backend.repositories.audit_event_repository import AuditEventRepository
from backend.repositories.evidence_repository import EvidenceRepository
from backend.repositories.execution_task_repository import ExecutionTaskRepository
from backend.repositories.lineage_record_repository import LineageRecordRepository
from backend.repositories.mission_repository import MissionRepository
from backend.repositories.outcome_review_repository import OutcomeReviewRepository
from backend.repositories.worker_lease_repository import WorkerLeaseRepository
from backend.runtime.state_machine import InvalidTransitionError
from backend.runtime.transitions import transition_lease, transition_mission, transition_task
from backend.services.mission_acceptance import evaluate_mission_acceptance
from backend.services.mission_bridge.queue_admission import current_execution_tasks, is_current_execution_task
from backend.services.mission_composition.artifact_schemas import (
    ARTIFACT_SCHEMAS_BY_KEY,
    crm_filtered_collection_evidence,
    validate_artifact_payload,
)
from backend.services.mission_composition.deliverable_runtime_read_model import refresh_deliverable_completion_metadata
from backend.services.mission_intake_quality import contains_composition_clarification
from backend.services.ontology.algorithms import evaluate_runtime_artifact_completeness
from backend.services.runtime_queue_dispatcher import RuntimeQueueDispatchService
from backend.services.tools.evidence_bridge import (
    build_tool_action_evidence_records,
    declared_materialized_artifact_reference,
)
from backend.services.tools.mission_input_binding import (
    dependency_keys_for_task,
    graph_node_key_for_task,
    handler_output_for_task,
    index_mission_tasks_by_node_key,
    pending_dependency_keys,
)
from backend.services.tools.schemas import SideEffectClass

logger = logging.getLogger("ajenda.worker_runtime_service")


def _mirror_task_output_to_metadata(task_output: dict[str, Any]) -> dict[str, Any]:
    """Project handler output onto task metadata for API/poll consumers."""

    nested_output = task_output.get("output")
    return {
        "handler_result": task_output,
        "output": nested_output if nested_output is not None else task_output,
    }


def _materialized_artifact_reference(task: ExecutionTask, evidence_ids: list[str]) -> list[dict[str, str]]:
    """Attach a durable evidence-backed identity to a declared task artifact."""

    reference = declared_materialized_artifact_reference(task, evidence_ids[0]) if evidence_ids else None
    return [reference] if reference is not None else []


def _task_action_name(task: ExecutionTask) -> str | None:
    metadata = task.metadata_json if isinstance(task.metadata_json, dict) else {}
    invocation = metadata.get("tool_invocation")
    if isinstance(invocation, dict):
        action = invocation.get("action")
        if isinstance(action, str) and action.strip():
            return action.strip()
    return None


def _failure_evidence_record(*, task: ExecutionTask, lease: WorkerLease, worker_id: str, reason: str) -> EvidenceRecord:
    """Build durable evidence for a terminal handler failure.

    Failure evidence is deliberately rejected and never references a successful
    artifact. It lets the runtime graph explain why an artifact was not
    produced while preserving the failed task as the source of truth.
    """

    metadata = task.metadata_json if isinstance(task.metadata_json, dict) else {}
    node_key = metadata.get("graph_node_key")
    graph_reference = {
        key: metadata[key] for key in ("graph_version", "graph_fingerprint", "graph_node_key") if key in metadata
    }
    summary = f"Task {task.id} failed: {reason}"[:4000]
    return EvidenceRecord(
        tenant_id=task.tenant_id,
        mission_id=task.mission_id,
        task_graph_node_key=node_key if isinstance(node_key, str) else None,
        materialization_reference=graph_reference or None,
        execution_task_id=task.id,
        # ``validation`` is the schema-approved evidence type for a rejected
        # runtime result; the structured payload carries the failure subtype.
        evidence_type="validation",
        evidence_source="worker_runtime.fail",
        summary=summary,
        structured_payload={
            "task_id": str(task.id),
            "lease_id": str(lease.id),
            "worker_id": worker_id,
            "failure_code": "HANDLER_FAILED",
            "reason": reason,
            "artifact_produced": False,
        },
        artifact_references=[],
        provenance_metadata={
            "runtime_path": "WorkerRuntimeService.fail",
            "tenant_isolation": task.tenant_id,
        },
        trust_signal={"runtime_authoritative": True, "failure_only": True},
        confidence=1.0,
        collection_status="rejected",
        schema_version=EVIDENCE_CONTRACT_SCHEMA_VERSION,
    )


def _validate_declared_output_contract(task: ExecutionTask, task_output: dict[str, Any] | None) -> None:
    """Validate the exact server-declared artifact before task completion.

    Legacy tasks without an output contract retain their existing completion
    behavior. Every declared contract must emit its named artifact. Artifacts
    with a typed schema must also satisfy that structural schema before runtime
    may persist a completed task.
    """

    metadata = task.metadata_json if isinstance(task.metadata_json, dict) else {}
    raw_contract = metadata.get("expected_output_contract")
    if raw_contract is None:
        raw_contract = metadata.get("output_contract")
    if not isinstance(raw_contract, dict) or not raw_contract:
        return

    artifact = raw_contract.get("artifact")
    if not isinstance(artifact, str) or not artifact.strip():
        raise ValueError("declared output contract must include a non-empty artifact")
    artifact_key = artifact.strip()
    if task_output is None:
        raise ValueError(f"completed task must provide output for declared artifact '{artifact_key}'")

    raw_output = task_output.get("output")
    if not isinstance(raw_output, dict):
        raise ValueError(f"completed task must provide output for declared artifact '{artifact_key}'")
    if artifact_key not in raw_output or raw_output[artifact_key] is None:
        raise ValueError(f"completed task must emit declared artifact '{artifact_key}'")

    schema = ARTIFACT_SCHEMAS_BY_KEY.get(artifact_key)
    if schema is None:
        return
    # A public discovery node can be explicitly marked as an intermediate
    # source stage. Its payload is intentionally raw and may contain unresolved
    # identities; research.observe_contacts owns verification before any
    # terminal artifact is materialized. Never infer this from the action name.
    if raw_contract.get("materialization_role") == "intermediate":
        invocation = metadata.get("tool_invocation")
        action = invocation.get("action") if isinstance(invocation, dict) else None
        invocation_input = invocation.get("input") if isinstance(invocation, dict) else None
        if (
            raw_contract.get("allow_empty") is not True
            or action != "web.research"
            or not isinstance(invocation_input, dict)
            or invocation_input.get("include_public_search") is not True
        ):
            raise ValueError("intermediate output contract is only permitted for public web discovery")
        return
    collection_evidence = (
        crm_filtered_collection_evidence(metadata, raw_output) if artifact_key == "crm_records" else None
    )
    from backend.services.mission_acceptance import verified_fallback_evidence

    verified_evidence = (
        verified_fallback_evidence(metadata, raw_output) if artifact_key == "verified_prospect_candidates" else None
    )
    errors = list(
        validate_artifact_payload(
            schema,
            raw_output[artifact_key],
            crm_collection_evidence=collection_evidence,
            verified_result_evidence=verified_evidence,
        )
    )
    if errors:
        artifact_payload = raw_output[artifact_key]
        if isinstance(artifact_payload, dict) and isinstance(artifact_payload.get("error"), str):
            errors.insert(0, f"handler reported failure: {artifact_payload['error'][:500]}")
        research_gap = raw_output.get("research_gap")
        if isinstance(research_gap, str) and research_gap.strip():
            errors.insert(0, f"research gap: {research_gap[:500]}")
        raise ValueError(f"declared artifact '{artifact_key}' failed schema validation: {'; '.join(errors)}")


def _observe_acceptance_reasons(siblings: list[ExecutionTask], *, require_contacts: bool) -> list[str]:
    """Describe incomplete contact coverage without redefining execution success."""

    if not require_contacts:
        return []
    for item in siblings:
        if _task_action_name(item) != "research.observe_contacts":
            continue
        if item.status != ExecutionTaskState.COMPLETED.value:
            continue
        output = handler_output_for_task(item)
        if output.get("accept_met") is True:
            return []
        observed = int(output.get("observed_count", 0) or 0)
        requested = int(output.get("requested_quantity", 0) or 0)
        return [f"requested {requested} observed contacts, produced {observed}"]
    return []


def _mission_acceptance_contract(mission: Any) -> dict[str, Any]:
    raw_metadata = getattr(mission, "metadata_json", None)
    metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
    raw_intake = metadata.get("mission_intake")
    intake: dict[str, Any] = raw_intake if isinstance(raw_intake, dict) else {}
    raw_context = intake.get("context")
    context: dict[str, Any] = raw_context if isinstance(raw_context, dict) else {}
    raw_composition = context.get("composition")
    composition: dict[str, Any] = raw_composition if isinstance(raw_composition, dict) else {}
    contract = composition.get("acceptance_contract")
    return dict(contract) if isinstance(contract, dict) else {}


_TERMINAL_TASK_STATES: frozenset[str] = frozenset(
    {
        ExecutionTaskState.COMPLETED.value,
        ExecutionTaskState.FAILED.value,
        ExecutionTaskState.CANCELLED.value,
        ExecutionTaskState.DEAD_LETTERED.value,
        ExecutionTaskState.BLOCKED.value,
    }
)

_QUEUE_PAYLOAD_DB_VISIBILITY_GRACE_SECONDS = 30.0


class WorkerRuntimeService:
    def __init__(self, session: Session, queue: QueueAdapter) -> None:
        self._session = session
        self._queue = queue
        self._tasks = ExecutionTaskRepository(session)
        self._leases = WorkerLeaseRepository(session)
        self._audit = AuditEventRepository(session)
        self._dispatches = RuntimeQueueDispatchService(session, queue)

    def claim_next_task(self, *, tenant_id: str, worker_id: str) -> ExecutionTask | None:
        message = self._queue.claim_task(tenant_id=tenant_id, worker_id=worker_id)
        if message is None:
            return None

        task = self._tasks.get(message.task_id)
        if task is None or task.tenant_id != tenant_id:
            enqueued_at = message.enqueued_at
            if enqueued_at.tzinfo is None:
                enqueued_at = enqueued_at.replace(tzinfo=UTC)
            payload_age_seconds = max(0.0, (datetime.now(UTC) - enqueued_at).total_seconds())
            if task is None and payload_age_seconds < _QUEUE_PAYLOAD_DB_VISIBILITY_GRACE_SECONDS:
                logger.warning(
                    "claim_task_db_visibility_retry",
                    extra={
                        "task_id": str(message.task_id),
                        "worker_id": worker_id,
                        "payload_age_seconds": payload_age_seconds,
                    },
                )
                released = self._queue.release_lease(
                    tenant_id=tenant_id,
                    task_id=message.task_id,
                    worker_id=worker_id,
                )
                if not released.ok:
                    raise RuntimeError(released.reason or "failed to release queue payload during DB visibility grace")
                return None
            logger.error(
                "claim_task_not_in_db",
                extra={
                    "task_id": str(message.task_id),
                    "worker_id": worker_id,
                    "payload_age_seconds": payload_age_seconds,
                },
            )
            quarantined = self._queue.fail_task(
                tenant_id=tenant_id,
                task_id=message.task_id,
                worker_id=worker_id,
                reason="claimed queue payload has no matching tenant execution task",
            )
            if not quarantined.ok:
                released = self._queue.release_lease(
                    tenant_id=tenant_id,
                    task_id=message.task_id,
                    worker_id=worker_id,
                )
                if not released.ok:
                    logger.critical(
                        "orphan_queue_release_failed",
                        extra={"tenant_id": tenant_id, "task_id": str(message.task_id), "reason": released.reason},
                    )
            self._audit.append(
                AuditEvent(
                    tenant_id=tenant_id,
                    mission_id=None,
                    category="worker",
                    action="orphan_queue_payload_quarantined"
                    if quarantined.ok
                    else "orphan_queue_payload_quarantine_failed",
                    actor=worker_id,
                    details="Claimed queue payload did not resolve to a tenant-owned execution task.",
                    payload_json={
                        "task_id": str(message.task_id),
                        "payload_mission_id": str(message.mission_id),
                        "payload_age_seconds": payload_age_seconds,
                        "quarantined": quarantined.ok,
                        "reason": quarantined.reason,
                    },
                )
            )
            self._session.commit()
            return None

        # Serialize delivery against the coordinator's withdrawal and stop writes.
        self._session.refresh(task, with_for_update=True)
        if task.tenant_id != tenant_id:
            raise ValueError("claim tenant changed")
        from backend.services.execution_coordinator import ExecutionCoordinator

        if task.status == ExecutionTaskState.PENDING_REVIEW.value or (
            task.status == ExecutionTaskState.QUEUED.value and ExecutionCoordinator.approval_withdrawn(task)
        ):
            self._reconcile_claimed_terminal_queue_artifact(
                tenant_id=tenant_id, task=task, worker_id=worker_id, withdrawn=True
            )
            return None

        if task.status in _TERMINAL_TASK_STATES:
            self._reconcile_claimed_terminal_queue_artifact(
                tenant_id=tenant_id,
                task=task,
                worker_id=worker_id,
            )
            return None

        mission = (
            MissionRepository(self._session).get_for_tenant(mission_id=task.mission_id, tenant_id=tenant_id)
            if task.mission_id is not None
            else None
        )
        if (
            mission is not None
            and isinstance(mission.metadata_json, dict)
            and not is_current_execution_task(mission.metadata_json, task.id)
        ):
            # An already-published stale delivery must retire, not run or retry.
            self._stage_stop(task=task, actor=worker_id, reason="materialization_superseded")
            self._session.commit()
            self._reconcile_claimed_terminal_queue_artifact(tenant_id=tenant_id, task=task, worker_id=worker_id)
            return None
        if mission is not None and contains_composition_clarification(mission.metadata_json):
            # Stale UI clarification graphs must not execute. Cancel the queued
            # task through the normal task transition and leave an audit trail.
            transition_task(task, ExecutionTaskState.CANCELLED)
            self._session.add(task)
            self._audit.append(
                AuditEvent(
                    tenant_id=tenant_id,
                    mission_id=task.mission_id,
                    category="worker",
                    action="stale_task_cancelled",
                    actor=worker_id,
                    details="Queued task cancelled because mission intake contains planner clarification text.",
                    payload_json={"task_id": str(task.id)},
                )
            )
            self._maybe_rollup_mission_status(task=task, worker_id=worker_id)
            self._session.commit()
            # The cancellation is durable. Release would requeue the terminal task.
            self._reconcile_claimed_terminal_queue_artifact(tenant_id=tenant_id, task=task, worker_id=worker_id)
            return None

        pending: list[str] = []
        savepoint = self._session.begin_nested()
        try:
            self._assert_no_active_lease(tenant_id=tenant_id, task_id=task.id)
            transition_task(task, ExecutionTaskState.CLAIMED)
            lease = self._leases.add(
                WorkerLease(
                    tenant_id=tenant_id,
                    task_id=task.id,
                    status=WorkerLeaseState.CLAIMED.value,
                    holder_identity=worker_id,
                    heartbeat_at=datetime.now(UTC),
                )
            )
            task.metadata_json = {**task.metadata_json, "worker_lease_id": str(lease.id)}
            self._session.flush()

            # Ability graph: do not start work until dependency_keys are completed.
            if task.mission_id is not None:
                mission_tasks = self._tasks.list_for_mission_for_tenant(mission_id=task.mission_id, tenant_id=tenant_id)
                pending = pending_dependency_keys(task=task, mission_tasks=mission_tasks)
                if pending:
                    logger.info(
                        "claim_deferred_dependencies",
                        extra={
                            "task_id": str(task.id),
                            "pending_keys": pending,
                            "worker_id": worker_id,
                        },
                    )
                    task.metadata_json = {
                        **(task.metadata_json if isinstance(task.metadata_json, dict) else {}),
                        "dependency_deferral": {
                            "pending_keys": pending,
                            "deferred_at": datetime.now(UTC).isoformat(),
                        },
                    }

            savepoint.commit()
            if not pending:
                self._session.commit()
        except Exception as exc:
            logger.error(
                "claim_db_failed_releasing_queue_claim",
                extra={"task_id": str(task.id), "worker_id": worker_id, "error": str(exc)},
            )
            if savepoint.is_active:
                savepoint.rollback()
            else:
                self._session.rollback()
            try:
                compensation = self._queue.release_lease(
                    tenant_id=tenant_id,
                    task_id=task.id,
                    worker_id=worker_id,
                )
                if not compensation.ok:
                    raise RuntimeError(compensation.reason or "claim compensation rejected")
            except Exception as release_exc:
                logger.critical(
                    "claim_compensation_failed",
                    extra={
                        "task_id": str(task.id),
                        "worker_id": worker_id,
                        "release_error": str(release_exc),
                    },
                )
            raise

        if pending:
            # Keep the outer transaction open until the owner acknowledges release.
            # An ambiguous acknowledgement must never trigger claim compensation twice.
            try:
                self.release(tenant_id=tenant_id, lease_id=lease.id, worker_id=worker_id)
            except Exception:
                if self._session.in_transaction():
                    self._session.rollback()
                raise
            return None
        return task

    def heartbeat(self, *, tenant_id: str, lease_id: uuid.UUID, worker_id: str) -> WorkerLease:
        lease = self._get_owned_lease(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
        if lease.status not in {WorkerLeaseState.CLAIMED.value, WorkerLeaseState.ACTIVE.value}:
            raise ValueError("lease is not heartbeat-eligible")

        result = self._queue.heartbeat(tenant_id=tenant_id, task_id=lease.task_id, worker_id=worker_id)
        if not result.ok:
            raise ValueError(result.reason or "heartbeat rejected")

        if lease.status == WorkerLeaseState.CLAIMED.value:
            transition_lease(lease, WorkerLeaseState.ACTIVE)
        lease.heartbeat_at = datetime.now(UTC)
        self._session.flush()
        self._session.commit()
        return lease

    def _finish_stop(self, *, task: ExecutionTask, lease: WorkerLease, worker_id: str) -> ExecutionTask:
        """Commit an owned stop before acknowledging the processing payload."""
        if (
            lease.status not in {WorkerLeaseState.CLAIMED.value, WorkerLeaseState.ACTIVE.value}
            or task.tenant_id != lease.tenant_id
            or task.id != lease.task_id
            or task.metadata_json.get("worker_lease_id") != str(lease.id)
        ):
            raise ValueError("stop requires current task claim")
        prior = task.status
        transition_task(task, ExecutionTaskState.CANCELLED)
        self._dispatches.cancel(task=task)
        self._transition_lease_to_released(lease)
        self._audit.append(
            AuditEvent(
                tenant_id=task.tenant_id,
                mission_id=task.mission_id,
                category="worker",
                action="task_cancelled_after_request",
                actor=worker_id,
                details=f"Honored stop request for {prior} task {task.id}.",
                payload_json={"task_id": str(task.id), "lease_id": str(lease.id), "previous_status": prior},
            )
        )
        self._maybe_rollup_mission_status(task=task, worker_id=worker_id)
        self._session.commit()
        self._reconcile_claimed_terminal_queue_artifact(tenant_id=task.tenant_id, task=task, worker_id=worker_id)
        return task

    def stop_before_handler(
        self, *, tenant_id: str, worker_id: str, lease_id: uuid.UUID, task_id: uuid.UUID
    ) -> ExecutionTask:
        """Honor a durable stop between execution start and handler invocation."""
        lease = self._get_owned_lease(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
        self._session.refresh(lease, with_for_update=True)
        if lease.task_id != task_id or lease.tenant_id != tenant_id or lease.holder_identity != worker_id:
            raise ValueError("stop ownership changed")
        task = self._get_task_for_lease(lease)
        self._session.refresh(task, with_for_update=True)
        if task.status != ExecutionTaskState.RUNNING.value or not task.metadata_json.get("cancel_requested"):
            raise ValueError("no running stop request")
        return self._finish_stop(task=task, lease=lease, worker_id=worker_id)

    def start_execution(self, *, tenant_id: str, lease_id: uuid.UUID, worker_id: str) -> ExecutionTask:
        lease = self._get_owned_lease(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
        task = self._get_task_for_lease(lease)
        self._session.refresh(lease, with_for_update=True)
        self._session.refresh(task, with_for_update=True)
        if lease.holder_identity != worker_id or lease.tenant_id != tenant_id:
            raise ValueError("lease no longer owned")
        self._assert_current_releasable_claim(tenant_id=tenant_id, lease=lease, task=task)
        if task.metadata_json.get("cancel_requested"):
            return self._finish_stop(task=task, lease=lease, worker_id=worker_id)
        if task.status == ExecutionTaskState.CLAIMED.value:
            if lease.status == WorkerLeaseState.CLAIMED.value:
                transition_lease(lease, WorkerLeaseState.ACTIVE)
            lease.heartbeat_at = datetime.now(UTC)
            transition_task(task, ExecutionTaskState.RUNNING)
            self._session.flush()
            self._session.commit()
        return task

    def complete(
        self,
        *,
        tenant_id: str,
        lease_id: uuid.UUID,
        worker_id: str,
        task_output: dict[str, Any] | None = None,
        output_reason: str | None = None,
    ) -> ExecutionTask:
        lease = self._get_owned_lease(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
        task = self._get_task_for_lease(lease)
        self._session.refresh(lease, with_for_update=True)
        self._session.refresh(task, with_for_update=True)
        if (
            lease.holder_identity != worker_id
            or lease.tenant_id != tenant_id
            or task.tenant_id != tenant_id
            or task.id != lease.task_id
            or lease.status != WorkerLeaseState.ACTIVE.value
            or (task.metadata_json or {}).get("worker_lease_id") != str(lease.id)
        ):
            raise ValueError("completion requires the current active claim")
        if task.status != ExecutionTaskState.RUNNING.value:
            raise ValueError("task is not running")
        metadata = task.metadata_json if isinstance(task.metadata_json, dict) else {}
        if metadata.get("cancel_requested"):
            # Cancellation cannot undo an effect. Keep the ordinary evidence path
            # for completed writes and conservatively preserve unclassified results.
            effect = (task_output or {}).get("side_effect_class")
            known_read = effect in (SideEffectClass.NONE, SideEffectClass.INTERNAL_READ, SideEffectClass.EXTERNAL_READ)
            if known_read or (metadata.get("task_type") == "echo" and effect is None):
                return self._finish_stop(task=task, lease=lease, worker_id=worker_id)
            task.metadata_json = {**metadata, "stop_disposition": "handler_finished_before_stop"}
        _validate_declared_output_contract(task, task_output)

        transition_task(task, ExecutionTaskState.COMPLETED)
        self._transition_lease_to_released(lease)
        lease.heartbeat_at = datetime.now(UTC)
        evidence_ids_for_review: list[str] = []
        if task_output is not None:
            task.metadata_json = {**task.metadata_json, **_mirror_task_output_to_metadata(task_output)}
            lineage_record = LineageRecordRepository(self._session).append(
                LineageRecord(
                    tenant_id=task.tenant_id,
                    mission_id=task.mission_id,
                    fleet_id=task.fleet_id,
                    branch_id=task.branch_id,
                    task_id=task.id,
                    worker_lease_id=lease.id,
                    relationship_type="task_output",
                    relationship_reason=output_reason,
                    metadata_json=task_output,
                )
            )
            evidence_repo = EvidenceRepository(self._session)
            for evidence_record in build_tool_action_evidence_records(
                task=task,
                lease=lease,
                task_output=task_output,
                lineage_record=lineage_record,
            ):
                added = evidence_repo.add(evidence_record)
                evidence_ids_for_review.append(str(added.id))
            materialized_artifacts = _materialized_artifact_reference(task, evidence_ids_for_review)
            if materialized_artifacts:
                task.metadata_json = {
                    **task.metadata_json,
                    "materialized_artifacts": materialized_artifacts,
                }
                # The task projection is not the durable evidence contract.
                # Copy the declared artifact identity onto the tenant-scoped
                # evidence row so artifact references survive task projection
                # refreshes and can be reconciled independently.
                for reference in materialized_artifacts:
                    evidence_id = reference.get("evidence_id")
                    if not isinstance(evidence_id, str):
                        continue
                    materialized_evidence = evidence_repo.get_for_tenant(
                        evidence_id=uuid.UUID(evidence_id),
                        tenant_id=task.tenant_id,
                    )
                    if materialized_evidence is None:
                        raise ValueError("materialized artifact evidence is missing for the task tenant")
                    references = list(materialized_evidence.artifact_references or [])
                    if reference not in references:
                        references.append(reference)
                        materialized_evidence.artifact_references = references
                        evidence_repo.update(materialized_evidence)

            # Outcome review bridge for high-risk GTM side-effecting actions (PR pilot coherence)
            # Auto-creates a draft review post-completion for missions launched with high-risk GTM
            # via ability-runtime (where requires_human_review and side_effect_authorization are set).
            # This fulfills the "completion + evidence + outcome review" stage and removes
            # "create_outcome_review" from mission lifecycle missing steps.
            # Creation is internal (no permission gate) and respects OutcomeReview contract
            # (no runtime mutation).
            if self._is_high_risk_gtm_side_effect(task, task_output):
                self._create_draft_outcome_review(
                    task=task,
                    task_output=task_output,
                    evidence_ids=evidence_ids_for_review,
                )

        self._audit.append(
            AuditEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                category="worker",
                action="task_completed",
                actor=worker_id,
                details=f"Completed task {task.id}",
                payload_json={"task_id": str(task.id), "lease_id": str(lease.id)},
            )
        )
        self._refresh_deliverable_completion_read_model(task=task)
        self._maybe_rollup_mission_status(task=task, worker_id=worker_id)
        self._session.flush()
        self._session.commit()

        result = self._queue.complete_task(tenant_id=tenant_id, task_id=task.id, worker_id=worker_id)
        if not result.ok:
            self._record_terminal_queue_cleanup_failure(
                tenant_id=tenant_id,
                task=task,
                lease=lease,
                worker_id=worker_id,
                queue_operation="complete_task",
                audit_action="terminal_queue_complete_cleanup_failed",
                reason=result.reason or "complete rejected",
            )
        return task

    def _refresh_deliverable_completion_read_model(self, *, task: ExecutionTask) -> None:
        """Refresh non-authoritative deliverable state without blocking task completion."""

        if task.mission_id is None:
            return
        try:
            mission = MissionRepository(self._session).get_for_tenant(
                mission_id=task.mission_id,
                tenant_id=task.tenant_id,
            )
            if mission is None:
                return
            siblings = current_execution_tasks(
                metadata=dict(mission.metadata_json or {}),
                tasks=self._tasks.list_for_mission(task.mission_id),
                tenant_id=task.tenant_id,
                mission_id=task.mission_id,
            )
            if not any(sibling.id == task.id for sibling in siblings):
                return
            updated_metadata, completion = refresh_deliverable_completion_metadata(
                dict(mission.metadata_json or {}),
                siblings,
            )
            if completion is None:
                return
            mission.metadata_json = updated_metadata
            self._session.add(mission)
        except Exception as exc:
            logger.warning(
                "deliverable_completion_refresh_skipped",
                extra={
                    "mission_id": str(task.mission_id),
                    "task_id": str(task.id),
                    "reason": str(exc),
                },
            )

    def _maybe_rollup_mission_status(self, *, task: ExecutionTask, worker_id: str) -> None:
        """Advance mission status when graph tasks finish (composition path stays planned today)."""

        if task.mission_id is None:
            return
        mission = MissionRepository(self._session).get_for_tenant(
            mission_id=task.mission_id,
            tenant_id=task.tenant_id,
        )
        if mission is None:
            return
        # Do not reopen terminal missions.
        if mission.status in {
            MissionState.COMPLETED.value,
            MissionState.FAILED.value,
            MissionState.CANCELLED.value,
            MissionState.ARCHIVED.value,
        }:
            return

        siblings = current_execution_tasks(
            metadata=dict(mission.metadata_json or {}),
            tasks=self._tasks.list_for_mission(task.mission_id),
            tenant_id=task.tenant_id,
            mission_id=task.mission_id,
        )
        if not any(sibling.id == task.id for sibling in siblings):
            return
        # A blocked node was terminalized solely because a source dependency
        # failed. A successful governed retry may now satisfy that dependency.
        # This routine only recognizes the historical blocked-by-dependency
        # evidence; it never resurrects a user-cancelled or independently
        # failed task, and the coordinator remains the sole admission owner.
        node_tasks = index_mission_tasks_by_node_key(siblings)
        # Cancellation is permanent for this graph. Propagate it separately
        # from recoverable failures and never reactivate a withdrawn review.
        cancelled_keys = {
            key
            for key, item in node_tasks.items()
            if item.status == ExecutionTaskState.CANCELLED.value
            or (
                item.status == ExecutionTaskState.BLOCKED.value
                and (item.metadata_json or {}).get("blocked_by_dependency_cancellation")
            )
        }
        while cancelled_keys:
            discovered: set[str] = set()
            for item in siblings:
                if item.status not in {
                    ExecutionTaskState.PLANNED.value,
                    ExecutionTaskState.QUEUED.value,
                    ExecutionTaskState.PENDING_REVIEW.value,
                }:
                    continue
                causes = sorted(cancelled_keys.intersection(dependency_keys_for_task(item)))
                if not causes:
                    continue
                transition_task(item, ExecutionTaskState.BLOCKED)
                item.metadata_json = {
                    **item.metadata_json,
                    "blocked_by_dependency_cancellation": causes,
                    "failure": {"code": "DEPENDENCY_CANCELLED", "retryable": False},
                }
                self._dispatches.cancel(task=item)
                self._audit.append(
                    AuditEvent(
                        tenant_id=item.tenant_id,
                        mission_id=item.mission_id,
                        category="execution_task",
                        action="dependency_cancelled",
                        actor=worker_id,
                        details="Blocked downstream work after prerequisite cancellation.",
                        payload_json={"task_id": str(item.id), "dependency_keys": causes},
                    )
                )
                key = graph_node_key_for_task(item)
                if key and node_tasks.get(key) is item:
                    discovered.add(key)
            cancelled_keys = discovered
        for dependent in siblings:
            if dependent.status != ExecutionTaskState.BLOCKED.value:
                continue
            meta = dependent.metadata_json if isinstance(dependent.metadata_json, dict) else {}
            blocked_by = meta.get("blocked_by_dependency_failure")
            dependencies = meta.get("dependency_keys")
            failure = meta.get("failure")
            if (
                not isinstance(blocked_by, list)
                or not blocked_by
                or not isinstance(dependencies, list)
                or not dependencies
                or not isinstance(failure, dict)
                or failure.get("code") != "DEPENDENCY_FAILED"
            ):
                continue
            prerequisites = [node_tasks.get(str(key)) for key in dependencies]
            if any(
                predecessor is None or predecessor.status != ExecutionTaskState.COMPLETED.value
                for predecessor in prerequisites
            ):
                continue
            with self._session.begin_nested():
                history = meta.get("dependency_block_history")
                bounded_history = list(history) if isinstance(history, list) else []
                bounded_history.append(
                    {
                        "blocked_by_dependency_failure": [str(key) for key in blocked_by],
                        "failure": dict(failure),
                        "recovered_at": datetime.now(UTC).isoformat(),
                    }
                )
                next_meta = dict(meta)
                next_meta.pop("blocked_by_dependency_failure", None)
                next_meta.pop("failure", None)
                next_meta["dependency_block_history"] = bounded_history[-20:]
                dependent.metadata_json = next_meta
                self._session.add(dependent)
                self._session.flush()

                # No direct dispatch or independent governor from the worker.
                from backend.services.execution_coordinator import ExecutionCoordinator

                admission = ExecutionCoordinator(self._session, self._queue).queue_task(
                    tenant_id=dependent.tenant_id,
                    task_id=dependent.id,
                )
                if admission.ok:
                    self._audit.append(
                        AuditEvent(
                            tenant_id=dependent.tenant_id,
                            mission_id=dependent.mission_id,
                            category="execution_task",
                            action="dependency_recovered",
                            actor=worker_id,
                            details=f"Task {dependent.id} re-admitted after its dependencies recovered.",
                            payload_json={
                                "task_id": str(dependent.id),
                                "dependency_keys": [str(key) for key in dependencies],
                            },
                        )
                    )
            # A denied or held review is retained as the coordinator's state;
            # it is never silently treated as a newly executable task.
        # The worker may have deferred an ALREADY-admitted queued task while
        # waiting for its prerequisites. Once all prerequisites complete it
        # only resumes that existing admission: no fresh permission decision
        # or new workflow-owner is invented here. The final tool boundary
        # still rechecks any expiry, revocation, and payload-bound grants.
        completed_key = graph_node_key_for_task(task) if task.status == ExecutionTaskState.COMPLETED.value else None
        for dependent in siblings:
            if dependent.status != ExecutionTaskState.QUEUED.value:
                continue
            metadata = dependent.metadata_json if isinstance(dependent.metadata_json, dict) else {}
            deferral = metadata.get("dependency_deferral")
            deps = metadata.get("dependency_keys")
            if not isinstance(deferral, dict):
                if completed_key and completed_key in dependency_keys_for_task(dependent):
                    self._dispatches.wake_pending(task=dependent)
                continue
            if not isinstance(deps, list) or not deps:
                continue
            prerequisites = [node_tasks.get(str(key)) for key in deps]
            if any(
                predecessor is None or predecessor.status != ExecutionTaskState.COMPLETED.value
                for predecessor in prerequisites
            ):
                continue
            next_metadata = dict(metadata)
            next_metadata.pop("dependency_deferral", None)
            next_metadata["dependency_redispatched_at"] = datetime.now(UTC).isoformat()
            dependent.metadata_json = next_metadata
            self._dispatches.retry(task=dependent)
            self._audit.append(
                AuditEvent(
                    tenant_id=dependent.tenant_id,
                    mission_id=dependent.mission_id,
                    category="execution_task",
                    action="dependency_redispatched",
                    actor=worker_id,
                    details=f"Task {dependent.id} is eligible after prerequisites completed.",
                    payload_json={
                        "task_id": str(dependent.id),
                        "dependency_keys": [str(key) for key in deps],
                    },
                )
            )
        self._session.flush()
        open_tasks = [item for item in siblings if item.status not in _TERMINAL_TASK_STATES]
        failedish = {
            ExecutionTaskState.FAILED.value,
            ExecutionTaskState.DEAD_LETTERED.value,
            ExecutionTaskState.BLOCKED.value,
        }
        # A failed graph node makes every still-open dependent node impossible.
        # Terminalize those descendants now so missions cannot remain running
        # forever behind queued dependency deferrals.
        failed_node_keys = {
            str((item.metadata_json or {}).get("graph_node_key"))
            for item in siblings
            if item.status in failedish
            and isinstance(item.metadata_json, dict)
            and isinstance(item.metadata_json.get("graph_node_key"), str)
        }
        if failed_node_keys:
            changed = False
            for item in siblings:
                if item.status not in {
                    ExecutionTaskState.PLANNED.value,
                    ExecutionTaskState.QUEUED.value,
                    ExecutionTaskState.CLAIMED.value,
                }:
                    continue
                deps = (item.metadata_json or {}).get("dependency_keys", [])
                if not isinstance(deps, list) or not failed_node_keys.intersection(str(dep) for dep in deps):
                    continue
                transition_task(item, ExecutionTaskState.BLOCKED)
                item.metadata_json = {
                    **(item.metadata_json if isinstance(item.metadata_json, dict) else {}),
                    "blocked_by_dependency_failure": sorted(failed_node_keys.intersection(str(dep) for dep in deps)),
                    "failure": {"code": "DEPENDENCY_FAILED", "retryable": False},
                }
                self._session.add(item)
                changed = True
            if changed:
                self._session.flush()
                # Re-run the same reconciliation so failures propagate through
                # more than one graph edge (A→B→C) in a single worker event.
                self._maybe_rollup_mission_status(task=task, worker_id=worker_id)
                return

        try:
            if open_tasks:
                # First successful completion while others remain → running.
                if mission.status in {
                    MissionState.PLANNED.value,
                    MissionState.APPROVED.value,
                    MissionState.QUEUED.value,
                    MissionState.PAUSED.value,
                }:
                    transition_mission(mission, MissionState.RUNNING)
                    self._session.add(mission)
                    self._audit.append(
                        AuditEvent(
                            tenant_id=task.tenant_id,
                            mission_id=task.mission_id,
                            category="mission",
                            action="mission_running",
                            actor=worker_id,
                            details=f"Mission {task.mission_id} marked running after task {task.id}",
                            payload_json={"task_id": str(task.id), "open_tasks": len(open_tasks)},
                        )
                    )
                return

            # All graph tasks terminal.
            any_failed = any(item.status in failedish for item in siblings)
            acceptance_contract = _mission_acceptance_contract(mission)
            acceptance_reasons = _observe_acceptance_reasons(
                siblings,
                require_contacts=acceptance_contract.get("require_observed_contacts", True) is True,
            )
            scope_results: list[dict[str, Any]] = []
            contract_met, contract_reasons = evaluate_mission_acceptance(
                tasks=siblings,
                contract=acceptance_contract,
                session=self._session,
                mission=mission,
                scope_results=scope_results,
            )
            for reason in contract_reasons:
                if reason not in acceptance_reasons:
                    acceptance_reasons.append(reason)
            if any_failed and "one or more execution tasks failed" not in acceptance_reasons:
                acceptance_reasons.append("one or more execution tasks failed")
            acceptance_met = contract_met and not acceptance_reasons and not any_failed
            # A terminal task graph is not a successful product result when a
            # mission declared a durable deliverable whose read model is still
            # incomplete.  The refresh above records this independently of task
            # acceptance; fold that persisted fact into the mission outcome so
            # callers cannot mistake raw terminal output for a usable artifact.
            raw_intake = (
                mission.metadata_json.get("mission_intake") if isinstance(mission.metadata_json, dict) else None
            )
            raw_context = raw_intake.get("context") if isinstance(raw_intake, dict) else None
            raw_composition = raw_context.get("composition") if isinstance(raw_context, dict) else None
            raw_runtime_state = (
                raw_composition.get("deliverable_runtime_state") if isinstance(raw_composition, dict) else None
            )
            raw_completion = raw_runtime_state.get("completion") if isinstance(raw_runtime_state, dict) else None
            if isinstance(raw_runtime_state, dict) and not (
                isinstance(raw_completion, dict) and raw_completion.get("complete") is True
            ):
                acceptance_reasons.append("durable deliverable is incomplete")
                acceptance_met = False
            acceptance_status = "met" if acceptance_met else "partially_met"
            runtime_artifacts: list[str] = []
            for sibling in siblings:
                sibling_metadata = sibling.metadata_json if isinstance(sibling.metadata_json, dict) else {}
                raw_artifacts = sibling_metadata.get("materialized_artifacts") or []
                if not isinstance(raw_artifacts, list):
                    continue
                for artifact_ref in raw_artifacts:
                    if isinstance(artifact_ref, dict) and isinstance(
                        artifact_key := artifact_ref.get("artifact_key"), str
                    ):
                        runtime_artifacts.append(artifact_key)
            runtime_algorithm = evaluate_runtime_artifact_completeness(
                task_count=len(siblings),
                failed_task_count=sum(1 for item in siblings if item.status in failedish),
                acceptance_met=acceptance_met,
                acceptance_reasons=acceptance_reasons,
                materialized_artifact_keys=runtime_artifacts,
            )
            business_outcome_status = None
            for sibling in siblings:
                result = (
                    sibling.metadata_json.get("handler_result") if isinstance(sibling.metadata_json, dict) else None
                )
                output = result.get("output") if isinstance(result, dict) else None
                evaluation = output.get("goal_progress_evaluation") if isinstance(output, dict) else None
                if isinstance(evaluation, dict) and isinstance(evaluation.get("status"), str):
                    business_outcome_status = evaluation["status"]
            mission.metadata_json = {
                **(mission.metadata_json if isinstance(mission.metadata_json, dict) else {}),
                "acceptance": {
                    "status": acceptance_status,
                    "scope": "runtime_execution_and_deliverable",
                    "business_outcome_status": business_outcome_status,
                    "reasons": acceptance_reasons,
                    "evaluated_at": datetime.now(UTC).isoformat(),
                    "task_count": len(siblings),
                    **({"objective_results": scope_results} if "scope_requirements" in acceptance_contract else {}),
                    "algorithm_results": [runtime_algorithm.model_dump(mode="json")],
                },
            }
            if not acceptance_met:
                self._audit.append(
                    AuditEvent(
                        tenant_id=task.tenant_id,
                        mission_id=task.mission_id,
                        category="mission",
                        action="mission_acceptance_unmet",
                        actor=worker_id,
                        details="; ".join(acceptance_reasons),
                        payload_json={
                            "status": acceptance_status,
                            "reasons": acceptance_reasons,
                            "contract": acceptance_contract,
                        },
                    )
                )
            # Mission state reports runtime execution. Deliverable quality is
            # recorded independently above so partial evidence does not erase a
            # successfully executed, persisted, and read-back-verified result.
            # Terminal task execution is not mission success. A mission whose
            # acceptance or deliverable contract is unmet must remain visibly
            # failed so callers cannot mistake raw/intermediate output for a
            # valid product result.
            target = MissionState.FAILED if any_failed or not acceptance_met else MissionState.COMPLETED
            if mission.status != MissionState.RUNNING.value:
                # Hop through running when coming from planned/queued so state machine stays honest.
                if mission.status in {
                    MissionState.PLANNED.value,
                    MissionState.APPROVED.value,
                    MissionState.QUEUED.value,
                    MissionState.PAUSED.value,
                }:
                    transition_mission(mission, MissionState.RUNNING)
            transition_mission(mission, target)
            self._session.add(mission)
            self._audit.append(
                AuditEvent(
                    tenant_id=task.tenant_id,
                    mission_id=task.mission_id,
                    category="mission",
                    action="mission_completed" if target == MissionState.COMPLETED else "mission_failed",
                    actor=worker_id,
                    details=f"Mission {task.mission_id} rolled up to {target.value} after graph terminalization",
                    payload_json={
                        "task_id": str(task.id),
                        "task_count": len(siblings),
                        "mission_status": target.value,
                        "acceptance_status": acceptance_status,
                    },
                )
            )
        except InvalidTransitionError as exc:
            logger.warning(
                "mission_status_rollup_skipped",
                extra={
                    "mission_id": str(task.mission_id),
                    "mission_status": mission.status,
                    "reason": str(exc),
                },
            )

    def cancel_task(self, *, tenant_id: str, task_id: uuid.UUID, actor: str, reason: str) -> ExecutionTask:
        task = self._tasks.get_for_tenant(task_id=task_id, tenant_id=tenant_id)
        if task is None:
            raise ValueError("task not found for tenant")
        self._session.refresh(task, with_for_update=True)
        if task.tenant_id != tenant_id:
            raise ValueError("task not found for tenant")
        if task.status in _TERMINAL_TASK_STATES:
            return task
        self._stage_stop(task=task, actor=actor, reason=reason)
        self._maybe_rollup_mission_status(task=task, worker_id=actor)
        self._session.commit()
        if task.status == ExecutionTaskState.CANCELLED.value:
            # SQL cancellation commits first; only then may a queue pending
            # payload be removed. A claimed owner is never overridden.
            RuntimeQueueDispatchService(self._session, self._queue, tenant_id=tenant_id).reconcile_cancelled()
        return task

    def _stage_stop(self, *, task: ExecutionTask, actor: str, reason: str) -> None:
        """Stage one locked task in the caller's task or mission transaction."""
        metadata = task.metadata_json if isinstance(task.metadata_json, dict) else {}
        if task.status in {ExecutionTaskState.RUNNING.value, ExecutionTaskState.CLAIMED.value}:
            task.metadata_json = {
                **metadata,
                "cancel_requested": True,
                "cancel_requested_at": datetime.now(UTC).isoformat(),
                "cancel_reason": reason,
            }
            action = "task_cancellation_requested"
        else:
            transition_task(task, ExecutionTaskState.CANCELLED)
            task.metadata_json = {**metadata, "cancel_reason": reason}
            action = "task_cancelled"
            self._dispatches.cancel(task=task)
        self._audit.append(
            AuditEvent(
                tenant_id=task.tenant_id,
                mission_id=task.mission_id,
                category="worker",
                action=action,
                actor=actor,
                details=reason,
                payload_json={"task_id": str(task.id), "status": task.status},
            )
        )

    def cancel_mission(self, *, tenant_id: str, mission_id: uuid.UUID, actor: str, reason: str) -> dict[str, Any]:
        mission = MissionRepository(self._session).lock_for_tenant(mission_id=mission_id, tenant_id=tenant_id)
        if mission is None:
            raise ValueError("mission not found for tenant")
        tasks = self._tasks.list_for_mission_for_tenant(mission_id=mission_id, tenant_id=tenant_id)
        cancelled = requested = 0
        for task in tasks:
            self._session.refresh(task, with_for_update=True)
            if task.tenant_id != tenant_id or task.mission_id != mission_id:
                raise ValueError("task outside mission stop scope")
            if task.status in _TERMINAL_TASK_STATES:
                continue
            self._stage_stop(task=task, actor=actor, reason=reason)
            if task.status == ExecutionTaskState.CANCELLED.value:
                cancelled += 1
            else:
                requested += 1
        if mission.status not in {
            MissionState.COMPLETED.value,
            MissionState.FAILED.value,
            MissionState.CANCELLED.value,
            MissionState.ARCHIVED.value,
        }:
            transition_mission(mission, MissionState.CANCELLED)
            mission.metadata_json = {
                **(mission.metadata_json if isinstance(mission.metadata_json, dict) else {}),
                "cancel_reason": reason,
                "cancelled_at": datetime.now(UTC).isoformat(),
            }
            self._audit.append(
                AuditEvent(
                    tenant_id=tenant_id,
                    mission_id=mission_id,
                    category="mission",
                    action="mission_cancelled",
                    actor=actor,
                    details=reason,
                    payload_json={"cancelled_tasks": cancelled, "cancellation_requested_tasks": requested},
                )
            )
        self._session.commit()
        if cancelled:
            RuntimeQueueDispatchService(self._session, self._queue, tenant_id=tenant_id).reconcile_cancelled()
        return {
            "mission_id": str(mission_id),
            "status": mission.status,
            "cancelled_tasks": cancelled,
            "cancellation_requested_tasks": requested,
        }

    def block_completion_failure(
        self,
        *,
        tenant_id: str,
        lease_id: uuid.UUID,
        worker_id: str,
        task_type: str,
        side_effect_class: str,
        reason: str,
    ) -> ExecutionTask:
        """Block a task after a side-effecting handler completed but completion persistence failed."""

        lease = self._get_owned_lease(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
        task = self._get_task_for_lease(lease)
        if task.status != ExecutionTaskState.RUNNING.value:
            raise ValueError("task is not running")

        transition_task(task, ExecutionTaskState.BLOCKED)
        self._transition_lease_to_released(lease)
        lease.heartbeat_at = datetime.now(UTC)
        self._audit.append(
            AuditEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                category="worker",
                action="task_completion_failed_after_side_effect",
                actor=worker_id,
                details=(f"Blocked task {task.id} after completed {task_type} side effect failed completion: {reason}"),
                payload_json={
                    "task_id": str(task.id),
                    "lease_id": str(lease.id),
                    "task_type": task_type,
                    "side_effect_class": side_effect_class,
                    "reason": reason,
                    "handler_completed": True,
                    "requeue_allowed": False,
                },
            )
        )
        self._session.flush()
        self._session.commit()

        result = self._queue.complete_task(tenant_id=tenant_id, task_id=task.id, worker_id=worker_id)
        if not result.ok:
            self._record_terminal_queue_cleanup_failure(
                tenant_id=tenant_id,
                task=task,
                lease=lease,
                worker_id=worker_id,
                queue_operation="complete_task",
                audit_action="completion_failure_queue_complete_cleanup_failed",
                reason=result.reason or "complete rejected",
            )
        return task

    def fail(
        self,
        *,
        tenant_id: str,
        lease_id: uuid.UUID,
        worker_id: str,
        reason: str,
    ) -> ExecutionTask:
        lease = self._get_owned_lease(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
        task = self._get_task_for_lease(lease)
        if task.status not in {
            ExecutionTaskState.CLAIMED.value,
            ExecutionTaskState.RUNNING.value,
            ExecutionTaskState.BLOCKED.value,
        }:
            raise ValueError("task is not fail-eligible")

        transition_task(task, ExecutionTaskState.FAILED)
        task.metadata_json = {
            **(task.metadata_json if isinstance(task.metadata_json, dict) else {}),
            "failure": {
                "code": "HANDLER_FAILED",
                "message": reason,
                "retryable": True,
                "failed_at": datetime.now(UTC).isoformat(),
            },
        }
        EvidenceRepository(self._session).add(
            _failure_evidence_record(task=task, lease=lease, worker_id=worker_id, reason=reason)
        )
        self._transition_lease_to_released(lease)
        lease.heartbeat_at = datetime.now(UTC)
        self._audit.append(
            AuditEvent(
                tenant_id=tenant_id,
                mission_id=task.mission_id,
                category="worker",
                action="task_failed",
                actor=worker_id,
                details=reason,
                payload_json={"task_id": str(task.id), "lease_id": str(lease.id)},
            )
        )
        self._refresh_deliverable_completion_read_model(task=task)
        self._maybe_rollup_mission_status(task=task, worker_id=worker_id)
        self._session.flush()
        self._session.commit()

        result = self._queue.fail_task(
            tenant_id=tenant_id,
            task_id=task.id,
            worker_id=worker_id,
            reason=reason,
        )
        if not result.ok:
            self._record_terminal_queue_cleanup_failure(
                tenant_id=tenant_id,
                task=task,
                lease=lease,
                worker_id=worker_id,
                queue_operation="fail_task",
                audit_action="terminal_queue_fail_cleanup_failed",
                reason=result.reason or "fail rejected",
            )
        return task

    def release(self, *, tenant_id: str, lease_id: uuid.UUID, worker_id: str) -> WorkerLease:
        lease = self._get_owned_lease(tenant_id=tenant_id, lease_id=lease_id, worker_id=worker_id)
        task = self._get_task_for_lease(lease)
        self._assert_current_releasable_claim(tenant_id=tenant_id, lease=lease, task=task)

        self._transition_lease_to_released(lease)
        transition_task(task, ExecutionTaskState.QUEUED)
        if "dependency_deferral" in task.metadata_json:
            metadata = dict(task.metadata_json)
            metadata.pop("worker_lease_id", None)
            task.metadata_json = metadata
        result = self._queue.release_lease(
            tenant_id=tenant_id,
            task_id=lease.task_id,
            worker_id=worker_id,
        )
        if not result.ok:
            self._session.rollback()
            raise ValueError(result.reason or "release rejected")
        lease.heartbeat_at = datetime.now(UTC)
        self._session.flush()
        self._session.commit()
        return lease

    def _reconcile_claimed_terminal_queue_artifact(
        self,
        *,
        tenant_id: str,
        task: ExecutionTask,
        worker_id: str,
        withdrawn: bool = False,
    ) -> None:
        try:
            result = self._queue.complete_task(tenant_id=tenant_id, task_id=task.id, worker_id=worker_id)
            cleanup_ok = result.ok
            reason = result.reason or "complete rejected"
        except Exception as exc:
            cleanup_ok = False
            reason = f"complete_task raised: {exc}"

        action = "terminal_task_queue_claim_reconciled" if cleanup_ok else "terminal_task_queue_claim_cleanup_failed"
        subject = "terminal task"
        if withdrawn:
            subject = "withdrawn delivery for task"
            action = "withdrawn_delivery_removed" if cleanup_ok else "withdrawn_delivery_cleanup_failed"
        if cleanup_ok:
            details = f"Removed stale queue claim for {subject} {task.id}."
            logger.info(
                "terminal_task_queue_claim_reconciled",
                extra={
                    "tenant_id": tenant_id,
                    "task_id": str(task.id),
                    "task_status": task.status,
                    "worker_id": worker_id,
                },
            )
        else:
            details = f"Queue cleanup failed for {subject} {task.id}: {reason}"
            logger.critical(
                "terminal_task_queue_claim_cleanup_failed",
                extra={
                    "tenant_id": tenant_id,
                    "task_id": str(task.id),
                    "task_status": task.status,
                    "worker_id": worker_id,
                    "reason": reason,
                },
            )

        try:
            self._audit.append(
                AuditEvent(
                    tenant_id=tenant_id,
                    mission_id=task.mission_id,
                    category="worker_queue_cleanup",
                    action=action,
                    actor=worker_id,
                    details=details,
                    payload_json={
                        "task_id": str(task.id),
                        "task_status": task.status,
                        "queue_operation": "complete_task",
                        "cleanup_succeeded": cleanup_ok,
                        "reason": None if cleanup_ok else reason,
                        "requeue_allowed": False,
                    },
                )
            )
            self._session.flush()
            self._session.commit()
        except Exception as exc:
            self._session.rollback()
            logger.critical(
                "terminal_task_queue_claim_reconciliation_audit_failed",
                extra={
                    "tenant_id": tenant_id,
                    "task_id": str(task.id),
                    "task_status": task.status,
                    "worker_id": worker_id,
                    "cleanup_succeeded": cleanup_ok,
                    "cleanup_reason": reason,
                    "audit_error": str(exc),
                },
            )

    def _record_terminal_queue_cleanup_failure(
        self,
        *,
        tenant_id: str,
        task: ExecutionTask,
        lease: WorkerLease,
        worker_id: str,
        queue_operation: str,
        audit_action: str,
        reason: str,
    ) -> None:
        logger.critical(
            f"queue_{queue_operation}_after_db_commit_failed",
            extra={
                "tenant_id": tenant_id,
                "task_id": str(task.id),
                "task_status": task.status,
                "lease_id": str(lease.id),
                "lease_status": lease.status,
                "worker_id": worker_id,
                "reason": reason,
            },
        )
        try:
            self._audit.append(
                AuditEvent(
                    tenant_id=tenant_id,
                    mission_id=task.mission_id,
                    category="worker_queue_cleanup",
                    action=audit_action,
                    actor=worker_id,
                    details=(
                        f"Queue {queue_operation} cleanup failed after DB terminal commit for task {task.id}: {reason}"
                    ),
                    payload_json={
                        "task_id": str(task.id),
                        "task_status": task.status,
                        "lease_id": str(lease.id),
                        "lease_status": lease.status,
                        "queue_operation": queue_operation,
                        "reason": reason,
                        "requeue_allowed": False,
                    },
                )
            )
            self._session.flush()
            self._session.commit()
        except Exception as exc:
            self._session.rollback()
            logger.critical(
                "terminal_queue_cleanup_failure_audit_persist_failed",
                extra={
                    "tenant_id": tenant_id,
                    "task_id": str(task.id),
                    "lease_id": str(lease.id),
                    "queue_operation": queue_operation,
                    "queue_reason": reason,
                    "audit_error": str(exc),
                },
            )

    def _assert_current_releasable_claim(
        self,
        *,
        tenant_id: str,
        lease: WorkerLease,
        task: ExecutionTask,
    ) -> None:
        if lease.status not in {WorkerLeaseState.CLAIMED.value, WorkerLeaseState.ACTIVE.value}:
            raise ValueError("lease is not release-eligible")
        if task.tenant_id != tenant_id or lease.tenant_id != tenant_id:
            raise ValueError("task not found for tenant lease")
        if task.status != ExecutionTaskState.CLAIMED.value:
            raise ValueError("task is not claimed")
        if not isinstance(task.metadata_json, dict) or task.metadata_json.get("worker_lease_id") != str(lease.id):
            raise ValueError("lease is not current task claim")

    def _get_owned_lease(self, *, tenant_id: str, lease_id: uuid.UUID, worker_id: str) -> WorkerLease:
        lease = self._leases.get(lease_id)
        if lease is None or lease.tenant_id != tenant_id or lease.holder_identity != worker_id:
            raise ValueError("lease not found for tenant worker")
        return lease

    def _get_task_for_lease(self, lease: WorkerLease) -> ExecutionTask:
        task = self._tasks.get(lease.task_id)
        if task is None:
            raise ValueError("task not found")
        return task

    def _assert_no_active_lease(self, *, tenant_id: str, task_id: uuid.UUID) -> None:
        stmt = select(WorkerLease).where(
            WorkerLease.tenant_id == tenant_id,
            WorkerLease.task_id == task_id,
            WorkerLease.status.in_([WorkerLeaseState.CLAIMED.value, WorkerLeaseState.ACTIVE.value]),
        )
        existing = self._session.scalars(stmt).first()
        if existing is not None:
            raise ValueError("task already has an active lease")

    def _transition_lease_to_released(self, lease: WorkerLease) -> None:
        if lease.status == WorkerLeaseState.RELEASED.value:
            return
        if lease.status == WorkerLeaseState.CLAIMED.value:
            transition_lease(lease, WorkerLeaseState.ACTIVE)
        transition_lease(lease, WorkerLeaseState.RELEASED)

    # --- Outcome Review Bridge helpers (for high-risk GTM pilot coherence) ---

    def _gtm_side_effect_was_real(self, task_output: dict[str, Any]) -> bool:
        nested = task_output.get("output")
        if isinstance(nested, dict) and "real" in nested:
            return bool(nested.get("real"))
        return bool(task_output.get("real"))

    def _is_high_risk_gtm_side_effect(self, task: ExecutionTask, task_output: dict[str, Any] | None) -> bool:
        if not task_output or not isinstance(task_output, dict):
            return False
        action = str(task_output.get("action", "") or "")
        side_effect_class = str(task_output.get("side_effect_class", "") or "")
        if not action.startswith("gtm."):
            return False
        if side_effect_class not in {"external_send", "external_write", "external_publish"}:
            return False
        return self._gtm_side_effect_was_real(task_output)

    def _create_draft_outcome_review(
        self,
        *,
        task: ExecutionTask,
        task_output: dict[str, Any],
        evidence_ids: list[str],
    ) -> None:
        """Create a draft OutcomeReview for high-risk GTM side-effect completion.

        Populates from task metadata (side_effect_authorization from PR9 launch) and
        the just-collected evidence. Idempotent-ish: skips if recent draft exists for mission.
        """
        try:
            repo = OutcomeReviewRepository(self._session)
            existing = repo.list_for_mission(mission_id=task.mission_id, tenant_id=task.tenant_id)
            for r in existing:
                if r.review_status in ("draft", "in_review"):
                    return  # already has active review

            metadata = task.metadata_json or {}
            tool_inv = metadata.get("tool_invocation", {}) or {}
            auth = (metadata.get("execution_constraints") or {}).get("side_effect_authorization", {}) or {}
            approved_by = auth.get("approved_by") or "system"
            reason = auth.get("reason") or "High-risk GTM side effect completed"

            action_name = tool_inv.get("action") or task_output.get("action", "gtm.unknown")

            review = OutcomeReview(
                tenant_id=task.tenant_id,
                mission_id=task.mission_id,
                task_graph_reference={"execution_task_id": str(task.id), "action": action_name},
                reviewed_success_criteria=[
                    {
                        "criteria": "high-risk GTM action completed with evidence and guardian approval",
                        "action": action_name,
                    }
                ],
                evidence_references=[{"evidence_id": eid} for eid in evidence_ids],
                review_status="draft",
                review_decision="inconclusive",
                reviewer_type="system",
                reviewer_source=approved_by,
                review_summary=f"Auto-generated draft from completion of high-risk GTM action {action_name}. Reason: {reason}",
                structured_findings=[],
                confidence=None,
                trust_signal={
                    "source": "worker_runtime_completion_bridge",
                    "side_effect_authorization": auth,
                },
                unresolved_gaps=[],
                recommended_next_actions=[{"action": "human_review", "reason": "high-risk external side effect"}],
                human_approval_required=True,
                human_approval_status="pending",
            )
            repo.add(review)
        except Exception:
            # Best effort bridge; do not fail completion. Logged via audit elsewhere if needed.
            pass
