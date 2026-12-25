"""Production-boundary regressions discovered during S1c-20 qualification."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.services.mission_composition.contracts import MissionIntent
from backend.services.mission_composition.deliverable_contract import (
    DELIVERABLE_CAPACITY_PREFIX,
    MAX_DELIVERABLE_ITEMS,
    extract_deliverable_request,
)
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.entrypoint import (
    interpret_instruction_with_profile,
    reproduce_understanding,
)
from backend.services.mission_composition.interpretation.feedback_contract import FeedbackContext, FeedbackProposal
from backend.services.mission_composition.service import MissionCompositionService


class AuditProvider:
    """Offer only the explicitly injected qualification mapping."""

    def propose(self, context: FeedbackContext) -> FeedbackProposal:
        return FeedbackProposal(
            provider_id="example.audit",
            provider_version="1.0.0",
            outcome_hints=("qualify_prospects",),
            source_text="lead quality",
            evidence_concept_id="qualification",
        )


@pytest.mark.parametrize(
    "text",
    [
        "Do not audit lead quality. Research roofing companies in Austin.",
        "Audit lead quality?",
        'Explain what "audit lead quality" means.',
        "If records become available, audit lead quality.",
        "Audit lead quality. Do not qualify prospects.",
    ],
)
def test_opt_in_provider_cannot_promote_unresolved_or_prohibited_audit(text: str) -> None:
    intent = interpret_instruction(text, feedback_providers=(AuditProvider(),))
    assert not any(
        "example.audit" in trace.feedback_provider_ids
        for trace in intent.interpretation_passes
        if trace.decision == "accepted"
    )


def test_repeated_deliverable_observations_remain_bounded() -> None:
    text = "Research competitors and provide evidence. " + "Include verified details. " * 30
    intent = interpret_instruction(text)
    assert intent.raw_instruction == text
    assert intent.deliverable_request is not None
    assert intent.deliverable_request.unresolved_items == ("evidence", "verified details")
    assert MissionIntent.model_validate_json(intent.model_dump_json()) == intent


def test_distinct_deliverable_overflow_is_not_reported_ready() -> None:
    text = "Research roofing companies in Austin. " + " ".join(f"Include custom metric {index}." for index in range(40))
    request = extract_deliverable_request(text)
    assert request is not None
    assert len(request.unresolved_items) == MAX_DELIVERABLE_ITEMS
    assert request.unresolved_items[0].startswith(DELIVERABLE_CAPACITY_PREFIX)
    intent = interpret_instruction(text)
    assert not intent.interpretation_ready
    assert "deliverable_capacity_unresolved" in intent.interpretation_readiness_reasons
    assert intent.raw_instruction == text


def test_profile_glossary_does_not_expand_to_general_profile_retrieval() -> None:
    record = MissionCompositionService(db=None).compose(
        tenant_id="tgse-test",
        instruction="Review the lead quality glossary in the approved business profile.",
    )
    assert not record.ready_to_start
    assert not record.allowed_actions


def test_explicit_qualification_withdrawal_preserves_research_scope() -> None:
    record = MissionCompositionService(db=None).compose(
        tenant_id="tgse-test",
        instruction="Find 3 HVAC companies in Dallas; do not qualify prospects.",
    )
    assert record.intent.requested_outcomes == ["research_prospects"]
    assert record.intent.requested_quantity == 3
    assert "qualify_prospects" in record.intent.forbidden_canonical_outcomes
    assert {"sales.qualify", "sales.score_lead"}.issubset(record.forbidden_actions)
    assert not {"sales.qualify", "sales.score_lead"}.intersection(record.allowed_actions)
    assert record.task_graph_preview["graph_status"] == "draft"
    assert record.confirm_receipt is None


def test_schema_v2_is_only_for_non_authoritative_corrections() -> None:
    fields = dict(
        provider_id="example.correction",
        provider_version="1.0.0",
        schema_version=2,
        outcome_withdrawals=("qualify_prospects",),
        source_text="Do not qualify prospects",
        evidence_concept_id="qualification",
    )
    assert FeedbackProposal.model_validate(fields).outcome_withdrawals == ("qualify_prospects",)
    for update in (
        {"schema_version": 1},
        {"schema_version": 3},
        {"outcome_withdrawals": ()},
        {"outcome_hints": ("research_prospects",)},
        {"source_text": None},
        {"grants_execution_authority": True},
    ):
        with pytest.raises(ValidationError):
            FeedbackProposal.model_validate({**fields, **update})


def test_learned_affirmative_prohibition_conflict_preserves_both_meanings() -> None:
    profile = SimpleNamespace(
        id="tgse-test",
        approved_facts={
            "semantic_terminology_overrides": [
                {
                    "concept_id": "qualification",
                    "aliases": ["copper index"],
                    "source_reference": "approved-source",
                    "version": "1.0.0",
                }
            ]
        },
        provenance={},
    )
    instruction = "Find 3 HVAC companies in Dallas; do not assess copper index; assess copper index."
    intent, _, _ = interpret_instruction_with_profile(instruction, profile=profile)
    assert set(intent.requested_outcomes) == {"research_prospects", "qualify_prospects"}
    assert "qualify_prospects" in intent.forbidden_canonical_outcomes
    assert "requested_outcome_explicitly_forbidden" in intent.interpretation_readiness_reasons
    assert not intent.interpretation_ready
    assert reproduce_understanding(intent, profile=profile) is None


def test_existing_profile_remains_a_direct_read_source() -> None:
    instruction = (
        "Review my existing business profile and produce a summary of my company's services, "
        "target customers, competitive advantages and business objectives. Identify any missing information. "
        "Use only information already stored in Ajenda. Do not search the internet or modify any records."
    )
    intent = interpret_instruction(instruction)
    assert "read_business_profile" in intent.requested_outcomes
    assert "research_prospects" not in intent.requested_outcomes


@pytest.mark.parametrize("verb", ["Review", "Inspect", "Check"])
def test_named_profile_object_is_not_general_profile_read(verb: str) -> None:
    intent = interpret_instruction(f"{verb} the lead quality glossary in the approved business profile.")
    assert "read_business_profile" not in intent.requested_outcomes
    assert not intent.interpretation_ready


def test_independent_profile_read_is_preserved_with_unresolved_glossary() -> None:
    intent = interpret_instruction(
        "Review the approved business profile. Inspect the lead quality glossary in the approved business profile."
    )
    assert "read_business_profile" in intent.requested_outcomes
    assert not intent.interpretation_ready
