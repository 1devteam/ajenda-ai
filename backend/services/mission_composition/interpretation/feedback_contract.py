"""Typed, non-authoritative extension contract for interpreter feedback.

Providers can *suggest* canonical outcomes with source-grounded evidence.
They cannot select jobs, grant authority, persist state, or mutate the
interpreter's source-derived contracts. Providers are supplied explicitly.
"""

from __future__ import annotations

import re
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from backend.services.mission_composition.contracts import CANONICAL_OUTCOMES, MissionIntent
from backend.services.mission_composition.semantic_lattice.definitions import SemanticSelection, normalize_concept_text
from backend.services.mission_composition.semantic_lattice.tenant_overlays import resolve_tenant_aliases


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

    schema_version: int = Field(default=1, ge=1, le=1)
    provider_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$", max_length=100)
    provider_version: str = Field(pattern=r"^[1-9][0-9]*[.][0-9]+[.][0-9]+$", max_length=40)
    outcome_hints: tuple[str, ...] = Field(default=(), max_length=10)
    source_text: str | None = Field(default=None, max_length=500)
    evidence_concept_id: str | None = Field(default=None, max_length=120)
    grants_execution_authority: Literal[False] = False


@runtime_checkable
class FeedbackProvider(Protocol):
    """Stateless, synchronous provider; no runtime or composition dependencies."""

    def propose(self, context: FeedbackContext) -> FeedbackProposal:
        """Return an evidence-grounded, non-authoritative proposal."""


class FeedbackContractError(ValueError):
    """A provider breached its declared versioned input/output contract."""


def _contains_phrase(text: str, phrase: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text) is not None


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
    source = normalize_concept_text(proposal.source_text)
    if not source or not _contains_phrase(normalize_concept_text(context.instruction), source):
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
    return frozenset(proposal.outcome_hints)
