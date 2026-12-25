from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest

from backend.domain.evidence import EvidenceRecord
from backend.services.durable_experience_consolidation import (
    DurableExperienceConsolidationService,
    DurableLearningHistoryError,
)
from backend.services.knowledge.knowledge_ledger import KnowledgeLedgerWriteResult, KnowledgeLedgerWriteStatus
from backend.services.ontology.commercial_state import GoalSemanticSignature
from backend.services.ontology.decision_feedback import DecisionEpisodeReference
from backend.services.ontology.evidence_lineage import (
    EvidenceLineage,
    EvidenceLineageResolution,
    EvidenceOriginType,
    EvidenceSourceIdentity,
)
from backend.services.ontology.observation_attribution import ObservationVerificationBasis
from backend.services.ontology.types import BusinessObjectSemanticSignature, BusinessObjectType
from backend.services.tools.evidence_bridge import CanonicalToolEvidenceError
from tests.unit.ontology.test_experience_intelligence import signal


class History:
    def __init__(self, records: list[EvidenceRecord]) -> None:
        self.records = records
        self.tenants: list[str] = []

    def list_candidates_for_tenant(self, *, tenant_id: str) -> list[EvidenceRecord]:
        self.tenants.append(tenant_id)
        return self.records


@pytest.fixture(autouse=True)
def _canonical_runtime_projection(monkeypatch):
    validator = Mock()
    monkeypatch.setattr(
        "backend.services.durable_experience_consolidation.require_canonical_tool_action_evidence",
        validator,
    )
    return validator


def canonical_signal(index: int, *, evaluated_at: datetime | None = None, episode_id: str | None = None):
    base = signal(index)
    observation_id = f"observation-{index}"
    return base.model_copy(
        update={
            "episode_reference": DecisionEpisodeReference(
                episode_id=episode_id or f"episode-{index}",
                decision_id=base.decision_id,
                recommendation_evidence_id=f"recommendation-{index}",
                mission_id=str(uuid4()),
                recommendation_execution_task_id=str(uuid4()),
                outcome_evaluation_evidence_id=f"outcome-{index}",
                execution_evidence_ids=(f"execution-{index}",),
            ),
            "supporting_evidence_ids": [*base.supporting_evidence_ids, observation_id],
            "outcome_observation_lineages": (
                EvidenceLineage(
                    artifact_evidence_id=observation_id,
                    origin_type=EvidenceOriginType.SOURCE_OBSERVATION,
                    resolution=EvidenceLineageResolution.KNOWN,
                    source_identity=EvidenceSourceIdentity(
                        source_system="fixture", source_record_id=f"measurement-{index}"
                    ),
                ),
            ),
            "subject_semantic_signatures": (
                BusinessObjectSemanticSignature(object_type=BusinessObjectType.OPPORTUNITY),
            ),
            "goal_semantic_signature": GoalSemanticSignature(objective_key="increase_conversion"),
            "intervention_key": "sales.schedule_discovery",
            "observation_verification_basis": ObservationVerificationBasis.SOURCE_SUPPLIED_UNDER_CONTRACT,
            "evaluated_at": evaluated_at or base.evaluated_at,
        }
    )


def record(index: int, payload: object, *, created_at: datetime | None = None) -> EvidenceRecord:
    return EvidenceRecord(
        id=uuid4(),
        tenant_id="tenant-A",
        mission_id=uuid4(),
        evidence_type="execution_trace",
        evidence_source="decision_episode_materialization",
        summary="learning",
        structured_payload=payload,
        provenance_metadata={
            "action_name": "analysis.materialize_decision_learning_signal",
            "evidence_role": "decision_learning_signal",
        },
        materialization_reference={"action": "analysis.materialize_decision_learning_signal"},
        created_at=created_at or datetime(2026, 2, index, tzinfo=UTC),
    )


def ledger_write(*_: object, **__: object) -> KnowledgeLedgerWriteResult:
    return KnowledgeLedgerWriteResult(
        status=KnowledgeLedgerWriteStatus.RECORDED,
        qualification_id="qualification",
        proposition_key="proposition",
        qualification_record_id=uuid4(),
        persistence_committed=False,
    )


def test_consolidates_owner_signals_in_evaluated_chronology_through_existing_authorities(
    monkeypatch, _canonical_runtime_projection
) -> None:
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    signals = [canonical_signal(i, evaluated_at=base_time + timedelta(hours=i)) for i in (1, 2, 3)]
    records = [
        record(1, signals[0].model_dump(mode="json"), created_at=base_time + timedelta(hours=13)),
        record(2, signals[1].model_dump(mode="json"), created_at=base_time + timedelta(hours=11)),
        record(3, signals[2].model_dump(mode="json"), created_at=base_time + timedelta(hours=12)),
    ]
    writer = Mock(side_effect=ledger_write)
    monkeypatch.setattr("backend.services.durable_experience_consolidation.record_knowledge_qualification", writer)
    history = History(records)

    result = DurableExperienceConsolidationService(history=history).consolidate(Mock(), tenant_id="tenant-A")

    assert history.tenants == ["tenant-A"]
    candidate = result.experience.pattern_candidates[0]
    assert candidate.recurrence.independent_support_count == 3
    assert candidate.earliest_evaluated_at == signals[0].evaluated_at
    assert candidate.latest_evaluated_at == signals[2].evaluated_at
    assert result.qualifications[0].qualification.status.value == "qualified"
    assert _canonical_runtime_projection.call_count == 3
    assert all(
        call.kwargs["expected_action"] == "analysis.materialize_decision_learning_signal"
        and call.kwargs["expected_role"] == "decision_learning_signal"
        for call in _canonical_runtime_projection.call_args_list
    )
    writer.assert_called_once()


