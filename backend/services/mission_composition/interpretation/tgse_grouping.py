"""Experimental grouping of existing canonical evidence; no execution authority."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from backend.services.mission_composition.contracts import MissionIntent, ObjectiveScope


class Evidence(Protocol):
    field_path: str
    normalized_value: str | None


Groups = dict[str, dict[str, dict[str, str]]]
KINDS = ("semantic_events", "semantic_edges", "comparison_relations")


def observations(evidence: Iterable[Evidence]) -> Iterable[tuple[str, str, str, str]]:
    for row in evidence:
        parts = row.field_path.split(".")
        if len(parts) == 3 and parts[0] in KINDS and row.normalized_value is not None:
            yield parts[0], parts[1], parts[2], row.normalized_value


def empty() -> Groups:
    return {kind: {} for kind in KINDS}


def group_evidence(evidence: Iterable[Evidence]) -> Groups | None:
    """Sequential reciprocal assembly; reject conflicting slot values."""
    groups = empty()
    for kind, identity, field, value in observations(evidence):
        fields = groups[kind].setdefault(identity, {})
        if field in fields and fields[field] != value:
            return None
        fields[field] = value
    return groups


# TGSE-036 realization: the existing interpretation grouping owner assembles
# source-linked contributions, using only the canonical interpreter and lexical
# reciprocal observation. It never selects actions or grants authority.
def reconstruct_objective_scopes(
    instruction: str, whole: MissionIntent, interpret_local: Callable[[str], MissionIntent]
) -> MissionIntent:
    import hashlib
    import re
    from functools import lru_cache
    from itertools import combinations

    from backend.services.mission_composition.contracts import ObjectiveScope
    from backend.services.mission_composition.intent_interpreter import _segment_clauses
    from backend.services.mission_composition.interpretation.lexical import (
        _CLAUSE_BOUNDARY,
        _missing_company_attributes,
        conditional_observations,
        crm_collection_observation,
        directive_text,
        express_crm_collection,
        partition_clause_polarity,
        quoted_spans,
    )

    def complete(intent: MissionIntent) -> bool:
        return bool(
            intent.interpretation_ready
            and intent.requested_outcomes
            and not (
                intent.ambiguity
                or intent.contradictions
                or intent.unmatched_material_clauses
                or intent.unmatched_material_units
                or intent.unsupported_outcomes
                or intent.semantic_evidence_omitted_count
            )
        )

    # Existing lexical owner recognizes literals, temporal/conditional and
    # policy relations. Do not independently decompose a linked operation.
    masked = directive_text(instruction)
    relationship_markers = {
        "temporal_operation_scope",
        "conditional_operation_scope",
        "comparison_scope",
        "reference_language_scope",
        "inbox_draft_scope",
    }
    if (
        relationship_markers.intersection(whole.context_requirements)
        or conditional_observations(instruction)
        or re.search(
            r"\b(?:if|unless|provided that|then|afterwards|subsequently|instead|together|respectively)\b", masked, re.I
        )
        or partition_clause_polarity(masked)[1]
    ):
        return whole

    # Use existing segmenter, preserving offsets against the immutable original.
    quoted = quoted_spans(instruction)
    if any(not span.closed for span in quoted):
        return whole
    chars = list(instruction)
    for span in quoted:
        chars[span.start : span.end] = "x" * (span.end - span.start)
    coarse = []
    begin = 0
    for boundary in _CLAUSE_BOUNDARY.finditer("".join(chars)):
        if re.fullmatch(r"[.!?;\n]+", boundary.group()):
            coarse.append((begin, boundary.start()))
            begin = boundary.end()
    coarse.append((begin, len(instruction)))
    spans = []
    for a, b in coarse:
        chunk = instruction[a:b]
        if not chunk.strip(" ,;"):
            continue
        end = a
        for piece in _segment_clauses(chunk):
            pos = instruction.find(piece, end, b)
            if pos < 0:
                return whole
            spans.append((pos, pos + len(piece)))
            end = pos + len(piece)
    if len(spans) < 2 or len(spans) > 10:
        return whole
    cuts = [i for i in range(1, len(spans)) if re.search(r"[.!?;\n]", instruction[spans[i - 1][1] : spans[i][0]])]

    def referenced(source: str) -> bool:
        return bool(
            re.search(
                r"\b(?:them|those|these|their|its|it|previous|above|that result|same results?|then|afterwards|subsequently)\b",
                directive_text(source),
                re.I,
            )
        )

    if complete(whole) and referenced(instruction):
        return whole

    @lru_cache(maxsize=64)
    def local(a: int, b: int) -> ObjectiveScope | None:
        start = 0 if a == 0 else spans[a][0]
        end = len(instruction) if b == len(spans) else spans[b - 1][1]
        source = instruction[start:end]
        canonical = source.strip()
        if a and referenced(source):
            return None
        intent = interpret_local(canonical)
        observed = crm_collection_observation(canonical)
        reconstructed = False
        # An attribute query has a required collection antecedent. The existing
        # lexical producer recognizes these attribute clauses independently;
        # a profile-only outcome cannot consume one just because global coverage
        # claimed it was recognized.
        if any(_missing_company_attributes(part) for part in _segment_clauses(canonical)) and observed is None:
            return None
        # The original CRM relationship may be recognized but scalar/payload
        # reconstruction is incomplete. Render via its actual reciprocal owner.
        if observed is not None and set(intent.requested_outcomes) == {"read_crm"}:
            if (
                not complete(intent)
                or intent.requested_quantity != observed.requested_quantity
                or not any(t.attributes == observed.canonical_attributes() for t in intent.target_entities)
            ):
                rendered = express_crm_collection(observed.canonical_attributes(), verb="Review")
                if rendered is None:
                    return None
                checked = crm_collection_observation(rendered)
                candidate = interpret_local(rendered)
                if (
                    checked is None
                    or checked.canonical_attributes() != observed.canonical_attributes()
                    or not complete(candidate)
                    or candidate.requested_quantity != observed.requested_quantity
                    or set(candidate.requested_outcomes) != set(intent.requested_outcomes)
                    or not any(t.attributes == observed.canonical_attributes() for t in candidate.target_entities)
                ):
                    return None
                canonical, intent, reconstructed = rendered, candidate, True
        if not complete(intent):
            return None
        # A multi-sentence group cannot use global readiness to stand in for
        # independently unaccounted material. Existing whole-source CRM relation
        # or an actual independently interpreted local group is the witness.
        if any(a < k < b for k in cuts) and observed is None:
            return None
        if referenced(canonical) and a:
            return None
        identity = hashlib.sha256(f"{start}:{end}:{source}".encode()).hexdigest()[:24]
        return ObjectiveScope(
            scope_id="scope-" + identity,
            start=start,
            end=end,
            source_text=source,
            canonical_instruction=canonical,
            intent=intent,
            reconstructed=reconstructed,
        )

    preserved_relationship = False

    def partition(boundaries: Sequence[int]) -> tuple[ObjectiveScope, ...] | None:
        nonlocal preserved_relationship
        candidates = [local(a, b) for a, b in zip([0, *boundaries], [*boundaries, len(spans)], strict=True)]
        out: list[ObjectiveScope] = [x for x in candidates if x is not None]
        if len(out) != len(candidates):
            return None
        # Consult the existing declarative job/dependency owner, without ability
        # selection or governance. A proposed split is not independent when a
        # local scope has to expand a prerequisite explicitly owned elsewhere.
        # Repeated independently requested jobs remain distinct, not deduplicated.
        from backend.services.mission_composition.capability_resolver import route_jobs_for_intent

        job_sets = [route_jobs_for_intent(scope.intent) for scope in out]
        explicit = [
            {job.job_key for job in jobs if set(job.supported_outcomes).intersection(scope.intent.requested_outcomes)}
            for scope, jobs in zip(out, job_sets, strict=True)
        ]
        for index, jobs in enumerate(job_sets):
            elsewhere = set().union(*(keys for other, keys in enumerate(explicit) if other != index))
            if any(job.job_key in elsewhere and job.job_key not in explicit[index] for job in jobs):
                if complete(whole):
                    preserved_relationship = True
                return None
        # A complete native whole with disjoint jobs and no local population,
        # target, temporal or context material lost does not need a second
        # representation to execute. Preserve its established consumer contract.
        if complete(whole):
            outcome_sets = [set(scope.intent.requested_outcomes) for scope in out]
            job_keys = [job.job_key for group in job_sets for job in group]
            if (
                len(job_keys) == len(set(job_keys))
                and set().union(*outcome_sets) == set(whole.requested_outcomes)
                and whole.requested_quantity is None
                and not whole.target_entities
                and not whole.timing_constraints
                and all(
                    scope.intent.requested_quantity is None
                    and not scope.intent.target_entities
                    and not scope.intent.timing_constraints
                    and scope.intent.context_requirements == whole.context_requirements
                    for scope in out
                )
            ):
                preserved_relationship = True
                return None
        # Connective gaps can never contain unclaimed material.
        prev = 0
        for scope in out:
            if re.fullmatch(r"(?:(?:\s|[,.;!?])+|\band\b)*", instruction[prev : scope.start], re.I) is None:
                return None
            prev = scope.end
        return tuple(out)

    def apply(scopes: tuple[ObjectiveScope, ...], status: Literal["complete", "partial"]) -> MissionIntent:
        reasons = list(
            dict.fromkeys(
                [
                    *whole.interpretation_readiness_reasons,
                    "independent_objective_scopes"
                    if status == "complete"
                    else "partially_reconstructed_objective_scopes",
                ]
            )
        )
        # Do not claim the old aggregate intent is ready. Each scoped intent is
        # independently complete; planner and acceptance own execution readiness.
        return whole.model_copy(
            update={
                "objective_scopes": scopes,
                "objective_scope_status": status,
                "interpretation_ready": False,
                "interpretation_readiness_reasons": reasons[:20],
            }
        )

    # Exact punctuation-separated independent complete contributions take priority.
    if cuts:
        found = partition(cuts)
        if found and len(found) > 1:
            return apply(found, "complete")
    # If the whole is genuinely qualified, retain it. CRM's existing lexical
    # observation is the stronger relationship witness for a CRM-only operation.
    observed_whole = crm_collection_observation(instruction)
    if complete(whole) and (observed_whole is not None or not cuts):
        # A coordinated joined independent request can have global ready while
        # losing a source count. Explore only a unique cover whose local semantic
        # outcomes really differ or whose independent typed scope differs.
        if observed_whole is not None:
            return whole
    matches: list[tuple[ObjectiveScope, ...]] = []
    for k in range(1, min(3, len(spans) - 1) + 1):
        matches = []
        for cut_points in combinations(range(1, len(spans)), k):
            if local.cache_info().misses >= 64:
                break
            group = partition(cut_points)
            if group is not None:
                matches.append(group)
                if len(matches) > 1:
                    break
        if len(matches) == 1:
            # Avoid splitting a native valid single outcome into fragments with
            # no additional independent scope, preserving existing joint reads.
            if (
                len(
                    {
                        (
                            tuple(s.intent.requested_outcomes),
                            s.intent.requested_quantity,
                            tuple(str(t.model_dump(mode="json")) for t in s.intent.target_entities),
                        )
                        for s in matches[0]
                    }
                )
                > 1
            ):
                return apply(matches[0], "complete")
            return whole
        if len(matches) > 1:
            break
        if local.cache_info().misses >= 64:
            break
    if preserved_relationship:
        return whole
    # A partial reconstruction must never replace a complete native relationship.
    # Keep the independent observations diagnostic only when the whole is incomplete.
    if cuts and not complete(whole):
        known = tuple(x for a, b in zip([0, *cuts], [*cuts, len(spans)], strict=True) if (x := local(a, b)) is not None)
        if known and len(known) < len(cuts) + 1:
            return apply(known, "partial")
    return whole
