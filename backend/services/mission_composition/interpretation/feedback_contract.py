"""Typed, non-authoritative extension contract for interpreter feedback.

Providers can *suggest* canonical outcomes with source-grounded evidence.
They cannot select jobs, grant authority, persist state, or mutate the
interpreter's source-derived contracts. Providers are supplied explicitly.
"""

from __future__ import annotations

import re
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.services.mission_composition.contracts import CANONICAL_OUTCOMES, MissionIntent
from backend.services.mission_composition.interpretation.normalize import verified_normalization
from backend.services.mission_composition.semantic_lattice.definitions import SemanticSelection, normalize_concept_text
from backend.services.mission_composition.semantic_lattice.tenant_overlays import (
    matched_tenant_terms,
    resolve_tenant_aliases,
)


class FeedbackContext(BaseModel):
    """Read-only snapshot given to one provider on an interpretation pass."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    instruction: str = Field(min_length=1, max_length=8000)
    pass_number: int = Field(ge=2, le=3)
    intent: MissionIntent
    semantic_selection: SemanticSelection


class FeedbackProposal(BaseModel):
    """One provider's advisory suggestions, never an execution grant."""

    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    schema_version: int = Field(default=1, ge=1, le=2)
    provider_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$", max_length=100)
    provider_version: str = Field(pattern=r"^[1-9][0-9]*[.][0-9]+[.][0-9]+$", max_length=40)
    outcome_hints: tuple[str, ...] = Field(default=(), max_length=10)
    outcome_withdrawals: tuple[str, ...] = Field(default=(), max_length=10)
    source_text: str | None = Field(default=None, max_length=500)
    evidence_concept_id: str | None = Field(default=None, max_length=120)
    grants_execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def validate_revision_shape(self) -> FeedbackProposal:
        """Version 1 advises additions; version 2 is an explicit correction."""
        if self.schema_version == 1 and self.outcome_withdrawals:
            raise ValueError("withdrawals require feedback schema version 2")
        if self.schema_version == 2 and (
            not self.outcome_withdrawals or self.outcome_hints or not self.source_text or not self.evidence_concept_id
        ):
            raise ValueError("schema version 2 requires a source-grounded withdrawal only")
        return self


@runtime_checkable
class FeedbackProvider(Protocol):
    """Stateless, synchronous provider; no runtime or composition dependencies."""

    def propose(self, context: FeedbackContext) -> FeedbackProposal:
        """Return an evidence-grounded, non-authoritative proposal."""


class FeedbackContractError(ValueError):
    """A provider breached its declared versioned input/output contract."""


def _contains_phrase(text: str, phrase: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text) is not None


def feedback_language_source(context: FeedbackContext) -> str:
    """Read a normalized source only when bound to the original instruction."""
    if context.instruction != context.intent.raw_instruction:
        raise FeedbackContractError("feedback_raw_source_mismatch")
    verified = verified_normalization(
        context.instruction,
        context.intent.normalized_instruction,
        protect_identifiers=context.intent.interpreter_version in {"46", "47", "48", "49", "50"},
        contextual_correction=context.intent.interpreter_version in {"47", "48", "49", "50"},
        fragment_binding=context.intent.interpreter_version in {"49", "50"},
        named_crm_binding=context.intent.interpreter_version == "50",
    )
    if verified is None:
        raise FeedbackContractError("feedback_normalized_source_not_grounded")
    return verified.normalized


def grounded_qualification_terms(context: FeedbackContext) -> tuple[str, ...]:
    """Reciprocal lattice-to-lexical grounding of one existing outcome.

    Shared broad words such as fit and rank remain contextual evidence, not
    permission to qualify arbitrary entities. Private aliases must come from
    a validated tenant overlay and a currently matched qualification term.
    """
    return qualification_terms_for_selection(feedback_language_source(context), context.semantic_selection)


def qualification_concept_terms(selection: SemanticSelection) -> tuple[str, ...]:
    """Ground both polarities in the same matched, unambiguous concept terms."""
    if "qualification" not in selection.concepts or selection.conflicts:
        return ()
    terms = {"lead quality", "qualification"}
    terms.update(matched_tenant_terms(selection, "qualification"))
    return tuple(sorted(terms.intersection(selection.matched_terms)))


def qualification_terms_for_selection(instruction: str, selection: SemanticSelection) -> tuple[str, ...]:
    """Share the existing affirmative lattice grounding with canonical replay."""
    from backend.services.mission_composition.interpretation.lexical import affirmative_evaluation_terms

    return affirmative_evaluation_terms(instruction, qualification_concept_terms(selection))