def test_duplicate_authoritative_episode_does_not_multiply_recurrence(monkeypatch) -> None:
    first = canonical_signal(1, episode_id="same-episode")
    duplicate = record(2, first.model_dump(mode="json"))
    monkeypatch.setattr("backend.services.durable_experience_consolidation.record_knowledge_qualification", Mock())
    original = record(1, first.model_dump(mode="json"))
    result = DurableExperienceConsolidationService(history=History([original, duplicate])).consolidate(
        Mock(), tenant_id="tenant-A"
    )
    assert result.experience.pattern_candidates == ()
    assert len(result.duplicate_evidence_record_ids) == 1
    assert result.duplicate_evidence_record_ids[0] in {str(original.id), str(duplicate.id)}


def test_malformed_canonical_history_fails_closed_before_ledger_write(monkeypatch) -> None:
    writer = Mock()
    monkeypatch.setattr("backend.services.durable_experience_consolidation.record_knowledge_qualification", writer)
    malformed = record(1, {"signal_id": "not-a-valid-signal"})
    with pytest.raises(DurableLearningHistoryError, match=str(malformed.id)):
        DurableExperienceConsolidationService(history=History([malformed])).consolidate(Mock(), tenant_id="tenant-A")
    writer.assert_not_called()


def test_reader_cannot_return_foreign_tenant_history(monkeypatch) -> None:
    writer = Mock()
    monkeypatch.setattr("backend.services.durable_experience_consolidation.record_knowledge_qualification", writer)
    foreign = record(1, canonical_signal(1).model_dump(mode="json"))
    foreign.tenant_id = "tenant-B"
    with pytest.raises(DurableLearningHistoryError, match="foreign-tenant"):
        DurableExperienceConsolidationService(history=History([foreign])).consolidate(Mock(), tenant_id="tenant-A")
    writer.assert_not_called()


def test_legacy_signal_is_visible_but_not_upgraded(monkeypatch) -> None:
    legacy = canonical_signal(1).model_copy(update={"episode_reference": None, "outcome_observation_lineages": ()})
    monkeypatch.setattr("backend.services.durable_experience_consolidation.record_knowledge_qualification", Mock())
    result = DurableExperienceConsolidationService(
        history=History([record(1, legacy.model_dump(mode="json"))])
    ).consolidate(Mock(), tenant_id="tenant-A")
    assert result.legacy_signal_ids == (legacy.signal_id,)
    assert result.authoritative_episode_ids == ()
    assert result.experience.signatures[0].episode_id == f"legacy:{legacy.signal_id}"


def test_declarative_learning_signal_cannot_reach_experience_or_knowledge(
    monkeypatch, _canonical_runtime_projection
) -> None:
    writer = Mock()
    experience = Mock()
    qualification = Mock()
    monkeypatch.setattr("backend.services.durable_experience_consolidation.evaluate_experience_set", experience)
    monkeypatch.setattr("backend.services.durable_experience_consolidation.qualify_pattern_knowledge", qualification)
    monkeypatch.setattr("backend.services.durable_experience_consolidation.record_knowledge_qualification", writer)
    forged = record(1, canonical_signal(1).model_dump(mode="json"))
    _canonical_runtime_projection.side_effect = CanonicalToolEvidenceError("not a bridge projection")

    with pytest.raises(DurableLearningHistoryError, match=str(forged.id)):
        DurableExperienceConsolidationService(history=History([forged])).consolidate(Mock(), tenant_id="tenant-A")

    experience.assert_not_called()
    qualification.assert_not_called()
    writer.assert_not_called()


def test_pre_correction_episodes_without_outcome_proof_never_qualify(monkeypatch):
    writer = Mock(side_effect=ledger_write)
    monkeypatch.setattr("backend.services.durable_experience_consolidation.record_knowledge_qualification", writer)
    old = [canonical_signal(i).model_copy(update={"outcome_observation_lineages": ()}) for i in (1, 2, 3)]
    result = DurableExperienceConsolidationService(
        history=History([record(i, value.model_dump(mode="json")) for i, value in enumerate(old, 1)])
    ).consolidate(Mock(), tenant_id="tenant-A")
    assert len(result.authoritative_episode_ids) == 3
    assert all(q.qualification.status.value != "qualified" for q in result.qualifications)
    assert all(c.recurrence.independent_support_count == 0 for c in result.experience.pattern_candidates)


def test_different_artifacts_from_same_measurement_source_are_dependent(monkeypatch):
    writer = Mock(side_effect=ledger_write)
    monkeypatch.setattr("backend.services.durable_experience_consolidation.record_knowledge_qualification", writer)
    first = canonical_signal(1)
    second = canonical_signal(2)
    shared = second.outcome_observation_lineages[0].model_copy(
        update={"source_identity": first.outcome_observation_lineages[0].source_identity}
    )
    second = second.model_copy(update={"outcome_observation_lineages": (shared,)})
    result = DurableExperienceConsolidationService(
        history=History(
            [
                record(1, first.model_dump(mode="json")),
                record(2, second.model_dump(mode="json")),
                record(3, canonical_signal(3).model_dump(mode="json")),
            ]
        )
    ).consolidate(Mock(), tenant_id="tenant-A")
    assert any(
        c.independence.value == "dependent" and "reused_lineage" in c.reason_codes
        for c in result.experience.comparisons
    )
    assert all(q.qualification.status.value != "qualified" for q in result.qualifications)
