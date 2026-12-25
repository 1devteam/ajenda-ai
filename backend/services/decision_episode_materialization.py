"""Authority for reconstructing learning episodes from durable owner artifacts.

Decision identity, decision semantics, execution identity, outcome identity, and
learning identity remain separate authorities.  This service only connects them
through tenant-scoped durable provenance; request callers cannot author history.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from backend.domain.evidence import EvidenceRecord
from backend.domain.execution_task import ExecutionTask
from backend.services.ontology.decision_feedback import (
    DecisionEpisodeReference,
    DecisionExecutionObservation,
    DecisionFeedbackResult,
    ExecutionFidelity,
    evaluate_decision_feedback,
)
from backend.services.ontology.decision_snapshot_builder import build_decision_snapshot_from_recommendation
from backend.services.ontology.evidence_lineage import EvidenceLineage, EvidenceLineageResolution, EvidenceOriginType
from backend.services.ontology.outcome import OutcomeEvaluation
from backend.services.tools.evidence_bridge import require_canonical_tool_action_evidence
from backend.services.tools.schemas import ActionResult, DecisionRecommendInput, EvidenceFact, SideEffectClass

RECOMMENDATION_ACTION = "decision.recommend_next_action"
OUTCOME_ACTION = "analysis.evaluate_outcome"
MATERIALIZATION_ACTION = "analysis.materialize_decision_learning_signal"
_IDENTITY_NAMESPACE = uuid.NAMESPACE_URL


class DecisionEpisodeMaterializationRequest(BaseModel):
    """Artifact references accepted from a caller; no semantic assertions."""

    model_config = ConfigDict(extra="forbid")

    recommendation_evidence_id: uuid.UUID
    outcome_evaluation_evidence_id: uuid.UUID
    execution_evidence_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)


class DecisionEpisodeInspectionTrace(BaseModel):
    """Immutable inventory of repository records read during materialization."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    recommendation_evidence_id: str
    recommendation_execution_task_id: str
    supporting_evidence_ids: tuple[str, ...] = ()
    outcome_evaluation_evidence_id: str
    execution_evidence_ids: tuple[str, ...] = ()
    outcome_observation_evidence_ids: tuple[str, ...] = ()

    def resource_references(self) -> list[str]:
        """Return deterministic, typed, de-duplicated inspection references."""

        evidence_ids = sorted(
            {
                self.recommendation_evidence_id,
                *self.supporting_evidence_ids,
                self.outcome_evaluation_evidence_id,
                *self.execution_evidence_ids,
                *self.outcome_observation_evidence_ids,
            }
        )
        return [
            *(f"evidence:{evidence_id}" for evidence_id in evidence_ids),
            f"execution_task:{self.recommendation_execution_task_id}",
        ]


