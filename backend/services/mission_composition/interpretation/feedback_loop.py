"""Bounded feedback for the existing mission interpreter.

No job selection, execution authority, persistence, or failure evaluation lives here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from backend.services.mission_composition.contracts import InterpretationPassTrace, MissionIntent
from backend.services.mission_composition.interpretation.feedback_contract import (
    FeedbackContext,
    FeedbackContractError,
    FeedbackProposal,
    FeedbackProvider,
    validated_hints,
)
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
# Source-derived scope and authority must remain owned by the initial pass.
# Keep this tuple explicit and regression-probed when MissionIntent evolves.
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
)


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

    hints = _semantic_outcome_feedback(
        context.instruction,
        context.semantic_selection,
        context.intent,
    )
    normalized = normalize_concept_text(context.instruction)
    source = next(
        (term for term in ("lead quality", "qualification") if term in normalized),
        None,
    )
    return FeedbackProposal(
        provider_id="builtin.qualification",
        provider_version="1.0.0",
        outcome_hints=tuple(sorted(hints)),
        source_text=source if hints else None,
        evidence_concept_id="qualification" if hints else None,
    )


def _collect_feedback(
    *,
    instruction: str,
    pass_number: int,
    intent: MissionIntent,
    selection: SemanticSelection,
    providers: tuple[FeedbackProvider, ...],
) -> tuple[frozenset[str], tuple[str, ...]]:
    """Validate builtin and opt-in providers before passing hints to the core."""

    context = FeedbackContext(
        instruction=instruction,
        pass_number=pass_number,
        intent=intent.model_copy(deep=True),
        semantic_selection=selection.model_copy(deep=True),
    )
    proposals: list[FeedbackProposal] = [_builtin_qualification_proposal(context)]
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
    provider_ids: set[str] = set()
    contributing: set[str] = set()
    for proposal in proposals:
        if proposal.provider_id in provider_ids:
            raise FeedbackContractError("feedback_duplicate_provider")
        provider_ids.add(proposal.provider_id)
        candidate_hints = validated_hints(proposal, context=context)
        novel = candidate_hints.difference(intent.requested_outcomes)
        if novel:
            contributing.add(proposal.provider_id)
            merged.update(novel)
    # Providers may repeat already accepted hints without causing cycles.
    return frozenset(merged), tuple(sorted(contributing))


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
            instruction=instruction,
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
    seen = {(tuple(current.requested_outcomes), tuple(selection.concepts))}
    stop_reason = "converged"
    initial_conflicts = selection.conflicts
    providers = tuple(feedback_providers)
    for pass_number in range(2, _MAX_INTERPRETATION_PASSES + 1):
        # The lattice consumes candidate meaning without checking for jobs that
        # cannot exist until the interpreter has finished.
        next_selection = build_semantic_selection(
            instruction=instruction,
            requested_outcomes=current.requested_outcomes,
            selected_job_keys=(),
            tenant_overrides=selection.tenant_overrides,
            tenant_override_conflicts=initial_conflicts,
            validate_job_bindings=False,
        )
        try:
            hints, contributor_ids = _collect_feedback(
                instruction=instruction,
                pass_number=pass_number,
                intent=current,
                selection=next_selection,
                providers=providers,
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
        concepts_changed = set(next_selection.concepts) != set(selection.concepts)
        if not hints and not concepts_changed:
            break
        candidate = interpreter_module._interpret_instruction_pass(
            instruction,
            profile_context=profile_context,
            spelling_enabled=spelling_enabled,
            fuzzy_enabled=fuzzy_enabled,
            semantic_selection=next_selection,
            semantic_outcome_hints=hints,
        )
        # A future interpreter module must not smuggle invalid nested state
        # through a model_copy or in-place mutation before guard comparison.
        try:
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
        signature = (tuple(candidate.requested_outcomes), tuple(next_selection.concepts))
        rejection = ""
        if signature in seen:
            rejection = "repeated_interpretation"
            stop_reason = "cycle"
        elif not hints.issubset(set(candidate.requested_outcomes)):
            rejection = "feedback_not_grounded"
        elif not set(current.requested_outcomes).issubset(candidate.requested_outcomes):
            rejection = "existing_outcome_removed"
        elif current.interpretation_ready and not candidate.interpretation_ready:
            rejection = "readiness_regressed"
        elif _source_contract_changed(current, candidate):
            rejection = "source_or_authority_contract_changed"
        history.append(
            InterpretationPassTrace(
                pass_number=pass_number,
                requested_outcomes=tuple(candidate.requested_outcomes),
                concept_ids=next_selection.concepts,
                feedback_hints=tuple(sorted(hints)),
                feedback_provider_ids=contributor_ids,
                decision="rejected" if rejection else "accepted",
                reason=rejection or "new_semantic_information",
            )
        )
        if rejection:
            if stop_reason != "cycle":
                stop_reason = "rejected"
            break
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
