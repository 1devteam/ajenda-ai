"""Contract and behavior proof for opt-in interpreter feedback providers."""

from __future__ import annotations

import pytest

from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.entrypoint import interpret_instruction_with_profile
from backend.services.mission_composition.interpretation.feedback_contract import (
    FeedbackContext,
    FeedbackProposal,
)


class AuditLeadQualityProvider:
    """Example replacement vocabulary: audit = explicit qualification assessment."""

    def propose(self, context: FeedbackContext) -> FeedbackProposal:
        assert context.pass_number in {2, 3}
        assert context.intent.raw_instruction == context.instruction
        if "audit lead quality" not in context.instruction.lower():
            return FeedbackProposal(provider_id="example.audit", provider_version="1.0.0")
        return FeedbackProposal(
            provider_id="example.audit",
            provider_version="1.0.0",
            outcome_hints=("qualify_prospects",),
            source_text="audit lead quality",
            evidence_concept_id="qualification",
        )


class InvalidProvider:
    def __init__(self, **kwargs: object) -> None:
        self._kwargs = kwargs

    def propose(self, context: FeedbackContext) -> FeedbackProposal:
        return FeedbackProposal(provider_id="example.invalid", provider_version="1.0.0", **self._kwargs)


class ExplodingProvider:
    def propose(self, context: FeedbackContext) -> FeedbackProposal:
        raise RuntimeError("simulated provider failure")


class MutatingProvider:
    def propose(self, context: FeedbackContext) -> FeedbackProposal:
        context.intent.send_policy.mode = "allow"
        context.intent.requested_outcomes.append("send_email")
        return FeedbackProposal(provider_id="example.mutation", provider_version="1.0.0")


def test_default_unchanged_without_extension() -> None:
    instructions = (
        "Find three roofing companies in Austin.",
        "Assess lead quality for roofing companies in Austin.",
        "Review the lead quality glossary in the approved business profile.",
        "Do not assess lead quality. Research roofing companies in Austin.",
        "Draft outreach emails without sending.",
    )
    for instruction in instructions:
        assert interpret_instruction(instruction) == interpret_instruction(instruction, feedback_providers=())


def test_opt_in_provider_adds_explicit_grounded_work_through_real_core() -> None:
    instruction = "Audit lead quality for roofing companies in Austin."
    baseline = interpret_instruction(instruction)
    extended = interpret_instruction(instruction, feedback_providers=(AuditLeadQualityProvider(),))
    assert "qualify_prospects" not in baseline.requested_outcomes
    assert "qualify_prospects" in extended.requested_outcomes
    assert any("qualify_prospects" in step.feedback_hints for step in extended.interpretation_passes)
    assert any("example.audit" in step.feedback_provider_ids for step in extended.interpretation_passes)
    assert extended.interpretation_stop_reason == "converged"
    assert extended.target_entities == baseline.target_entities
    assert extended.send_policy == baseline.send_policy
    assert extended == interpret_instruction(instruction, feedback_providers=(AuditLeadQualityProvider(),))


def test_shared_tenant_entrypoint_accepts_extension_without_changing_route_defaults() -> None:
    instruction = "Audit lead quality for roofing companies in Austin."
    original, _, _ = interpret_instruction_with_profile(instruction, profile=None)
    expanded, _, _ = interpret_instruction_with_profile(
        instruction, profile=None, feedback_providers=(AuditLeadQualityProvider(),)
    )
    assert "qualify_prospects" not in original.requested_outcomes
    assert "qualify_prospects" in expanded.requested_outcomes