class DecisionEpisodeMaterializationResult(BaseModel):
    """The canonical feedback result and the durable artifacts that establish it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    episode_reference: DecisionEpisodeReference
    inspection_trace: DecisionEpisodeInspectionTrace
    feedback: DecisionFeedbackResult


class EvidenceReader(Protocol):
    def get_for_tenant(self, *, evidence_id: uuid.UUID, tenant_id: str) -> EvidenceRecord | None: ...


class TaskReader(Protocol):
    def get_for_tenant(self, *, task_id: uuid.UUID, tenant_id: str) -> ExecutionTask | None: ...


def _stable_identity(kind: str, *parts: str) -> str:
    canonical = ":".join(("ajenda", "decision-episode", "v1", kind, *parts))
    return f"{kind}_{uuid.uuid5(_IDENTITY_NAMESPACE, canonical).hex}"


def decision_id_for_recommendation(*, tenant_id: str, evidence_id: uuid.UUID) -> str:
    """Derive decision identity solely from the tenant-owned recommendation event."""

    return _stable_identity("dec", tenant_id, str(evidence_id), RECOMMENDATION_ACTION)


def _artifact_action(record: EvidenceRecord) -> str | None:
    action = record.provenance_metadata.get("action_name")
    reference = record.materialization_reference or {}
    materialized_action = reference.get("action")
    if action is not None and materialized_action is not None and action != materialized_action:
        raise ValueError("durable evidence action provenance is contradictory")
    resolved = action or materialized_action
    return resolved if isinstance(resolved, str) and resolved else None


def _parse_event_time(record: EvidenceRecord, field: str) -> datetime | None:
    raw = record.structured_payload.get(field)
    if raw is None:
        raw = record.provenance_metadata.get(field)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"durable {field} must be an ISO-8601 string")
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"durable {field} must include a timezone")
    return parsed


class DecisionEpisodeMaterializationService:
    """Sole owner of durable decision-to-learning-episode reconstruction."""

    def __init__(self, *, session: Session, evidence: EvidenceReader, tasks: TaskReader) -> None:
        self._session = session
        self._evidence = evidence
        self._tasks = tasks

    def materialize(
        self,
        *,
        tenant_id: str,
        request: DecisionEpisodeMaterializationRequest,
    ) -> DecisionEpisodeMaterializationResult:
        recommendation = self._required_evidence(
            tenant_id=tenant_id,
            evidence_id=request.recommendation_evidence_id,
            role="recommendation",
        )
        artifact_action = _artifact_action(recommendation)
        composed = artifact_action == "knowledge.inform_decision"
        if artifact_action != RECOMMENDATION_ACTION and not composed:
            raise ValueError(f"durable artifact does not represent {RECOMMENDATION_ACTION}")
        expected_task_action = "knowledge.inform_decision" if composed else RECOMMENDATION_ACTION
        if recommendation.provenance_metadata.get("evidence_role") != "decision_recommendation_result":
            raise ValueError("recommendation artifact has the wrong durable evidence role")
        require_canonical_tool_action_evidence(
            session=self._session,
            record=recommendation,
            expected_action=expected_task_action,
            expected_role="decision_recommendation_result",
        )
        if composed and (
            recommendation.provenance_metadata.get("composed_action") != RECOMMENDATION_ACTION
            or recommendation.provenance_metadata.get("composition_schema_version") != 1
        ):
            raise ValueError("Knowledge recommendation does not prove canonical Decision composition")
        if recommendation.execution_task_id is None:
            raise ValueError("recommendation artifact requires execution-task provenance")

        recommendation_task = self._tasks.get_for_tenant(
            task_id=recommendation.execution_task_id,
            tenant_id=tenant_id,
        )
        if recommendation_task is None:
            raise ValueError("decision episode artifact is inaccessible")
        if recommendation_task.mission_id != recommendation.mission_id:
            raise ValueError("recommendation task and evidence mission provenance disagree")
        invocation = recommendation_task.metadata_json.get("tool_invocation")
        if not isinstance(invocation, dict) or invocation.get("action") != expected_task_action:
            raise ValueError("recommendation task does not prove the expected decision action")
        raw_input = invocation.get("input")
        if not isinstance(raw_input, dict):
            raise ValueError("recommendation task does not contain durable structured input")
        if composed:
            from backend.services.tools.knowledge_actions import KnowledgeInformedDecisionSupportInput

            owner_input = KnowledgeInformedDecisionSupportInput.model_validate(raw_input)
            raw_decision_input = recommendation.structured_payload.get("decision_input")
            raw_scoring_input = recommendation.structured_payload.get("scoring_decision_input")
            recommendation_output = recommendation.structured_payload.get("decision_result")
            if (
                not isinstance(raw_decision_input, dict)
                or not isinstance(raw_scoring_input, dict)
                or not isinstance(recommendation_output, dict)
            ):
                raise ValueError("Knowledge recommendation lacks scoring/materialization Decision input/output")
            recommendation_input = DecisionRecommendInput.model_validate(raw_decision_input)
            scoring_input = DecisionRecommendInput.model_validate(raw_scoring_input)
            self._validate_composed_decision_input(owner_input.decision, scoring_input)
            self._validate_materialization_decision_input(scoring_input, recommendation_input)
        else:
            recommendation_input = DecisionRecommendInput.model_validate(raw_input)
            recommendation_output = recommendation.structured_payload
        decided_at = _parse_event_time(recommendation, "decided_at")
        if decided_at is None and composed:
            raw_decided_at = recommendation_output.get("decided_at")
            if isinstance(raw_decided_at, str):
                decided_at = datetime.fromisoformat(raw_decided_at.replace("Z", "+00:00"))
                if decided_at.tzinfo is None or decided_at.utcoffset() is None:
                    raise ValueError("durable decided_at must include a timezone")
        if decided_at is None:
            raise ValueError("recommendation artifact does not establish decision chronology")

        raw_supporting_ids = recommendation_output.get("supporting_evidence_ids", [])
        if not isinstance(raw_supporting_ids, list) or not all(isinstance(item, str) for item in raw_supporting_ids):
            raise ValueError("recommendation supporting evidence identities must be a list of UUID strings")
        supporting_ids = sorted({self._uuid(item) for item in raw_supporting_ids}, key=str)
        supporting = [
            self._required_evidence(tenant_id=tenant_id, evidence_id=evidence_id, role="supporting")
            for evidence_id in supporting_ids
        ]
        for record in supporting:
            matching_facts = [
                fact
                for fact in recommendation_input.evidence
                if fact.evidence_id == str(record.id) or str(record.id) in fact.durable_source_evidence_ids
            ]
            if not matching_facts:
                raise ValueError("durable supporting evidence was not part of the recommendation input")
            historical_knowledge_source = composed and any(
                str(record.id) in fact.durable_source_evidence_ids
                and fact.lineage is not None
                and fact.lineage.origin_type == EvidenceOriginType.DERIVED_FACT
                for fact in matching_facts
            )
            if historical_knowledge_source and (
                _artifact_action(record) != MATERIALIZATION_ACTION
                or record.provenance_metadata.get("evidence_role") != "decision_learning_signal"
            ):
                raise ValueError("Knowledge ancestry is not a durable Decision learning signal")
            if historical_knowledge_source:
                require_canonical_tool_action_evidence(
                    session=self._session,
                    record=record,
                    expected_action=MATERIALIZATION_ACTION,
                    expected_role="decision_learning_signal",
                )
            if not historical_knowledge_source and record.mission_id != recommendation.mission_id:
                raise ValueError("supporting evidence mission provenance disagrees with the recommendation")
            durable_lineage = record.provenance_metadata.get("evidence_lineage")
            for fact in matching_facts:
                if (
                    not historical_knowledge_source
                    and fact.evidence_id == str(record.id)
                    and fact.lineage is not None
                    and durable_lineage is not None
                    and (fact.lineage.model_dump(mode="json") != durable_lineage)
                ):
                    raise ValueError("recommendation input lineage contradicts durable supporting evidence")
        decision_id = decision_id_for_recommendation(
            tenant_id=tenant_id,
            evidence_id=request.recommendation_evidence_id,
        )
        recommendation_result = ActionResult(
            action=RECOMMENDATION_ACTION,
            provider=str(recommendation.provenance_metadata.get("tool_provider") or "ajenda_decision"),
            side_effect_class=SideEffectClass.NONE,
            output=recommendation_output,
            summary=recommendation.summary,
            confidence=recommendation.confidence,
        )
        snapshot = build_decision_snapshot_from_recommendation(
            decision_id=decision_id,
            tenant_id=tenant_id,
            recommendation_input=recommendation_input,
            recommendation_result=recommendation_result,
            evidence_records=[recommendation, *supporting],
            decided_at=decided_at,
        )

        outcome_record = self._required_evidence(
            tenant_id=tenant_id,
            evidence_id=request.outcome_evaluation_evidence_id,
            role="outcome",
        )
        self._require_action(outcome_record, OUTCOME_ACTION)
        require_canonical_tool_action_evidence(
            session=self._session,
            record=outcome_record,
            expected_action=OUTCOME_ACTION,
            expected_role=None,
        )
        self._require_same_mission(recommendation, [outcome_record], "outcome evidence")
        outcome = OutcomeEvaluation.model_validate(outcome_record.structured_payload)
        if outcome.evaluated_at < decided_at:
            raise ValueError("outcome evaluation cannot precede the durable decision event")
        if outcome.observed_at is not None and outcome.observed_at < decided_at:
            raise ValueError("outcome observation cannot precede the durable decision event")

        execution_ids_to_resolve = sorted(set(request.execution_evidence_ids), key=str)
        execution_records = [
            self._required_evidence(tenant_id=tenant_id, evidence_id=evidence_id, role="execution")
            for evidence_id in execution_ids_to_resolve
        ]
        self._require_same_mission(recommendation, execution_records, "execution evidence")
        for record in execution_records:
            executed_action = _artifact_action(record)
            if executed_action is None:
                raise ValueError("execution artifact does not establish an action owner")
            require_canonical_tool_action_evidence(
                session=self._session,
                record=record,
                expected_action=executed_action,
                expected_role=None,
            )
        execution = self._execution_observation(snapshot.intervention_key, execution_records)
        if (
            execution.executed_at is not None
            and outcome.observed_at is not None
            and outcome.observed_at < execution.executed_at
        ):
            raise ValueError("outcome observation cannot precede proven execution")

        execution_ids = tuple(sorted(str(item.id) for item in execution_records))
        if outcome.observation_timing.source_observed_at is not None:
            decision_subjects = {(item.object_type.value, item.object_id) for item in snapshot.subject_refs}
            outcome_subjects = {(item.object_type.value, item.object_id) for item in outcome.subject_refs}
            if not decision_subjects or decision_subjects != outcome_subjects:
                raise ValueError("source-verified outcome subjects must exactly match the durable decision")
            if snapshot.goal_id is None or snapshot.goal_id != outcome.goal_id:
                raise ValueError("source-verified outcome goal must match the durable decision")
            decision_goal = snapshot.goal_semantic_signature
            outcome_goal = outcome.goal_semantic_signature
            if decision_goal and outcome_goal and decision_goal.objective_key != outcome_goal.objective_key:
                raise ValueError("outcome objective contradicts durable decision semantics")
            # The current supported intervention proof is the internal record
            # writer's actual output, not a caller-supplied action label.
            executed_subjects = set()
            for record in execution_records:
                data = record.structured_payload.get("record")
                if _artifact_action(record) != "record.write" or not isinstance(data, dict):
                    raise ValueError("source-verified outcome lacks a supported execution subject contract")
                subject = data.get("subject_id")
                if not isinstance(subject, str):
                    raise ValueError("execution artifact lacks subject identity")
                matching = {pair for pair in decision_subjects if pair[1] == subject}
                if len(matching) != 1:
                    raise ValueError("execution subject contradicts durable decision")
                executed_subjects.update(matching)
            if executed_subjects != decision_subjects:
                raise ValueError("execution evidence does not cover the decision subjects")
        observations = self._resolve_outcome_observations(
            tenant_id=tenant_id,
            recommendation=recommendation,
            outcome_record=outcome_record,
            outcome=outcome,
            execution=execution,
            execution_ids=execution_ids,
        )
        episode_id = _stable_identity(
            "dep",
            tenant_id,
            str(recommendation.id),
            str(outcome_record.id),
            *execution_ids,
        )
        reference = DecisionEpisodeReference(
            episode_id=episode_id,
            decision_id=decision_id,
            recommendation_evidence_id=str(recommendation.id),
            mission_id=str(recommendation.mission_id),
            recommendation_execution_task_id=str(recommendation.execution_task_id),
            outcome_evaluation_evidence_id=str(outcome_record.id),
            execution_evidence_ids=execution_ids,
        )
        feedback = evaluate_decision_feedback(
            snapshot=snapshot,
            execution=execution,
            outcome=outcome,
            feedback_id=_stable_identity("dfb", episode_id),
            signal_id=_stable_identity("sig", episode_id),
            episode_reference=reference,
            evaluated_at=outcome.evaluated_at,
            outcome_observation_lineages=observations,
        )
        inspection_trace = DecisionEpisodeInspectionTrace(
            recommendation_evidence_id=str(recommendation.id),
            recommendation_execution_task_id=str(recommendation.execution_task_id),
            supporting_evidence_ids=tuple(sorted({str(record.id) for record in supporting})),
            outcome_evaluation_evidence_id=str(outcome_record.id),
            execution_evidence_ids=execution_ids,
            outcome_observation_evidence_ids=tuple(item.artifact_evidence_id for item in observations),
        )
        return DecisionEpisodeMaterializationResult(
            episode_reference=reference,
            inspection_trace=inspection_trace,
            feedback=feedback,
        )

    def _resolve_outcome_observations(
        self,
        *,
        tenant_id: str,
        recommendation: EvidenceRecord,
        outcome_record: EvidenceRecord,
        outcome: OutcomeEvaluation,
        execution: DecisionExecutionObservation,
        execution_ids: tuple[str, ...],
    ) -> tuple[EvidenceLineage, ...]:
        """Bind outcome source claims to canonical records, not caller IDs.

        The supported source contract is one record.read measurement per
        subject and metric: subject_type, subject_id, metric, observed_value,
        observed_at. Unknown source shapes cannot earn source-verified
        learning. The source store is not a guarantee of external truth.
        """
        attributed = outcome.attribution_evidence
        if attributed is not None and (
            set(attributed.execution_evidence_ids) != set(execution_ids)
            or attributed.executed_at != execution.executed_at
        ):
            raise ValueError("outcome attribution contradicts durable execution evidence")
        subject_pairs = {(item.object_type.value, item.object_id) for item in outcome.subject_refs}
        expected = {
            (kind, identity, delta.metric): delta.after
            for kind, identity in subject_pairs
            for delta in outcome.kpi_deltas
            if delta.after is not None
        }
        if len({delta.metric for delta in outcome.kpi_deltas}) != len(outcome.kpi_deltas):
            raise ValueError("outcome measurement metric identity is ambiguous")
        seen: dict[tuple[str, str, str], EvidenceLineage] = {}
        for raw in sorted(set(outcome.supporting_evidence_ids) - set(execution_ids)):
            record = self._required_evidence(
                tenant_id=tenant_id, evidence_id=self._uuid(raw), role="outcome observation"
            )
            self._require_same_mission(recommendation, [record], "outcome observation")
            require_canonical_tool_action_evidence(
                session=self._session, record=record, expected_action="record.read", expected_role=None
            )
            lineage = EvidenceLineage.model_validate(record.provenance_metadata.get("evidence_lineage"))
            payload = record.structured_payload
            data = payload.get("record")
            if (
                lineage.origin_type != EvidenceOriginType.SOURCE_OBSERVATION
                or lineage.resolution != EvidenceLineageResolution.KNOWN
                or lineage.artifact_evidence_id != str(record.id)
                or lineage.source_identity is None
                or payload.get("found") is not True
                or not isinstance(data, dict)
            ):
                raise ValueError("outcome observation lacks canonical source identity")
            key = (data.get("subject_type"), data.get("subject_id"), data.get("metric"))
            value = data.get("observed_value")
            observed = data.get("observed_at")
            if not all(isinstance(part, str) for part in key):
                raise ValueError("outcome observation lacks typed subject or metric")
            if (
                key not in expected
                or key in seen
                or type(value) not in (int, float)
                or value != expected[key]
                or not isinstance(observed, str)
            ):
                raise ValueError("outcome observation contradicts subject or measured value")
            observed_at = datetime.fromisoformat(observed.replace("Z", "+00:00"))
            if (
                observed_at.tzinfo is None
                or observed_at != outcome.observed_at
                or execution.executed_at is None
                or observed_at < execution.executed_at
                or observed_at > record.created_at
                or record.created_at > outcome_record.created_at
            ):
                raise ValueError("outcome observation contradicts durable chronology")
            seen[key] = lineage
        if outcome.observation_timing.source_observed_at is not None:
            if len(subject_pairs) != 1:
                raise ValueError("source-verified aggregate outcome needs an explicit aggregation proof contract")
            if not expected or set(seen) != set(expected):
                raise ValueError("source-verified outcome requires complete durable measurement evidence")
        return tuple(sorted(seen.values(), key=lambda item: item.artifact_evidence_id))

    @staticmethod
    def _validate_composed_decision_input(
        owner_input: DecisionRecommendInput,
        composed_input: DecisionRecommendInput,
    ) -> None:
        """Prove Knowledge only appended derived facts and composition context."""

        owner_dump = owner_input.model_dump(mode="json", exclude={"evidence", "context"})
        composed_dump = composed_input.model_dump(mode="json", exclude={"evidence", "context"})
        if owner_dump != composed_dump:
            raise ValueError("Knowledge composition changed Decision-owned semantics")
        owner_facts = [item.model_dump(mode="json") for item in owner_input.evidence]
        composed_facts = [item.model_dump(mode="json") for item in composed_input.evidence]
        if composed_facts[: len(owner_facts)] != owner_facts:
            raise ValueError("Knowledge composition changed caller-provided Decision evidence")
        derived = composed_input.evidence[len(owner_facts) :]
        if any(
            fact.lineage is None
            or fact.lineage.origin_type != EvidenceOriginType.DERIVED_FACT
            or not fact.durable_source_evidence_ids
            for fact in derived
        ):
            raise ValueError("Knowledge composition appended non-derived Decision evidence")
        expected_context = {
            key: value for key, value in composed_input.context.items() if key != "knowledge_decision_support"
        }
        if expected_context != owner_input.context:
            raise ValueError("Knowledge composition changed caller-provided Decision context")

    @staticmethod
    def _validate_materialization_decision_input(
        scoring_input: DecisionRecommendInput,
        materialization_input: DecisionRecommendInput,
    ) -> None:
        """Prove durable-ID normalization preserved the scored derived semantics."""

        scoring_owner = scoring_input.model_dump(mode="json", exclude={"evidence"})
        materialization_owner = materialization_input.model_dump(mode="json", exclude={"evidence"})
        if scoring_owner != materialization_owner:
            raise ValueError("Knowledge materialization changed canonical Decision input semantics")

        ordinary_scoring = [fact for fact in scoring_input.evidence if not fact.durable_source_evidence_ids]
        ordinary_materialized = [
            fact for fact in materialization_input.evidence if not fact.durable_source_evidence_ids
        ]
        if ordinary_scoring != ordinary_materialized:
            raise ValueError("Knowledge materialization changed caller-provided Decision evidence")

        def semantic_payload(fact: object) -> str:
            parsed = EvidenceFact.model_validate(fact)
            return json.dumps(
                parsed.model_dump(
                    mode="json",
                    exclude={"evidence_id", "lineage", "durable_source_evidence_ids"},
                ),
                sort_keys=True,
                separators=(",", ":"),
            )

        expected = sorted(
            (
                source_id,
                semantic_payload(fact),
            )
            for fact in scoring_input.evidence
            for source_id in fact.durable_source_evidence_ids
        )
        actual = sorted(
            (
                fact.evidence_id,
                semantic_payload(fact),
            )
            for fact in materialization_input.evidence
            if fact.durable_source_evidence_ids
        )
        if expected != actual or any(
            fact.durable_source_evidence_ids != [fact.evidence_id]
            for fact in materialization_input.evidence
            if fact.durable_source_evidence_ids
        ):
            raise ValueError("Knowledge materialization evidence ancestry disagrees with scored support")

    def _required_evidence(self, *, tenant_id: str, evidence_id: uuid.UUID, role: str) -> EvidenceRecord:
        record = self._evidence.get_for_tenant(evidence_id=evidence_id, tenant_id=tenant_id)
        if record is None:
            raise ValueError(f"decision episode {role} artifact is inaccessible")
        return record

    @staticmethod
    def _require_action(record: EvidenceRecord, expected: str) -> None:
        if _artifact_action(record) != expected:
            raise ValueError(f"durable artifact does not represent {expected}")

    @staticmethod
    def _require_same_mission(anchor: EvidenceRecord, records: list[EvidenceRecord], label: str) -> None:
        if any(record.mission_id != anchor.mission_id for record in records):
            raise ValueError(f"{label} mission provenance disagrees with the recommendation")

    @staticmethod
    def _uuid(value: object) -> uuid.UUID:
        try:
            return uuid.UUID(str(value))
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("supporting evidence identity must be a durable UUID") from exc

    @staticmethod
    def _execution_observation(
        intervention_key: str | None,
        records: list[EvidenceRecord],
    ) -> DecisionExecutionObservation:
        if not records:
            return DecisionExecutionObservation(fidelity=ExecutionFidelity.EXECUTION_UNKNOWN)
        actions = {_artifact_action(record) for record in records}
        if None in actions or len(actions) != 1:
            raise ValueError("execution artifacts must establish one unambiguous executed action")
        executed_action = next(iter(actions))
        if executed_action in {RECOMMENDATION_ACTION, OUTCOME_ACTION, MATERIALIZATION_ACTION}:
            raise ValueError("semantic analysis artifacts cannot stand in for execution evidence")
        times = [_parse_event_time(record, "executed_at") for record in records]
        known_times = {item for item in times if item is not None}
        if len(known_times) > 1:
            raise ValueError("execution artifacts contain contradictory execution chronology")
        fidelity = (
            ExecutionFidelity.EXECUTED_AS_RECOMMENDED
            if intervention_key is not None and executed_action == intervention_key
            else ExecutionFidelity.EXECUTED_WITH_MATERIAL_VARIATION
        )
        return DecisionExecutionObservation(
            fidelity=fidelity,
            executed_action_ref=executed_action,
            execution_evidence_ids=sorted(str(record.id) for record in records),
            execution_event_ids=sorted(str(record.execution_task_id) for record in records if record.execution_task_id),
            executed_at=next(iter(known_times), None),
            material_variations=([] if fidelity == ExecutionFidelity.EXECUTED_AS_RECOMMENDED else ["action_mismatch"]),
        )
