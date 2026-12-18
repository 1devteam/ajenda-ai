"""Tenant-private semantic overlays for the modular semantic lattice.

Tenant terminology is an interpretation aid only.  This module deliberately
does not mutate shared definitions or select executable jobs.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.services.mission_composition.semantic_lattice.definitions import (
    ALL_SEMANTIC_CONCEPTS,
    SHARED_BUSINESS_CONCEPTS_BY_ID,
    SemanticSelection,
    TenantSemanticOverride,
    normalize_concept_text,
    resolve_shared_concept,
)
from backend.services.ontology.evidence_lineage import (
    EvidenceLineage,
    EvidenceLineageResolution,
    EvidenceOriginType,
)


def resolve_tenant_aliases(
    overrides: Iterable[TenantSemanticOverride],
    initial_conflicts: Iterable[str] = (),
) -> tuple[tuple[TenantSemanticOverride, ...], dict[str, str], tuple[str, ...]]:
    """Validate tenant aliases without changing shared vocabulary.

    Returns the immutable override tuple, normalized alias map, and
    deterministic conflict list.  Unknown concepts and collisions fail closed
    as semantic conflicts; they never become runtime authority.
    """

    items = tuple(overrides)
    aliases: dict[str, str] = {}
    conflicts = [str(item) for item in initial_conflicts]
    shared_aliases = {
        normalize_concept_text(value): concept.concept_id
        for concept in ALL_SEMANTIC_CONCEPTS
        for value in (concept.concept_id, concept.display_name, *concept.aliases)
    }
    for override in items:
        if override.concept_id not in SHARED_BUSINESS_CONCEPTS_BY_ID:
            conflicts.append(f"tenant semantic override references unknown concept: {override.concept_id}")
            continue
        for alias in override.aliases:
            normalized = normalize_concept_text(alias)
            shared_concept_id = shared_aliases.get(normalized)
            if shared_concept_id is not None and shared_concept_id != override.concept_id:
                conflicts.append(
                    f"tenant semantic alias conflict: {normalized!r} maps to shared concept "
                    f"{shared_concept_id} and tenant concept {override.concept_id}"
                )
                continue
            prior = aliases.get(normalized)
            if prior is not None and prior != override.concept_id:
                conflicts.append(
                    f"tenant semantic alias conflict: {normalized!r} maps to {prior} and {override.concept_id}"
                )
                continue
            aliases[normalized] = override.concept_id
    return items, aliases, tuple(dict.fromkeys(conflicts))


def matched_tenant_terms(selection: SemanticSelection, concept_id: str) -> tuple[str, ...]:
    """Exact conflict-free private terms recognized by the canonical resolver."""
    if selection.conflicts or concept_id not in selection.concepts:
        return ()
    _, aliases, conflicts = resolve_tenant_aliases(selection.tenant_overrides)
    if conflicts:
        return ()
    return tuple(
        sorted(
            alias for alias, concept in aliases.items() if concept == concept_id and alias in selection.matched_terms
        )
    )


class TerminologyObservation(BaseModel):
    """An immutable observed definition with source lineage and tenant scope."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: str = Field(min_length=1, max_length=240)
    source_text: str = Field(min_length=1, max_length=500)
    lineage: EvidenceLineage
    supersedes: tuple[str, ...] = ()
    grants_execution_authority: Literal[False] = False


class TerminologyRelationCandidate(BaseModel):
    """Inspectable projection of teaching evidence, not an applied override."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    alias: str
    concepts: tuple[str, ...]
    independent_sources: int
    status: Literal["provisional", "candidate", "contested", "unresolved"]
    supporting_evidence_ids: tuple[str, ...]
    derived_evidence_ids: tuple[str, ...] = ()
    override_candidate: TenantSemanticOverride | None = None
    grants_execution_authority: Literal[False] = False


class TerminologyCandidateProjection(BaseModel):
    """Pure current candidate relationships over immutable observed history."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: str
    relations: tuple[TerminologyRelationCandidate, ...]
    retired_evidence_ids: tuple[str, ...]
    unrecognized_evidence_ids: tuple[str, ...]
    grants_execution_authority: Literal[False] = False


def _primary_definition(observation: TerminologyObservation) -> bool:
    """Only independently supplied, fully resolved source records teach directly."""
    lineage = observation.lineage
    return (
        lineage.origin_type == EvidenceOriginType.SOURCE_OBSERVATION
        and lineage.resolution == EvidenceLineageResolution.KNOWN
        and lineage.source_identity is not None
        and not lineage.parent_evidence_ids
        and not lineage.ancestor_evidence_ids
        and set(lineage.root_evidence_ids).issubset({lineage.artifact_evidence_id})
    )


