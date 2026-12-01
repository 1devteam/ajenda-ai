"""Typed, non-authoritative extension contract for interpreter feedback.

Providers can *suggest* canonical outcomes with source-grounded evidence.
They cannot select jobs, grant authority, persist state, or mutate the
interpreter's source-derived contracts. Providers are supplied explicitly.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from backend.services.mission_composition.contracts import CANONICAL_OUTCOMES, MissionIntent
from backend.services.mission_composition.semantic_lattice.definitions import SemanticSelection, normalize_concept_text


class FeedbackContext(BaseModel):
    """Read-only snapshot given to one provider on an interpretation pass."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = Field(default=1, ge=1, le=1)
    instruction: str = Field(min_length=1, max_length=8000)
    pass_number: int = Field(ge=2, le=3)
    intent: MissionIntent
    semantic_selection: SemanticSelection


class FeedbackProposal(BaseModel):
    """One provider's advisory suggestions, never an execution grant."""

    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    schema_version: int = Field(default=1, ge=1, le=1)
    provider_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$", max_length=100)
    provider_version: str = Field(pattern=r"^[1-9][0-9]*[.][0-9]+[.][0-9]+$", max_length=40)
    outcome_hints: tuple[str, ...] = Field(default=(), max_length=10)
    source_text: str | None = Field(default=None, max_length=500)
    evidence_concept_id: str | None = Field(default=None, max_length=120)
    grants_execution_authority: bool = Field(default=False)


@runtime_checkable
class FeedbackProvider(Protocol):
    """Stateless, synchronous provider; no runtime or composition dependencies."""

    def propose(self, context: FeedbackContext) -> FeedbackProposal:
        """Return an evidence-grounded, non-authoritative proposal."""


class FeedbackContractError(ValueError):
    """A provider breached its declared versioned input/output contract."""


def validated_hints(
    proposal: FeedbackProposal,
    *,
    context: FeedbackContext,
) -> frozenset[str]:
    """Validate provider output without trusting its declared authority or source."""

    if proposal.grants_execution_authority:
        raise FeedbackContractError("feedback_must_not_grant_execution_authority")
    if not proposal.outcome_hints:
        return frozenset()
    if not proposal.source_text or not proposal.evidence_concept_id:
        raise FeedbackContractError("feedback_missing_provenance")
    if (
        normalize_concept_text(proposal.source_text)
        not in normalize_concept_text(context.instruction)
    ):
        raise FeedbackContractError("feedback_source_not_in_instruction")
    if proposal.evidence_concept_id not in context.semantic_selection.concepts:
        raise FeedbackContractError("feedback_concept_not_grounded")
    if len(proposal.outcome_hints) != len(set(proposal.outcome_hints)):
        raise FeedbackContractError("feedback_duplicate_hints")
    for hint in proposal.outcome_hints:
        if hint not in CANONICAL_OUTCOMES:
            raise FeedbackContractError("feedback_unknown_canonical_outcome")
    return frozenset(proposal.outcome_hints)
