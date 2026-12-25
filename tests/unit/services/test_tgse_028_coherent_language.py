"""Shared language source across existing interpretation consumers (TGSE-028)."""

from __future__ import annotations

import pytest

from backend.services.mission_composition.interpretation.entrypoint import (
    interpret_instruction_with_profile,
    reciprocal_material,
    reproduce_understanding,
)
from backend.services.mission_composition.interpretation.feedback_contract import (
    FeedbackContext,
    FeedbackContractError,
    feedback_language_source,
)
from backend.services.mission_composition.interpretation.lexical import uncertain_negative_operations
from backend.services.mission_composition.interpretation.normalize import (
    normalize_interpretation_source,
    verified_normalization,
)
from backend.services.mission_composition.interpretation.spelling import single_edit_candidates
from backend.services.mission_composition.semantic_lattice.resolver import build_semantic_selection
from backend.services.mission_composition.service import MissionCompositionService
from backend.services.mission_intake_quality import validate_mission_intake_prompt

CLEAN = "Find three HVAC companies in Dallas. Do not qualify prospects or send messages."
CORRECTABLE = "Find three HVAC companys in Dallas. Do not qualfy propects or send messages."
UNKNOWN = "Find three HVAC companies in Dallas. Do not quxlify prospects or send messages."


def test_known_correction_is_one_meaning_through_feedback_and_compiler() -> None:
    clean, _, _ = interpret_instruction_with_profile(CLEAN, profile=None)
    candidate, _, _ = interpret_instruction_with_profile(CORRECTABLE, profile=None)
    assert candidate.raw_instruction == CORRECTABLE
    assert candidate.normalized_instruction == CLEAN
    assert reciprocal_material(candidate) == reciprocal_material(clean)
    assert candidate.interpretation_ready
    assert "qualify_prospects" not in candidate.requested_outcomes
    assert "qualify_prospects" in candidate.forbidden_canonical_outcomes
    assert {"sales.qualify", "sales.score_lead", "gtm.email_send"} <= set(candidate.forbidden_actions)
    record = MissionCompositionService(db=None).compose(tenant_id="test-language", instruction=CORRECTABLE)
    assert record.ready_to_start
    assert "sales.qualify" not in record.allowed_actions


def test_unknown_negated_operation_is_unresolved_not_implicitly_allowed() -> None:
    assert uncertain_negative_operations(UNKNOWN) == (("quxlify", ("qualify",)),)
    candidate, _, _ = interpret_instruction_with_profile(UNKNOWN, profile=None)
    assert candidate.normalized_instruction == UNKNOWN  # observation, not invented correction
    assert not candidate.interpretation_ready
    assert any(c.field == "prohibition_scope" for c in candidate.ambiguity)
    record = MissionCompositionService(db=None).compose(tenant_id="test-language", instruction=UNKNOWN)
    assert not record.ready_to_start
    assert "gtm.email_send" in candidate.forbidden_actions


def test_negated_quoted_literal_has_no_operation_authority() -> None:
    assert not uncertain_negative_operations('Research "Do not qaulify prospects."')
    assert not uncertain_negative_operations("Do not qualify prospects or send messages.")


@pytest.mark.parametrize("token", ["qaulify", "qualfy", "qualifiy", "quxlify"])
def test_shared_spelling_candidate_single_edit(token: str) -> None:
    assert single_edit_candidates(token, ("qualify", "publish", "send")) == ("qualify",)


def test_feedback_source_rejects_forged_normalization_and_raw_mismatch() -> None:
    intent, _, _ = interpret_instruction_with_profile(CORRECTABLE, profile=None)
    selection = build_semantic_selection(instruction=CLEAN, requested_outcomes=(), selected_job_keys=())
    context = FeedbackContext(instruction=CORRECTABLE, intent=intent, pass_number=2, semantic_selection=selection)
    assert feedback_language_source(context) == CLEAN
    with pytest.raises(FeedbackContractError, match="normalized_source_not_grounded"):
        feedback_language_source(
            context.model_copy(
                update={"intent": intent.model_copy(update={"normalized_instruction": CLEAN + " Send."})}
            )
        )
    with pytest.raises(FeedbackContractError, match="raw_source_mismatch"):
        feedback_language_source(context.model_copy(update={"instruction": CLEAN}))


def test_normalization_reproduces_explicit_feature_settings() -> None:
    for enabled in (True, False):
        observed = normalize_interpretation_source(CORRECTABLE, spelling_enabled=enabled)
        reproduced = verified_normalization(CORRECTABLE, observed.normalized)
        assert reproduced is not None
        assert reproduced.original == CORRECTABLE
    assert verified_normalization(CORRECTABLE, CLEAN + " Invent a target.") is None


def test_quality_uses_same_source_without_changing_structured_inputs() -> None:
    raw = "Review three existing CRM companys and identify missing information."
    criteria = [{"description": "Produce one result report with evidence for every requested item."}]
    validate_mission_intake_prompt(objective=raw, success_criteria=criteria)
    assert criteria == [{"description": "Produce one result report with evidence for every requested item."}]


def test_known_corrected_reciprocal_prohibition_preserves_contract() -> None:
    raw = "Find 3 HVAC companys in Dallas; do not qualfy propects."
    intent, _, _ = interpret_instruction_with_profile(raw, profile=None)
    rendered = reproduce_understanding(intent)
    assert rendered is not None
    replay, _, _ = interpret_instruction_with_profile(rendered, profile=None)
    assert reciprocal_material(replay) == reciprocal_material(intent)


def test_true_affirmative_conflict_cannot_be_erased() -> None:
    raw = "Find 3 HVAC companys in Dallas; qualify prospects; do not qualfy propects."
    intent, _, _ = interpret_instruction_with_profile(raw, profile=None)
    assert "qualify_prospects" in intent.requested_outcomes
    assert "qualify_prospects" in intent.forbidden_canonical_outcomes
    assert not intent.interpretation_ready