def project_terminology_candidates(
    observations: Iterable[TerminologyObservation],
    *,
    tenant_id: str,
    minimum_independent_sources: int,
) -> TerminologyCandidateProjection:
    """Recompute candidate alias relations from explicit immutable teaching.

    This belongs to the semantic overlay owner and performs no persistence,
    profile application, commercial-outcome qualification or runtime decision.
    The evidence requirement is supplied by its caller; no production threshold
    is implied. A source may revise its own statement, not other sources.
    """
    from backend.services.mission_composition.interpretation.lexical import terminology_definition

    if minimum_independent_sources < 1 or not tenant_id.strip():
        raise ValueError("positive source requirement and tenant identity required")
    by_id: dict[str, TerminologyObservation] = {}
    parsed: dict[str, tuple[str, str | None]] = {}
    unrecognized: set[str] = set()
    for observation in observations:
        if observation.tenant_id != tenant_id:
            raise ValueError("terminology observation belongs to another tenant")
        ident = observation.lineage.artifact_evidence_id
        previous = by_id.get(ident)
        if previous is not None and previous != observation:
            raise ValueError("conflicting terminology artifact identity")
        by_id[ident] = observation
        definition = terminology_definition(observation.source_text)
        if definition is None:
            unrecognized.add(ident)
            continue
        alias, term = definition
        concept = resolve_shared_concept(term)
        parsed[ident] = (alias, concept.concept_id if concept else None)
        if concept is None:
            unrecognized.add(ident)

    # Supersession is source-local and must be explicit. Unknown/non-primary
    # observations cannot retire evidence or promote a relation.
    edges: dict[str, tuple[str, ...]] = {}
    for ident, observation in by_id.items():
        if not observation.supersedes:
            continue
        if ident not in parsed or parsed[ident][1] is None or not _primary_definition(observation):
            raise ValueError("supersession requires a resolved primary definition")
        for prior_id in observation.supersedes:
            old = by_id.get(prior_id)
            if (
                old is None
                or prior_id not in parsed
                or prior_id == ident
                or parsed[prior_id][0] != parsed[ident][0]
                or not _primary_definition(old)
                or old.lineage.source_identity != observation.lineage.source_identity
            ):
                raise ValueError("supersession must refer to the same source and term")
        edges[ident] = tuple(sorted(set(observation.supersedes)))

    # Iterative traversal, so a long valid history is not recursion-limited.
    visited: set[str] = set()
    visiting: set[str] = set()
    for root in edges:
        if root in visited:
            continue
        stack = [(root, False)]
        while stack:
            node, closed = stack.pop()
            if closed:
                visiting.remove(node)
                visited.add(node)
                continue
            if node in visited:
                continue
            if node in visiting:
                raise ValueError("terminology supersession cycle")
            visiting.add(node)
            stack.append((node, True))
            stack.extend((child, False) for child in edges.get(node, ()))
    retired = {prior for predecessors in edges.values() for prior in predecessors}
    primary: dict[str, list[tuple[str, str | None, TerminologyObservation]]] = defaultdict(list)
    derived: dict[str, list[str]] = defaultdict(list)
    for ident, (alias, concept_id) in parsed.items():
        observation = by_id[ident]
        lineage = observation.lineage
        if ident in retired or retired.intersection((*lineage.root_evidence_ids, *lineage.ancestor_evidence_ids)):
            continue
        if _primary_definition(observation):
            primary[alias].append((ident, concept_id, observation))
        else:
            derived[alias].append(ident)

    relations = []
    for alias in sorted(primary.keys() | derived.keys()):
        rows = primary[alias]
        concepts = tuple(sorted({concept for _, concept, _ in rows if concept is not None}))
        source_count = len({record.lineage.source_identity for _, concept, record in rows if concept is not None})
        supporting = tuple(sorted(ident for ident, _, _ in rows))
        status: Literal["provisional", "candidate", "contested", "unresolved"] = "provisional"
        candidate = None
        if len(concepts) > 1:
            status = "contested"
        elif any(concept is None for _, concept, _ in rows) or not concepts:
            status = "unresolved"
        elif source_count >= minimum_independent_sources:
            digest = hashlib.sha256(
                "\n".join(by_id[ident].model_dump_json() for ident in supporting).encode()
            ).hexdigest()
            proposed = TenantSemanticOverride(
                concept_id=concepts[0],
                aliases=(alias,),
                source_reference="terminology_candidate:" + digest,
                version="1.0.0",
            )
            _, _, collisions = resolve_tenant_aliases((proposed,))
            if collisions:
                status = "contested"
            else:
                status = "candidate"
                candidate = proposed
        relations.append(
            TerminologyRelationCandidate(
                alias=alias,
                concepts=concepts,
                independent_sources=source_count,
                status=status,
                supporting_evidence_ids=supporting,
                derived_evidence_ids=tuple(sorted(derived[alias])),
                override_candidate=candidate,
            )
        )
    return TerminologyCandidateProjection(
        tenant_id=tenant_id,
        relations=tuple(relations),
        retired_evidence_ids=tuple(sorted(retired)),
        unrecognized_evidence_ids=tuple(sorted(unrecognized)),
    )
