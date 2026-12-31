"""Contract and behavior proof for opt-in interpreter feedback providers."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from backend.services.mission_composition import intent_interpreter as core
from backend.services.mission_composition.contracts import CANONICAL_OUTCOMES, MissionIntent
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation import feedback_loop as loop
from backend.services.mission_composition.interpretation.entrypoint import interpret_instruction_with_profile
from backend.services.mission_composition.interpretation.feedback_contract import (
    FeedbackContext,
    FeedbackContractError,
    FeedbackProposal,
    validated_hints,
)
from backend.services.mission_composition.semantic_lattice.resolver import build_semantic_selection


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


TEXT = "Audit lead quality for roofing companies in Austin. Do not send email."


def context() -> FeedbackContext:
    selection = build_semantic_selection(
        instruction=TEXT, requested_outcomes=("research_prospects",), selected_job_keys=(), validate_job_bindings=False
    )
    intent = core._interpret_instruction_pass(
        TEXT, semantic_selection=selection, spelling_enabled=False, fuzzy_enabled=False
    )
    return FeedbackContext(instruction=TEXT, pass_number=2, intent=intent, semantic_selection=selection)


def proposal(**overrides):
    data = dict(
        provider_id="review.audit",
        provider_version="1.0.0",
        outcome_hints=("qualify_prospects",),
        source_text="lead quality",
        evidence_concept_id="qualification",
    )
    data.update(overrides)
    return FeedbackProposal(**data)


@pytest.mark.parametrize("source", ["", " ", "\t\n"])
def test_empty_normalized_source_is_not_grounding(source):
    with pytest.raises(FeedbackContractError):
        validated_hints(proposal(source_text=source), context=context())


@pytest.mark.parametrize("hint", sorted(CANONICAL_OUTCOMES - {"qualify_prospects"}))
def test_canonical_outcome_without_core_feedback_consumer_is_rejected(hint):
    with pytest.raises(FeedbackContractError):
        validated_hints(proposal(outcome_hints=(hint,)), context=context())


def test_supported_target_requires_its_applicable_concept():
    ctx = context()
    assert "prospect" in ctx.semantic_selection.concepts
    with pytest.raises(FeedbackContractError):
        validated_hints(proposal(evidence_concept_id="prospect"), context=ctx)


def test_supported_grounded_qualification_remains_accepted():
    assert validated_hints(proposal(), context=context()) == frozenset({"qualify_prospects"})


class AuditProvider:
    def propose(self, ctx: FeedbackContext) -> FeedbackProposal:
        return proposal()


def test_unconsumed_advice_is_rejected_not_misreported_as_cycle():
    initial = context().intent
    selection = context().semantic_selection
    with (
        patch.object(core, "_interpret_instruction_pass", return_value=initial),
        patch.object(loop, "build_semantic_selection", return_value=selection),
    ):
        result = core.interpret_instruction(
            TEXT,
            semantic_selection=selection,
            feedback_providers=(AuditProvider(),),
            spelling_enabled=False,
            fuzzy_enabled=False,
        )
    assert result.interpretation_stop_reason == "rejected"
    assert result.interpretation_passes[-1].reason == "feedback_not_grounded"
    assert result.requested_outcomes == initial.requested_outcomes
    assert result.blocks_send()


def test_same_concepts_with_changed_grounding_are_revisited():
    ctx = context()
    # A new source match changes the evidence, even with the same concept IDs.
    changed = ctx.semantic_selection.model_copy(
        update={"matched_terms": (*ctx.semantic_selection.matched_terms, "audit lead quality")}
    )
    with (
        patch.object(core, "_interpret_instruction_pass", return_value=ctx.intent) as interpret_pass,
        patch.object(loop, "build_semantic_selection", return_value=changed),
    ):
        result = core.interpret_instruction(
            TEXT, semantic_selection=ctx.semantic_selection, spelling_enabled=False, fuzzy_enabled=False
        )
    assert interpret_pass.call_count == 2
    assert result.interpretation_stop_reason == "converged"
    assert result.requested_outcomes == ctx.intent.requested_outcomes


def test_later_lattice_update_retains_accepted_hint_in_real_core():
    text = "Audit lead quality for roofing companies in Austin."
    initial = build_semantic_selection(
        instruction=text, requested_outcomes=(), selected_job_keys=(), validate_job_bindings=False
    )
    second = build_semantic_selection(
        instruction=text, requested_outcomes=("research_prospects",), selected_job_keys=(), validate_job_bindings=False
    )
    third = second.model_copy(update={"matched_terms": (*second.matched_terms, "audit lead quality")})
    received = []
    real = core._interpret_instruction_pass

    def observe(*args, **kwargs):
        received.append(kwargs.get("semantic_outcome_hints", frozenset()))
        return real(*args, **kwargs)

    with (
        patch.object(loop, "build_semantic_selection", side_effect=[second, third]),
        patch.object(core, "_interpret_instruction_pass", side_effect=observe),
    ):
        result = core.interpret_instruction(
            text,
            semantic_selection=initial,
            feedback_providers=(AuditProvider(),),
            spelling_enabled=False,
            fuzzy_enabled=False,
        )
    assert received == [frozenset(), frozenset({"qualify_prospects"}), frozenset({"qualify_prospects"})]
    assert result.raw_instruction == text
    assert result.target_entities == real(text).target_entities
    assert result.send_policy == real(text).send_policy
    assert result.interpretation_passes[1].feedback_provider_ids == ("review.audit",)
    assert not result.interpretation_passes[2].feedback_provider_ids
    assert "qualify_prospects" in result.requested_outcomes
    assert result.interpretation_stop_reason == "pass_limit"


def test_current_fixed_point_is_distinct_from_prior_state_cycle():
    ctx = context()
    a = ctx.semantic_selection
    assert "heat_pump" not in a.concepts
    b = a.model_copy(update={"concepts": (*a.concepts, "heat_pump")})
    with (
        patch.object(core, "_interpret_instruction_pass", return_value=ctx.intent),
        patch.object(loop, "build_semantic_selection", side_effect=[b, a]),
    ):
        result = core.interpret_instruction(TEXT, semantic_selection=a, spelling_enabled=False, fuzzy_enabled=False)
    assert result.interpretation_stop_reason == "cycle"
    assert result.interpretation_passes[-1].reason == "repeated_interpretation"
    assert result.blocks_send()


def test_protected_change_cannot_be_hidden_by_repeated_signature():
    ctx = context()
    changed = ctx.intent.model_copy(deep=True)
    changed.requested_quantity = (ctx.intent.requested_quantity or 3) + 1
    with (
        patch.object(core, "_interpret_instruction_pass", side_effect=[ctx.intent, changed]),
        patch.object(loop, "build_semantic_selection", return_value=ctx.semantic_selection),
    ):
        result = core.interpret_instruction(
            TEXT,
            semantic_selection=ctx.semantic_selection,
            feedback_providers=(AuditProvider(),),
            spelling_enabled=False,
            fuzzy_enabled=False,
        )
    assert result.interpretation_stop_reason == "rejected"
    assert result.interpretation_passes[-1].reason == "source_or_authority_contract_changed"
    assert result.requested_quantity == ctx.intent.requested_quantity


@pytest.mark.parametrize(
    "updates",
    [
        {"coverage_score": 0.25},
        {"minimum_field_confidence": 0.2},
        {"objective": "Rank these companies"},
        {"unsupported_outcomes": ["not_supported"]},
        {"interpretation_ready": True},
        {"interpretation_readiness_reasons": ["unresolved_material_field"]},
        {"semantic_evidence_omitted_count": 2},
    ],
)
def test_material_intent_signature_observes_non_outcome_state(updates):
    ctx = context()
    if "interpretation_ready" in updates:
        updates = {"interpretation_ready": not ctx.intent.interpretation_ready}
    candidate = MissionIntent.model_validate({**ctx.intent.model_dump(), **updates})
    signature = loop._material_intent_signature
    assert signature(candidate) != signature(ctx.intent)


def test_trace_and_component_display_do_not_change_material_signature():
    ctx = context()
    changed = ctx.intent.model_copy(
        update={"interpretation_stop_reason": "pass_limit", "components_available": ["display_only"]}
    )
    signature = loop._material_intent_signature
    assert signature(changed) == signature(ctx.intent)


def test_convergence_does_not_make_an_unresolved_instruction_ready():
    result = core.interpret_instruction("three", spelling_enabled=False, fuzzy_enabled=False)
    assert result.interpretation_stop_reason == "converged"
    assert not result.interpretation_ready
    assert result.ambiguity


def test_new_trace_reason_strings_are_not_clarification_markers():
    from backend.services.mission_intake_quality import contains_composition_clarification

    assert not contains_composition_clarification(
        ["feedback_unsupported_target", "feedback_concept_target_mismatch", "semantic_context_updated", "fixed_point"]
    )


def test_explicit_v14_intent_remains_readable_and_new_results_are_v50():
    original = context().intent.model_dump(mode="json")
    original["interpreter_version"] = "14"
    assert MissionIntent.model_validate(original).interpreter_version == "14"
    assert core.interpret_instruction(TEXT).interpreter_version == "50"


@pytest.mark.parametrize(
    ("instruction", "expected_digest"),
    [
        # Local-fixture verification now carries its resolver-backed internal-read envelope.
        ("Find three roofing companies in Austin.", "5e47c0001e1d3132a074d8d732c3dd1fc55ad285a68c89e07b6f44004a230fcf"),
        (
            "Assess lead quality for roofing companies in Austin.",
            # The independent identity verifier owns the prospect set; the
            # observer supplies contacts, not a second competing prospect list.
            "614c1a21c0a2177bb864f36cfb8c16f93e93d2bc88980b2ce311cd187f92f715",
        ),
        (
            "Review the lead quality glossary in the approved business profile.",
            "1175d6a65ca19992f3ada2109f3dc4df9bd451e05d809fbc82510e052fe0fc78",
        ),
        (
            "Do not assess lead quality. Research roofing companies in Austin.",
            # Explicit negation now appears in the structured forbidden actions.
            "7c5efe44b1d4a5b0f490e4b7d0d4d78abf51f2adf8cfbaa7d3da1fe4ac35988a",
        ),
    ],
)
def test_default_composition_consumers_preserve_pinned_behavior(instruction: str, expected_digest: str) -> None:
    import hashlib
    import json

    from backend.services.mission_composition.service import MissionCompositionService

    record = (
        MissionCompositionService(db=None)
        .compose(tenant_id="baseline-review-tenant", instruction=instruction)
        .model_dump(mode="json")
    )
    # CB-01 review baseline compares these full projections, including all graph inputs.
    projection = {
        field: record[field]
        for field in (
            "ability_selections",
            "allowed_actions",
            "approval_gates",
            "forbidden_actions",
            "job_assignments",
            "planned_steps",
            "ready_to_start",
            "task_graph_preview",
        )
    }
    if instruction.startswith("Assess lead quality"):
        step = next(step for step in projection["planned_steps"] if step["action_name"] == "sales.qualify")
        bindings = step["input_bindings"]
        assert [
            (item["from_step"], item["output_path"]) for item in bindings if item["input_path"] == "$.input.prospects"
        ] == [("ability-research-verify_public_candidates", "$.verified_prospect_candidates")]
        assert any(
            item["from_step"] == "ability-research-observe_contacts"
            and item["input_path"] == "$.input.context.observed_contacts"
            for item in bindings
        )
    assert hashlib.sha256(json.dumps(projection, sort_keys=True).encode()).hexdigest() == expected_digest


def test_current_fixed_point_is_converged_even_when_attempted():
    ctx = context()
    accepted = core._interpret_instruction_pass(
        TEXT,
        semantic_selection=ctx.semantic_selection,
        semantic_outcome_hints=frozenset({"qualify_prospects"}),
        spelling_enabled=False,
        fuzzy_enabled=False,
    )
    # Repeated supported hint is injected at the loop seam to exercise the
    # attempted-equal-state branch; production collection normally removes it.
    with (
        patch.object(core, "_interpret_instruction_pass", return_value=accepted),
        patch.object(loop, "build_semantic_selection", return_value=ctx.semantic_selection),
        patch.object(loop, "_collect_feedback", return_value=(frozenset({"qualify_prospects"}), frozenset(), ())),
    ):
        result = core.interpret_instruction(
            TEXT, semantic_selection=ctx.semantic_selection, spelling_enabled=False, fuzzy_enabled=False
        )
    assert result.interpretation_stop_reason == "converged"
    assert result.interpretation_passes[-1].reason == "fixed_point"
    assert len(result.interpretation_passes) == 2


def test_fixed_point_on_third_attempt_is_not_pass_limit_or_cycle():
    ctx = context()
    accepted = core._interpret_instruction_pass(
        TEXT,
        semantic_selection=ctx.semantic_selection,
        semantic_outcome_hints=frozenset({"qualify_prospects"}),
        spelling_enabled=False,
        fuzzy_enabled=False,
    )
    assert "heat_pump" not in ctx.semantic_selection.concepts
    changed = ctx.semantic_selection.model_copy(update={"concepts": (*ctx.semantic_selection.concepts, "heat_pump")})
    with (
        patch.object(core, "_interpret_instruction_pass", return_value=accepted) as calls,
        patch.object(loop, "build_semantic_selection", side_effect=[changed, changed]),
        patch.object(loop, "_collect_feedback", return_value=(frozenset({"qualify_prospects"}), frozenset(), ())),
    ):
        result = core.interpret_instruction(
            TEXT, semantic_selection=ctx.semantic_selection, spelling_enabled=False, fuzzy_enabled=False
        )
    assert calls.call_count == 3
    assert result.interpretation_stop_reason == "converged"
    assert result.interpretation_passes[-1].reason == "fixed_point"
    assert len(result.interpretation_passes) == 3


def test_retained_advice_loses_grounding_without_rewriting_last_valid_state():
    ctx = context()
    lost = ctx.semantic_selection.model_copy(update={"matched_terms": ()})
    real = core._interpret_instruction_pass
    with (
        patch.object(loop, "build_semantic_selection", side_effect=[ctx.semantic_selection, lost]),
        patch.object(core, "_interpret_instruction_pass", wraps=real) as calls,
    ):
        result = core.interpret_instruction(
            TEXT,
            semantic_selection=ctx.semantic_selection,
            feedback_providers=(AuditProvider(),),
            spelling_enabled=False,
            fuzzy_enabled=False,
        )
    assert calls.call_count == 2
    assert result.interpretation_stop_reason == "rejected"
    assert "qualify_prospects" in result.requested_outcomes
    assert result.blocks_send()


def test_historical_missing_versions_are_unattributed():
    from backend.services.mission_composition.contracts import CompositionProvenance, InterpretationEvidence

    payload = context().intent.model_dump()
    payload.pop("interpreter_version")
    assert MissionIntent.model_validate(payload).interpreter_version == "unattributed"
    assert CompositionProvenance.model_validate({}).interpreter_version == "unattributed"
    assert (
        InterpretationEvidence(field_path="requested_outcomes", source="explicit").interpreter_version == "unattributed"
    )


def test_actual_resolver_evidence_order_is_not_semantic_change():
    ctx = context()
    reordered = ctx.semantic_selection.model_copy(
        update={
            "concepts": tuple(reversed(ctx.semantic_selection.concepts)),
            "concept_provenance": tuple(reversed(ctx.semantic_selection.concept_provenance)),
            "matched_terms": tuple(reversed(ctx.semantic_selection.matched_terms)),
        }
    )
    assert loop._semantic_selection_signature(reordered) == loop._semantic_selection_signature(ctx.semantic_selection)
    intent = ctx.intent.model_copy(deep=True)
    intent.interpretation_evidence.reverse()
    assert loop._material_intent_signature(intent) == loop._material_intent_signature(ctx.intent)


def test_material_field_partition_covers_the_intent_contract() -> None:
    import json

    expected = {
        "raw_instruction",
        "normalized_instruction",
        "objective",
        "requested_outcomes",
        "unsupported_outcomes",
        "requested_quantity",
        "quantity_provenance",
        "qualification_quantity",
        "send_policy",
        "contact_policy",
        "publish_policy",
        "write_policy",
        "target_entities",
        "timing_constraints",
        "constraints",
        "forbidden_canonical_outcomes",
        "forbidden_actions",
        "forbidden_outcomes",
        "success_criteria",
        "deliverable_request",
        "urgency",
        "approval_preference",
        "budget_limits",
        "context_requirements",
        "ambiguity",
        "interpreted_clauses",
        "unmatched_material_clauses",
        "semantic_units",
        "unmatched_material_units",
        "contradictions",
        "interpretation_evidence",
        "temporal_source_overrides",
        "semantic_evidence_omitted_count",
        "coverage_score",
        "minimum_field_confidence",
        "interpretation_ready",
        "interpretation_readiness_reasons",
        "objective_scope_status",
        "objective_scopes",
        "interpreter_version",
    }
    excluded = {
        "interpretation_passes",
        "interpretation_stop_reason",
        "components_available",
        "components_executed",
        "components_contributing",
        "components_active",
    }
    assert expected | excluded == MissionIntent.model_fields.keys()
    assert set(json.loads(loop._material_intent_signature(context().intent))) == expected


def test_material_constraints_ambiguity_and_evidence_survive_telemetry_filter() -> None:
    intent = context().intent
    reference = loop._material_intent_signature(intent)
    changed = intent.model_copy(deep=True)
    assert changed.interpretation_evidence
    changed.interpretation_evidence[0].components_active = ["unrelated_telemetry"]
    assert loop._material_intent_signature(changed) == reference
    changed.interpretation_evidence[0].confidence = 0.13
    assert loop._material_intent_signature(changed) != reference
    for update in (
        {"constraints": ["Do not send email or modify records"]},
        {"ambiguity": [{"field": "source", "question": "Which records?", "reason": "Unclear source"}]},
        {"interpretation_evidence": []},
    ):
        candidate = MissionIntent.model_validate({**intent.model_dump(), **update})
        assert loop._material_intent_signature(candidate) != reference


def test_actual_lattice_signature_detects_conflict_and_alias_provenance_but_ignores_jobs() -> None:
    from backend.services.mission_composition.semantic_lattice.definitions import TenantSemanticOverride

    alias = TenantSemanticOverride(
        concept_id="qualification", aliases=("fit assessment",), source_reference="profile:approved", version="1.0.0"
    )

    def select(
        override: TenantSemanticOverride = alias, *, conflicts: tuple[str, ...] = (), jobs: tuple[str, ...] = ()
    ):
        return build_semantic_selection(
            instruction="Audit fit assessment",
            requested_outcomes=("qualify_prospects",),
            selected_job_keys=jobs,
            tenant_overrides=(override,),
            tenant_override_conflicts=conflicts,
            validate_job_bindings=False,
        )

    result = select()
    signature = loop._semantic_selection_signature(result)
    assert signature == loop._semantic_selection_signature(select(jobs=("sales.qualify_prospects",)))
    assert signature != loop._semantic_selection_signature(select(conflicts=("Override conflict",)))
    assert signature != loop._semantic_selection_signature(select(alias.model_copy(update={"version": "2.0.0"})))
    assert signature != loop._semantic_selection_signature(
        select(alias.model_copy(update={"source_reference": "profile:revised"}))
    )


def test_invalid_third_pass_preserves_last_valid_intent() -> None:
    text = "Audit lead quality for roofing companies in Austin."
    real_core = core._interpret_instruction_pass
    real_resolver = loop.build_semantic_selection
    accepted = []

    def interpret(*args, **kwargs):
        candidate = real_core(*args, **kwargs)
        accepted.append(candidate)
        if len(accepted) == 3:
            return candidate.model_copy(update={"requested_quantity": 0})
        return candidate

    def resolve(**kwargs):
        selection = real_resolver(**kwargs)
        if len(accepted) == 2:
            return selection.model_copy(update={"matched_terms": (*selection.matched_terms, "audit lead quality")})
        return selection

    with (
        patch.object(core, "_interpret_instruction_pass", side_effect=interpret) as calls,
        patch.object(loop, "build_semantic_selection", side_effect=resolve),
    ):
        result = core.interpret_instruction(text, feedback_providers=(AuditProvider(),))
    assert calls.call_count == 3
    assert result.interpretation_stop_reason == "rejected"
    assert result.interpretation_passes[-1].reason == "invalid_feedback_candidate"
    assert loop._material_intent_signature(result) == loop._material_intent_signature(accepted[1])


def test_composition_and_snapshot_roundtrip_preserve_actual_version_attribution() -> None:
    from backend.services.mission_composition.contracts import MissionCompositionRecord
    from backend.services.mission_composition.interpretation.entrypoint import build_objective_interpretation_snapshot
    from backend.services.mission_composition.proposal_store import get_proposal, put_proposal
    from backend.services.mission_composition.service import MissionCompositionService

    text = "Find three roofing companies in Austin."
    tenant_id = "cb01-attribution-test"
    record = MissionCompositionService(db=None).compose(tenant_id=tenant_id, instruction=text)
    assert record.intent.interpreter_version == record.composition_provenance.interpreter_version == "50"
    assert record.intent.interpretation_evidence
    assert {item.interpreter_version for item in record.intent.interpretation_evidence} == {"50"}
    assert get_proposal(tenant_id=tenant_id, proposal_id=record.proposal_id) == record

    historical = record.model_dump(mode="json")
    historical["intent"]["interpreter_version"] = "14"
    historical["composition_provenance"].pop("interpreter_version")
    historical["intent"]["interpretation_evidence"][0].pop("interpreter_version")
    readback = MissionCompositionRecord.model_validate(historical)
    assert readback.intent.interpreter_version == "14"
    assert readback.composition_provenance.interpreter_version == "unattributed"
    assert readback.intent.interpretation_evidence[0].interpreter_version == "unattributed"
    assert put_proposal(tenant_id=tenant_id, record=readback)
    assert get_proposal(tenant_id=tenant_id, proposal_id=record.proposal_id) == readback

    snapshot = build_objective_interpretation_snapshot(text, profile=None, source_kind="direct_intake")
    assert snapshot["grants_execution_authority"] is False
    assert snapshot["interpretation_usage"] == "diagnostic_only"
    assert MissionIntent.model_validate(snapshot["intent"]) == record.intent


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("raw_instruction", "Find prospects."),
        ("normalized_instruction", "Find prospects."),
        ("objective", "Rank these accounts"),
        ("requested_outcomes", ["qualify_prospects"]),
        ("unsupported_outcomes", ["unknown_work"]),
        ("requested_quantity", 4),
        ("quantity_provenance", "explicit"),
        ("qualification_quantity", 2),
        ("send_policy", {"mode": "forbid"}),
        ("contact_policy", {"mode": "forbid"}),
        ("publish_policy", {"mode": "forbid"}),
        ("write_policy", {"mode": "forbid"}),
        ("target_entities", [{"type": "company", "name": "Acme"}]),
        ("timing_constraints", [{"kind": "after_approval"}]),
        ("constraints", ["Do not send"]),
        ("forbidden_canonical_outcomes", ["send_outreach"]),
        ("forbidden_actions", ["gtm.email_send"]),
        ("forbidden_outcomes", ["gtm.email_send"]),
        ("success_criteria", [{"description": "Provide qualified results"}]),
        ("urgency", "high"),
        ("approval_preference", "explicit_approval_for_send"),
        ("budget_limits", {"max_tasks": 3}),
        ("context_requirements", ["internal_crm_source"]),
        ("ambiguity", [{"field": "population", "question": "Which records?", "reason": "Unknown"}]),
        ("interpreted_clauses", [{"clause_id": "c0", "text": "Qualify", "status": "recognized"}]),
        ("unmatched_material_clauses", [{"clause_id": "c0", "text": "Unclear", "status": "unmatched"}]),
        ("semantic_units", [{"unit_id": "c0", "text": "Qualify", "kind": "action"}]),
        ("unmatched_material_units", [{"unit_id": "c0", "text": "Unclear"}]),
        (
            "contradictions",
            [
                {
                    "field_path": "source",
                    "first_span": "CRM",
                    "second_span": "Web",
                    "first_value": "crm",
                    "second_value": "web",
                }
            ],
        ),
        ("interpretation_evidence", [{"field_path": "requested_outcomes", "source": "explicit"}]),
        ("semantic_evidence_omitted_count", 1),
        ("coverage_score", 0.5),
        ("minimum_field_confidence", 0.7),
        ("interpretation_ready", True),
        ("interpretation_readiness_reasons", ["unresolved_source"]),
        ("interpreter_version", "14"),
    ],
)
def test_each_independently_mutable_material_field_changes_signature(field: str, value: object) -> None:
    baseline = MissionIntent(objective="Find companies")
    candidate = MissionIntent.model_validate({**baseline.model_dump(), field: value})
    assert getattr(candidate, field) != getattr(baseline, field)
    assert loop._material_intent_signature(candidate) != loop._material_intent_signature(baseline)


def test_material_signature_includes_validated_deliverable_content() -> None:
    import json

    intent = MissionIntent(objective="Review local companies", raw_instruction="Return company name and website.")
    assert intent.deliverable_request is not None
    serialized = json.loads(loop._material_intent_signature(intent))
    assert serialized["deliverable_request"] == intent.deliverable_request.model_dump(mode="json")


def test_resolver_derived_qualification_without_a_source_match_cannot_sustain_advice() -> None:
    selection = build_semantic_selection(
        instruction="Audit the roofing companies in Austin.",
        requested_outcomes=("qualify_prospects",),
        selected_job_keys=(),
        validate_job_bindings=False,
    )
    assert "qualification" in selection.concepts
    assert "lead quality" not in selection.matched_terms
    ctx = context().model_copy(update={"semantic_selection": selection})
    with pytest.raises(FeedbackContractError, match="feedback_source_not_grounded_in_selection"):
        validated_hints(proposal(), context=ctx)
