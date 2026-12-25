"""Current source validation and explicit literal protection, with historical preservation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.services.mission_composition.contracts import MissionIntent
from backend.services.mission_composition.interpretation.entrypoint import (
    interpret_instruction_with_profile,
    reciprocal_material,
    reproduce_understanding,
)
from backend.services.mission_composition.interpretation.normalize import (
    normalize_instruction_text,
    verified_normalization,
)
from backend.services.mission_composition.service import MissionCompositionService

RAW = "Find 3 HVAC companys in Dallas. If fewer than 3 can be verified, return only those verified."
CLEAN = RAW.replace("companys", "companies")


def test_normalized_conditional_is_consumed_by_existing_deliverable_contract() -> None:
    original = interpret_instruction_with_profile(CLEAN, profile=None)[0]
    candidate = interpret_instruction_with_profile(RAW, profile=None)[0]
    assert candidate.interpreter_version == "50"
    assert candidate.raw_instruction == RAW
    assert candidate.language_source() == CLEAN
    assert candidate.deliverable_request is None
    assert candidate.verified_result_target == 3
    assert reciprocal_material(candidate) == reciprocal_material(original)
    rendered = reproduce_understanding(candidate)
    assert rendered is not None
    assert reciprocal_material(interpret_instruction_with_profile(rendered, profile=None)[0]) == reciprocal_material(
        candidate
    )


def test_current_receipt_rejects_forged_normalized_language_even_without_relationships() -> None:
    intent = interpret_instruction_with_profile("Find three HVAC companies in Dallas.", profile=None)[0]
    data = intent.model_dump(mode="json")
    data["normalized_instruction"] = "Find eight HVAC companies in Dallas."
    with pytest.raises(ValidationError, match="language source"):
        MissionIntent.model_validate(data)
    with pytest.raises(ValueError, match="language source"):
        intent.model_copy(update={"normalized_instruction": data["normalized_instruction"]}).language_source()


@pytest.mark.parametrize(
    "text,literal",
    [
        ("Review Propects LLC from CRM.", "Propects LLC"),
        ("Review PROPECTS LLC from CRM.", "PROPECTS LLC"),
        ("Read GitHub repository propects/companys.", "propects/companys"),
        ("Document research.propects as a literal identifier.", "research.propects"),
        ('List CRM companies whose name is exactly "roofin  companys".', '"roofin  companys"'),
        ("Reseach https://propects.example/roofin and report its contents.", "https://propects.example/roofin"),
        ("Draft a followup for propects@companys.example without sending.", "propects@companys.example"),
    ],
)
def test_literal_preservation(text: str, literal: str) -> None:
    result = normalize_instruction_text(text)
    assert literal in result.normalized
    assert "__PROT_" not in result.normalized
    assert verified_normalization(text, result.normalized) is not None


def test_historical_normalization_remains_reproducible() -> None:
    raw = "Review PROPECTS LLC from CRM."
    historical = normalize_instruction_text(raw, protect_identifiers=False)
    assert historical.normalized == "Review Prospects LLC from CRM."
    assert verified_normalization(raw, historical.normalized, protect_identifiers=False) is not None
    assert verified_normalization(raw, historical.normalized) is None


@pytest.mark.parametrize(
    "instruction",
    ["Document research.propects as a literal identifier.", "Describe send.messages as a literal token."],
)
def test_explicit_identifier_reference_cannot_become_runtime_operation(instruction: str) -> None:
    record = MissionCompositionService(db=None).compose(tenant_id="test-literal", instruction=instruction)
    assert record.intent.requested_outcomes == []
    assert not record.ready_to_start
    assert "reference_language_scope" in record.intent.context_requirements


def test_canonical_conditional_compiler_uses_existing_qualification_contract() -> None:
    record = MissionCompositionService(db=None).compose(tenant_id="test-coherence", instruction=RAW)
    assert record.ready_to_start
    verifier = next(s for s in record.planned_steps if s.action_name == "research.verify_public_candidates")
    assert verifier.tool_input.get("minimum_verified_quantity") == 0