def validated_hints(
    proposal: FeedbackProposal,
    *,
    context: FeedbackContext,
) -> frozenset[str]:
    """Validate provider output without trusting its declared authority or source."""

    if proposal.grants_execution_authority:
        raise FeedbackContractError("feedback_must_not_grant_execution_authority")
    if proposal.outcome_withdrawals and (proposal.schema_version != 2 or proposal.outcome_hints):
        raise FeedbackContractError("feedback_invalid_withdrawal_contract")
    if not proposal.outcome_hints:
        return frozenset()
    if not proposal.source_text or not proposal.evidence_concept_id:
        raise FeedbackContractError("feedback_missing_provenance")
    language = feedback_language_source(context)
    source = normalize_concept_text(proposal.source_text)
    if not source or not _contains_phrase(normalize_concept_text(language), source):
        raise FeedbackContractError("feedback_source_not_in_instruction")
    if proposal.evidence_concept_id not in context.semantic_selection.concepts:
        raise FeedbackContractError("feedback_concept_not_grounded")
    if len(proposal.outcome_hints) != len(set(proposal.outcome_hints)):
        raise FeedbackContractError("feedback_duplicate_hints")
    for hint in proposal.outcome_hints:
        if hint not in CANONICAL_OUTCOMES:
            raise FeedbackContractError("feedback_unknown_canonical_outcome")
    if any(hint != "qualify_prospects" for hint in proposal.outcome_hints):
        raise FeedbackContractError("feedback_unsupported_target")
    if proposal.evidence_concept_id != "qualification":
        raise FeedbackContractError("feedback_concept_target_mismatch")
    selection = context.semantic_selection
    concept = next((item for item in selection.concept_provenance if item.concept_id == "qualification"), None)
    if concept is None:
        raise FeedbackContractError("feedback_concept_not_grounded")
    aliases = {normalize_concept_text(term) for term in (concept.concept_id, concept.display_name, *concept.aliases)}
    if selection.tenant_overrides:
        _, tenant_aliases, _ = resolve_tenant_aliases(selection.tenant_overrides)
        aliases.update(alias for alias, concept_id in tenant_aliases.items() if concept_id == concept.concept_id)
    if not any(term and _contains_phrase(source, term) for term in aliases.intersection(selection.matched_terms)):
        raise FeedbackContractError("feedback_source_not_grounded_in_selection")
    from backend.services.mission_composition.interpretation.lexical import affirmative_evaluation_terms

    canonical_terms = qualification_terms_for_selection(language, selection)
    # A canonical affirmative request and a prohibition may coexist. Preserve
    # the contradiction as meaning; readiness and planning must still block
    # qualification. Provider-only extensions cannot introduce new work in
    # the presence of an explicit prohibition.
    terms = (
        canonical_terms
        if "qualify_prospects" in context.intent.forbidden_canonical_outcomes
        else affirmative_evaluation_terms(language, qualification_concept_terms(selection), include_audit=True)
    )
    if not any(_contains_phrase(source, term) for term in terms):
        raise FeedbackContractError("feedback_source_not_affirmative_operation")
    return frozenset(proposal.outcome_hints)


def validated_withdrawals(proposal: FeedbackProposal, *, context: FeedbackContext) -> frozenset[str]:
    """Accept only the exact independently re-derived corrective target set.

    A provider cannot retract meaning by confidence, repetition or authority.
    The existing canonical interpreter owns the source-to-outcome mapping.
    """
    from backend.services.mission_composition.intent_interpreter import qualification_withdrawal_targets
    from backend.services.mission_composition.interpretation.lexical import qualification_prohibition_spans

    if not proposal.outcome_withdrawals:
        return frozenset()
    if proposal.schema_version != 2 or proposal.outcome_hints or proposal.grants_execution_authority:
        raise FeedbackContractError("feedback_invalid_withdrawal_contract")
    if proposal.evidence_concept_id != "qualification" or "qualification" not in context.semantic_selection.concepts:
        raise FeedbackContractError("feedback_withdrawal_concept_not_grounded")
    language = feedback_language_source(context)
    spans = qualification_prohibition_spans(language, qualification_concept_terms(context.semantic_selection))
    if not proposal.source_text or proposal.source_text not in spans:
        raise FeedbackContractError("feedback_withdrawal_source_not_grounded")
    expected = qualification_withdrawal_targets(language, context.semantic_selection)
    expected = expected.intersection(context.intent.requested_outcomes)
    actual = frozenset(proposal.outcome_withdrawals)
    if (
        not expected
        or actual != expected
        or len(actual) != len(proposal.outcome_withdrawals)
        or "qualify_prospects" not in context.intent.forbidden_canonical_outcomes
    ):
        raise FeedbackContractError("feedback_withdrawal_not_grounded")
    return actual
