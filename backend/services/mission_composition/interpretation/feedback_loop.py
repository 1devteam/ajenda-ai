"""Bounded feedback for the existing mission interpreter.

No job selection, execution authority, persistence, or failure evaluation lives here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any

from backend.services.mission_composition.contracts import InterpretationPassTrace, MissionIntent
from backend.services.mission_composition.interpretation.feedback_contract import (
    FeedbackContext,
    FeedbackContractError,
    FeedbackProposal,
    FeedbackProvider,
    grounded_qualification_terms,
    qualification_concept_terms,
    validated_hints,
    validated_withdrawals,
)
from backend.services.mission_composition.interpretation.normalize import normalize_interpretation_source
from backend.services.mission_composition.semantic_lattice.definitions import SemanticSelection, normalize_concept_text
from backend.services.mission_composition.semantic_lattice.resolver import build_semantic_selection

_SEMANTIC_QUALIFICATION_REQUEST = re.compile(
    r"\b(?:assess|evaluate|analy[sz]e|measure)\b[^.!?]{0,80}\b(?:lead quality|qualification)\b",
    re.IGNORECASE,
)
_SEMANTIC_QUALIFICATION_NEGATION = re.compile(
    r"\b(?:do not|don't|dont|never|without)\b[^.!?]{0,80}"
    r"\b(?:assess|evaluate|analy[sz]e|measure)\b",
    re.IGNORECASE,
)
_MAX_INTERPRETATION_PASSES = 3

# Semantic feedback may enrich canonical requested outcomes and their evidence.
# CB-01 preserves these first-pass guards until provenance-aware reconciliation.
_IMMUTABLE_SOURCE_CONTRACT_FIELDS: tuple[str, ...] = (
    "raw_instruction",
    "normalized_instruction",
    "target_entities",
    "requested_quantity",
    "quantity_provenance",
    "qualification_quantity",
    "send_policy",
    "contact_policy",
    "publish_policy",
    "write_policy",
    "timing_constraints",
    "forbidden_actions",
    "forbidden_canonical_outcomes",
    "forbidden_outcomes",
    "constraints",
    "contradictions",
    "approval_preference",
    "budget_limits",
    "context_requirements",
    "deliverable_request",
    "temporal_source_overrides",
    "objective_scope_status",
    "objective_scopes",
)


_INTENT_TELEMETRY_FIELDS = frozenset(
    {
        "interpretation_passes",
        "interpretation_stop_reason",
        "components_available",
        "components_executed",
        "components_contributing",
        "components_active",
    }
)


def _material_intent_signature(intent: MissionIntent) -> str:
    """Compare meaning without pass bookkeeping or component telemetry."""

    def material_payload(value: MissionIntent) -> dict[str, Any]:
        payload = value.model_dump(mode="json", exclude=set(_INTENT_TELEMETRY_FIELDS))
        for evidence in payload["interpretation_evidence"]:
            evidence.pop("components_active", None)
        # Evidence is a collection of observations, not an ordered instruction.
        payload["interpretation_evidence"].sort(key=lambda item: json.dumps(item, sort_keys=True))
        for stored, scope in zip(payload["objective_scopes"], value.objective_scopes, strict=True):
            stored["intent"] = material_payload(scope.intent)
        return payload

    return json.dumps(material_payload(intent), sort_keys=True, separators=(",", ":"))


def _semantic_selection_signature(selection: SemanticSelection) -> str:
    """Canonicalize unordered lattice evidence without introducing job authority."""
    payload = selection.model_dump(mode="json", exclude={"bindings", "component_job_guidance"})
    for key, value in payload.items():
        if isinstance(value, list):
            payload[key] = sorted(value, key=lambda item: json.dumps(item, sort_keys=True))
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _source_contract_changed(current: MissionIntent, candidate: MissionIntent) -> bool:
    """Reject any semantic feedback that rewrites original scope or authority."""

    return any(
        getattr(current, field_name) != getattr(candidate, field_name)
        for field_name in _IMMUTABLE_SOURCE_CONTRACT_FIELDS
    )


def _semantic_outcome_feedback(
    instruction: str,
    selection: SemanticSelection,
    intent: MissionIntent,
) -> frozenset[str]:
    """Return explicitly grounded, previously unresolved canonical meanings.

    A concept or noun alone never requests a job. The user must supply an
    affirmative qualifying verb and an exact lattice-recognized concept.
    """
    normalized = normalize_concept_text(instruction)
    if (
        "qualify_prospects" not in intent.requested_outcomes
        and "qualification" in selection.concepts
        and {"lead quality", "qualification"}.intersection(selection.matched_terms)
        and _SEMANTIC_QUALIFICATION_REQUEST.search(normalized)
        and not _SEMANTIC_QUALIFICATION_NEGATION.search(normalized)
    ):
        return frozenset({"qualify_prospects"})
    return frozenset()


def _builtin_qualification_proposal(context: FeedbackContext) -> FeedbackProposal:
    """Preserve the existing grounded qualification behavior as default provider."""

    terms = grounded_qualification_terms(context)
    source = terms[0] if terms and "qualify_prospects" not in context.intent.requested_outcomes else None
    hints = frozenset({"qualify_prospects"}) if source else frozenset()
    return FeedbackProposal(
        provider_id="builtin.qualification",
        provider_version="1.0.0",
        outcome_hints=tuple(sorted(hints)),
        source_text=source if hints else None,
        evidence_concept_id="qualification" if hints else None,
    )


def _builtin_withdrawal_proposal(context: FeedbackContext) -> FeedbackProposal:
    from backend.services.mission_composition.intent_interpreter import qualification_withdrawal_targets
    from backend.services.mission_composition.interpretation.lexical import qualification_prohibition_spans

    targets = qualification_withdrawal_targets(context.intent.normalized_instruction, context.semantic_selection)
    targets = targets.intersection(context.intent.requested_outcomes)
    spans = qualification_prohibition_spans(
        context.intent.normalized_instruction, qualification_concept_terms(context.semantic_selection)
    )
    if not targets:
        return FeedbackProposal(provider_id="builtin.qualification_withdrawal", provider_version="1.0.0")
    return FeedbackProposal(
        schema_version=2,
        provider_id="builtin.qualification_withdrawal",
        provider_version="1.0.0",
        outcome_withdrawals=tuple(sorted(targets)),
        source_text=spans[0],
        evidence_concept_id="qualification",
    )


def _collect_feedback(
    *,
    instruction: str,
    pass_number: int,
    intent: MissionIntent,
    selection: SemanticSelection,
    providers: tuple[FeedbackProvider, ...],
    proposal_receipts: list[FeedbackProposal] | None = None,
) -> tuple[frozenset[str], frozenset[str], tuple[str, ...]]:
    """Validate source-grounded proposals before canonical replay."""

    context = FeedbackContext(
        instruction=instruction,
        pass_number=pass_number,
        intent=intent.model_copy(deep=True),
        semantic_selection=selection.model_copy(deep=True),
    )
    proposals: list[FeedbackProposal] = [
        _builtin_qualification_proposal(context),
        _builtin_withdrawal_proposal(context),
    ]
    for provider in providers:
        # Each provider receives an independent snapshot. Mutating one snapshot
        # cannot alter the accepted intent or influence another provider.
        provider_context = context.model_copy(deep=True)
        try:
            raw = provider.propose(provider_context)
            proposal = FeedbackProposal.model_validate(raw)
        except Exception as exc:
            raise FeedbackContractError("feedback_provider_failure") from exc
        proposals.append(proposal)
    merged: set[str] = set()
    withdrawals: set[str] = set()
    provider_ids: set[str] = set()
    contributing: set[str] = set()
    for proposal in proposals:
        if proposal.provider_id in provider_ids:
            raise FeedbackContractError("feedback_duplicate_provider")
        provider_ids.add(proposal.provider_id)
        candidate_hints = validated_hints(proposal, context=context)
        candidate_withdrawals = validated_withdrawals(proposal, context=context)
        if candidate_withdrawals:
            contributing.add(proposal.provider_id)
            withdrawals.update(candidate_withdrawals)
        novel = candidate_hints.difference(intent.requested_outcomes)
        if novel:
            contributing.add(proposal.provider_id)
            merged.update(novel)
    if proposal_receipts is not None:
        proposal_receipts.extend(proposal.model_copy(deep=True) for proposal in proposals if proposal.outcome_hints)
    # Providers may repeat already accepted hints without causing cycles.
    if merged.intersection(withdrawals):
        raise FeedbackContractError("feedback_conflicting_revisions")
    return frozenset(merged), frozenset(withdrawals), tuple(sorted(contributing))


def interpret_with_semantic_feedback(
    instruction: str,
    *,
    profile_context: dict[str, Any] | None = None,
    spelling_enabled: bool | None = None,
    fuzzy_enabled: bool | None = None,
    semantic_selection: SemanticSelection | None = None,
    feedback_providers: Iterable[FeedbackProvider] = (),
) -> MissionIntent:
    """Interpret, revisit grounded unresolved meaning, and stop at convergence.

    Each re-entry reruns the original interpreter from the raw instruction.
    Only exact semantic evidence with an explicit user action may influence an
    unresolved outcome. Existing policy, entity and quantity contracts cannot
    be overwritten by a later pass.
    """
    from backend.services.mission_composition import intent_interpreter as interpreter_module

    selection = semantic_selection
    if selection is None:
        selection = build_semantic_selection(
            instruction=normalize_interpretation_source(instruction, spelling_enabled=spelling_enabled).normalized,
            requested_outcomes=(),
            selected_job_keys=(),
        )
    current = interpreter_module._interpret_instruction_pass(
        instruction,
        profile_context=profile_context,
        spelling_enabled=spelling_enabled,
        fuzzy_enabled=fuzzy_enabled,
        semantic_selection=selection,
    )

    history = [
        InterpretationPassTrace(
            pass_number=1,
            requested_outcomes=tuple(current.requested_outcomes),
            concept_ids=selection.concepts,
            decision="initial",
            reason="initial_interpretation",
        )
    ]
    current_signature = (_material_intent_signature(current), _semantic_selection_signature(selection))
    seen = {current_signature}
    accepted_hints: frozenset[str] = frozenset()
    accepted_withdrawals: frozenset[str] = frozenset()
    accepted_proposals: list[FeedbackProposal] = []
    stop_reason = "converged"
    initial_conflicts = selection.conflicts
    providers = tuple(feedback_providers)
    for pass_number in range(2, _MAX_INTERPRETATION_PASSES + 1):
        # The lattice consumes candidate meaning without checking for jobs that
        # cannot exist until the interpreter has finished.
        next_selection = build_semantic_selection(
            instruction=current.normalized_instruction,
            requested_outcomes=current.requested_outcomes,
            selected_job_keys=(),
            tenant_overrides=selection.tenant_overrides,
            tenant_override_conflicts=initial_conflicts,
            validate_job_bindings=False,
        )
        proposals: list[FeedbackProposal] = []
        try:
            # Revalidate the original accepted evidence, not just its outcome ID.
            if accepted_proposals:
                context = FeedbackContext(
                    instruction=instruction, pass_number=pass_number, intent=current, semantic_selection=next_selection
                )
                for proposal in accepted_proposals:
                    validated_hints(proposal, context=context)
            hints, withdrawals, contributor_ids = _collect_feedback(
                instruction=instruction,
                pass_number=pass_number,
                intent=current,
                selection=next_selection,
                providers=providers,
                proposal_receipts=proposals,
            )
        except (FeedbackContractError, ValueError):
            history.append(
                InterpretationPassTrace(
                    pass_number=pass_number,
                    requested_outcomes=tuple(current.requested_outcomes),
                    concept_ids=next_selection.concepts,
                    decision="rejected",
                    reason="feedback_contract_rejected",
                )
            )
            stop_reason = "rejected"
            break
        next_selection_signature = _semantic_selection_signature(next_selection)
        if not hints and not withdrawals and next_selection_signature == current_signature[1]:
            break
        # A future interpreter module must not smuggle invalid nested state
        # through a model_copy or in-place mutation before guard comparison.
        try:
            candidate = interpreter_module._interpret_instruction_pass(
                instruction,
                profile_context=profile_context,
                spelling_enabled=spelling_enabled,
                fuzzy_enabled=fuzzy_enabled,
                semantic_selection=next_selection,
                semantic_outcome_hints=accepted_hints | hints,
                semantic_outcome_withdrawals=accepted_withdrawals | withdrawals,
            )
            candidate = MissionIntent.model_validate(candidate.model_dump(mode="python"))
        except ValueError:
            history.append(
                InterpretationPassTrace(
                    pass_number=pass_number,
                    requested_outcomes=tuple(current.requested_outcomes),
                    concept_ids=next_selection.concepts,
                    feedback_hints=tuple(sorted(hints)),
                    feedback_provider_ids=contributor_ids,
                    decision="rejected",
                    reason="invalid_feedback_candidate",
                )
            )
            stop_reason = "rejected"
            break
        signature = (_material_intent_signature(candidate), next_selection_signature)
        rejection = ""
        if _source_contract_changed(current, candidate):
            rejection = "source_or_authority_contract_changed"
        elif set(current.requested_outcomes).difference(candidate.requested_outcomes) != set(withdrawals):
            rejection = "withdrawal_not_applied" if withdrawals else "existing_outcome_removed"
        elif (accepted_withdrawals | withdrawals).intersection(candidate.requested_outcomes):
            rejection = "withdrawn_outcome_reintroduced"
        elif (
            withdrawals and set(candidate.requested_outcomes) != (set(current.requested_outcomes) - withdrawals) | hints
        ):
            rejection = "unrelated_outcome_changed"
        elif current.interpretation_ready and not candidate.interpretation_ready and not withdrawals:
            rejection = "readiness_regressed"
        elif not (accepted_hints | hints).issubset(set(candidate.requested_outcomes)):
            rejection = "feedback_not_grounded"
        elif signature != current_signature and signature in seen:
            rejection = "repeated_interpretation"
            stop_reason = "cycle"
        reason = (
            "source_grounded_outcome_withdrawal"
            if withdrawals
            else "fixed_point"
            if signature == current_signature
            else ("semantic_context_updated" if signature[0] == current_signature[0] else "new_semantic_information")
        )
        history.append(
            InterpretationPassTrace(
                pass_number=pass_number,
                requested_outcomes=tuple(candidate.requested_outcomes),
                concept_ids=next_selection.concepts,
                feedback_hints=tuple(sorted(hints)),
                feedback_provider_ids=contributor_ids,
                decision="rejected" if rejection else "accepted",
                reason=rejection or reason,
            )
        )
        if rejection:
            if stop_reason != "cycle":
                stop_reason = "rejected"
            break
        if signature == current_signature:
            stop_reason = "converged"
            break
        accepted_hints |= hints
        accepted_withdrawals |= withdrawals
        accepted_proposals.extend(proposal for proposal in proposals if set(proposal.outcome_hints) & hints)
        current_signature = signature
        seen.add(signature)
        current = candidate
        selection = next_selection
    else:
        stop_reason = "pass_limit"
    # Revalidate the complete nested intent contract, not just the new trace.
    # Pydantic model_copy(update=...) skips validation of updated fields.
    return MissionIntent.model_validate(
        {
            **current.model_dump(mode="python"),
            "interpretation_passes": [item.model_dump(mode="python") for item in history],
            "interpretation_stop_reason": stop_reason,
        }
    )