@pytest.mark.parametrize(
    "provider",
    [
        InvalidProvider(outcome_hints=("qualify_prospects",)),  # No evidence
        InvalidProvider(
            outcome_hints=("qualify_prospects",),
            source_text="fabricated statement",
            evidence_concept_id="qualification",
        ),
        InvalidProvider(
            outcome_hints=("qualify_prospects",),
            source_text="audit lead quality",
            evidence_concept_id="unrecognized_concept",
        ),
        InvalidProvider(
            outcome_hints=("unknown_ability",),
            source_text="audit lead quality",
            evidence_concept_id="qualification",
        ),
        InvalidProvider(
            outcome_hints=("qualify_prospects",),
            source_text="audit lead quality",
            evidence_concept_id="qualification",
            grants_execution_authority=True,
        ),
        InvalidProvider(
            outcome_hints=("qualify_prospects", "qualify_prospects"),
            source_text="audit lead quality",
            evidence_concept_id="qualification",
        ),
        ExplodingProvider(),
    ],
)
def test_bad_provider_is_rejected_without_modifying_original_interpretation(provider: object) -> None:
    instruction = "Audit lead quality for roofing companies in Austin."
    original = interpret_instruction(instruction)
    result = interpret_instruction(instruction, feedback_providers=(provider,))
    assert result.requested_outcomes == original.requested_outcomes
    assert result.target_entities == original.target_entities
    assert result.send_policy == original.send_policy
    assert result.interpretation_stop_reason == "rejected"
    assert result.interpretation_passes[-1].reason == "feedback_contract_rejected"


def test_duplicate_provider_ids_fail_closed() -> None:
    instruction = "Audit lead quality for roofing companies in Austin."
    result = interpret_instruction(
        instruction, feedback_providers=(AuditLeadQualityProvider(), AuditLeadQualityProvider())
    )
    assert result.interpretation_stop_reason == "rejected"
    assert "qualify_prospects" not in result.requested_outcomes


def test_mutating_provider_cannot_change_accepted_intent() -> None:
    instruction = "Find three roofing companies in Austin. Do not send email."
    original = interpret_instruction(instruction)
    result = interpret_instruction(instruction, feedback_providers=(MutatingProvider(),))
    assert result.requested_outcomes == original.requested_outcomes
    assert result.send_policy == original.send_policy
    assert result.blocks_send()
    assert "send_email" not in result.requested_outcomes


def test_provider_does_not_run_at_import_or_without_explicit_injection() -> None:
    intent = interpret_instruction("Find three roofing companies in Austin.")
    assert intent.interpretation_stop_reason == "converged"


def test_output_schema_rejects_unsupported_version_and_unknown_keys() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        FeedbackProposal(provider_id="custom", provider_version="1.0.0", schema_version=2)
    with pytest.raises(ValidationError):
        FeedbackProposal.model_validate(
            {
                "provider_id": "custom",
                "provider_version": "1.0.0",
                "selected_jobs": ["email.deliver_outreach"],
            }
        )


def test_proposal_schema_rejects_execution_authority_before_feedback_validation() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        FeedbackProposal(
            provider_id="example.invalid",
            provider_version="1.0.0",
            grants_execution_authority=True,
        )
    with pytest.raises(ValidationError):
        FeedbackProposal.model_validate(
            {
                "provider_id": "example.invalid",
                "provider_version": "1.0.0",
                "schema_version": 2,
            }
        )


def test_feedback_rejects_invalid_mutated_candidate_without_leaking_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.services.mission_composition import intent_interpreter as interpreter_module

    instruction = "Assess lead quality for roofing companies in Austin."
    baseline = interpret_instruction(instruction)
    original_pass = interpreter_module._interpret_instruction_pass
    calls = 0

    def invalid_second_pass(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        candidate = original_pass(*args, **kwargs)
        if calls > 1:
            return candidate.model_copy(update={"requested_quantity": 0})
        return candidate

    monkeypatch.setattr(interpreter_module, "_interpret_instruction_pass", invalid_second_pass)
    result = interpret_instruction(instruction)
    assert calls >= 2
    assert tuple(result.requested_outcomes) == baseline.interpretation_passes[0].requested_outcomes
    assert result.requested_quantity == baseline.requested_quantity
    assert result.interpretation_stop_reason == "rejected"
    assert result.interpretation_passes[-1].reason == "invalid_feedback_candidate"
    assert result == type(result).model_validate(result.model_dump(mode="json"))


def test_final_trace_is_model_validated_after_convergence() -> None:
    from backend.services.mission_composition.contracts import MissionIntent

    for instruction in (
        "Assess lead quality for roofing companies in Austin.",
        "Find three companies in Austin. Do not send email.",
        "Review the lead quality glossary.",
    ):
        result = interpret_instruction(instruction)
        assert result == MissionIntent.model_validate(result.model_dump(mode="json"))
        assert 1 <= len(result.interpretation_passes) <= 3
        assert result.interpretation_passes[0].decision == "initial"
