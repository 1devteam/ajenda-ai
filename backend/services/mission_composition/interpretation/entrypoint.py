"""Tenant-aware, non-authoritative canonical mission objective interpretation.

The structured routes keep their original typed action, approval and runtime
authority. This module depends only on semantic interpretation and profile
normalization, not mission composition, persistence or execution.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any, Literal

from backend.services.business_profile.record_sync import build_profile_brief
from backend.services.mission_composition.contracts import MissionIntent
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.feedback_contract import FeedbackProvider
from backend.services.mission_composition.interpretation.normalize import normalize_interpretation_source
from backend.services.mission_composition.interpretation.spelling import apply_spelling_candidates
from backend.services.mission_composition.semantic_lattice.resolver import build_semantic_selection
from backend.services.mission_composition.semantic_vocabulary import TenantSemanticOverride


def _profile_context(profile: Any) -> dict[str, Any]:
    if profile is None:
        return {}
    facts = getattr(profile, "approved_facts", None) or {}
    if not isinstance(facts, dict):
        return {}
    context: dict[str, Any] = {}
    for key in (
        "business_name",
        "company",
        "industry",
        "products_services",
        "target_customers",
        "differentiators",
        "description",
        "service_area",
        "operator_notes",
    ):
        value = facts.get(key)
        if isinstance(value, (str, list, tuple)) and value:
            context[key] = value.strip() if isinstance(value, str) else list(value)
        elif isinstance(value, dict) and value:
            context[key] = value
    # Feed the interpreter the same canonical vocabulary that runtime retrieval
    # emits; this prevents planner context from losing profile fields.
    normalized = build_profile_brief(
        approved_facts=facts,
        provenance=getattr(profile, "provenance", None),
    )["facts"]
    context.update(normalized)
    context["profile_id"] = str(getattr(profile, "id", ""))
    return context


def _tenant_semantic_overrides(profile: Any) -> tuple[tuple[TenantSemanticOverride, ...], tuple[str, ...]]:
    """Read approved tenant aliases without changing the shared vocabulary."""

    if profile is None:
        return (), ()
    facts = getattr(profile, "approved_facts", None) or {}
    if not isinstance(facts, dict) or "semantic_terminology_overrides" not in facts:
        return (), ()
    raw = facts.get("semantic_terminology_overrides")
    if not isinstance(raw, list):
        return (), ("tenant semantic terminology overrides must be a list",)

    profile_id = str(getattr(profile, "id", "unknown"))
    overrides: list[TenantSemanticOverride] = []
    conflicts: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            conflicts.append(f"tenant semantic override {index} must be an object")
            continue
        payload = dict(item)
        payload.setdefault("source_reference", f"business_profile:{profile_id}")
        payload.setdefault("version", "1.0.0")
        try:
            overrides.append(TenantSemanticOverride.model_validate(payload))
        except ValueError as exc:
            conflicts.append(f"tenant semantic override {index} is invalid: {str(exc)[:240]}")
    return tuple(overrides), tuple(conflicts)


def interpret_instruction_with_profile(
    instruction: str,
    *,
    profile: Any,
    feedback_providers: Iterable[FeedbackProvider] = (),
    reconstruct_scopes: bool = True,
) -> tuple[MissionIntent, tuple[TenantSemanticOverride, ...], tuple[str, ...]]:
    """Share the canonical interpreter input contract across mission entry points.

    Approved business terminology may inform meaning, but never grants an
    action or replaces the structured intake's explicit policies and limits.
    """
    overrides, override_conflicts = _tenant_semantic_overrides(profile)

    def interpret_local(source: str, *, use_feedback: bool = False) -> MissionIntent:
        concept_selection = build_semantic_selection(
            instruction=normalize_interpretation_source(source).normalized,
            requested_outcomes=(),
            selected_job_keys=(),
            tenant_overrides=overrides,
            tenant_override_conflicts=override_conflicts,
            validate_job_bindings=False,
        )
        return interpret_instruction(
            source,
            profile_context=_profile_context(profile),
            semantic_selection=concept_selection,
            feedback_providers=feedback_providers if use_feedback else (),
        )

    intent = interpret_local(instruction, use_feedback=True)
    if reconstruct_scopes and not override_conflicts:
        from backend.services.mission_composition.interpretation.tgse_grouping import reconstruct_objective_scopes

        intent = reconstruct_objective_scopes(instruction, intent, interpret_local)
        # Check source and round-trip validation before any consumer sees it.
        if intent.objective_scope_status is not None:
            intent = MissionIntent.model_validate(intent.model_dump(mode="json"))
    return intent, overrides, override_conflicts


def build_objective_interpretation_snapshot(
    instruction: str,
    *,
    profile: Any,
    source_kind: Literal["direct_intake", "vertical_template", "ability_action"],
    input_origin: Literal["user", "template", "generated_action"] = "user",
) -> dict[str, Any]:
    """Produce a typed, non-authoritative interpretation for a mission entry.

    This interprets the objective only. Structured action IDs, field values,
    approvals and explicit policy contracts stay owned by their source route.
    """
    intent, _, _ = interpret_instruction_with_profile(instruction, profile=profile)
    return {
        "schema_version": 1,
        "source_kind": source_kind,
        "input_origin": input_origin,
        "input_scope": "objective_only",
        "interpretation_usage": "diagnostic_only",
        "authority_class": "read_model",
        "grants_execution_authority": False,
        "intent": intent.model_dump(mode="json"),
    }


def optional_objective_interpretation_snapshot(
    instruction: str,
    *,
    source_kind: Literal["direct_intake", "vertical_template", "ability_action"],
    input_origin: Literal["user", "template", "generated_action"] = "user",
    profile: Any = None,
    profile_loader: Callable[[], Any] | None = None,
) -> dict[str, Any] | None:
    """Observe meaning without changing structured mission admission.

    This adapter belongs exclusively to diagnostic-only mission entrypoints.
    The canonical interpreter and freeform composition still surface failures
    normally. A failure to obtain optional profile context or interpret the
    objective cannot change a route's independently validated action grants,
    quota checks, or mission creation decision.
    """
    try:
        if profile_loader is not None:
            profile = profile_loader()
        return build_objective_interpretation_snapshot(
            instruction,
            profile=profile,
            source_kind=source_kind,
            input_origin=input_origin,
        )
    except Exception as exc:
        # Never log instruction text, tenant profile, or provider output.
        logging.getLogger(__name__).warning(
            "diagnostic_objective_interpretation_failed source_kind=%s error_type=%s",
            source_kind,
            type(exc).__name__,
        )
        return None


def _generated_language(fragment: str) -> str:
    """Use the ingestion spelling owner for generated grammar only.

    Caller must keep source-derived names, identifiers and values separate.
    No normalization of layout, no new vocabulary or execution authority.
    """
    corrected, _, _ = apply_spelling_candidates(fragment)
    return corrected


def reciprocal_material(intent: MissionIntent) -> dict[str, Any]:
    """Compare canonical meaning independently of wording and path telemetry.

    This retains all semantic contract fields, including exact attributes,
    policies, quantities, criteria, coverage and unresolved requirements.
    """
    material = intent.model_dump(
        mode="python",
        exclude={
            "raw_instruction",
            "normalized_instruction",
            "objective",
            "interpreted_clauses",
            "semantic_units",
            "minimum_field_confidence",
            "interpretation_evidence",
            "interpretation_passes",
            "interpretation_stop_reason",
            "components_available",
            "components_executed",
            "components_contributing",
            "components_active",
        },
    )
    # Preserve the source-bound scoped contribution while excluding incidental
    # local interpretation telemetry from the reciprocal material comparison.
    if intent.objective_scopes:
        material["objective_scopes"] = [
            {**scope.model_dump(mode="python", exclude={"intent"}), "intent": reciprocal_material(scope.intent)}
            for scope in intent.objective_scopes
        ]
    if intent.verified_result_target is not None:
        material["verified_result_selection"] = {
            "target": intent.verified_result_target,
            "minimum": 0,
            "predicate": "verified_identity_count_lt_target",
            "reference": "requested_population",
        }
    return material


def _reproduce_collection_meaning(intent: MissionIntent, *, profile: Any) -> str | None:
    """Qualify lexical composition against the existing interpretation contract."""
    from backend.services.mission_composition.interpretation.lexical import (
        crm_collection_observation,
        express_crm_collection,
    )

    if (
        not intent.interpretation_ready
        or intent.ambiguity
        or intent.contradictions
        or intent.unsupported_outcomes
        or intent.unmatched_material_clauses
        or intent.unmatched_material_units
        or intent.semantic_evidence_omitted_count
    ):
        return None
    target = intent.target_entities[0]
    source = crm_collection_observation(intent.normalized_instruction, policy_suffix=intent.interpreter_version == "50")
    if source is None or source.canonical_attributes() != target.attributes:
        return None
    if not source.relations and source.span.strip(" .!?") != intent.normalized_instruction.strip(" .!?"):
        return None
    original, _, _ = interpret_instruction_with_profile(intent.raw_instruction, profile=profile)
    if original != intent:
        return None
    # Render only canonical slots; try existing retrieval vocabulary, never
    # reuse the raw source as output. Reinterpret the whole expression.
    for verb in ("List", "Retrieve", "Review"):
        rendered = express_crm_collection(target.attributes, verb=verb)
        if rendered is None:
            continue
        if intent.interpreter_version == "50" and intent.forbidden_actions == ["gtm.email_send"]:
            rendered += " Do not send messages."
        if rendered == intent.normalized_instruction:
            continue
        replay, _, _ = interpret_instruction_with_profile(rendered, profile=profile)
        if reciprocal_material(replay) == reciprocal_material(intent):
            return rendered
    return None


def reproduce_understanding(intent: MissionIntent, *, profile: Any = None) -> str | None:
    """Experimental, non-authoritative reproduction of bounded canonical meaning.

    Render a bounded collection, prospect request, ordered-read chain or shared-metric comparison, using
    canonical observations and source-local text. No original prompt echo,
    inferred restrictions, execution grant, confirmation, or persistence.
    Abstain if the representation cannot account for the full request.
    """
    import re

    from backend.services.mission_composition.interpretation.lexical import (
        canonical_ordered_read_span,
        comparison_observations,
        resolved_temporal_source_terms,
        temporal_observations,
    )

    if intent.interpreter_version not in {
        "32",
        "33",
        "35",
        "36",
        "38",
        "39",
        "40",
        "41",
        "42",
        "43",
        "44",
        "45",
        "46",
        "47",
        "48",
        "49",
        "50",
    }:
        return None
    try:
        # Revalidate nested evidence even for mutated typed objects.
        intent = MissionIntent.model_validate(intent.model_dump(mode="python"))
    except ValueError:
        return None
    if (
        intent.interpreter_version in {"44", "45", "46", "47", "48", "49", "50"}
        and intent.requested_outcomes == ["read_crm"]
        and len(intent.target_entities) == 1
        and intent.target_entities[0].type == "company_collection"
    ):
        return _reproduce_collection_meaning(intent, profile=profile)
    if (
        intent.interpreter_version == "50"
        and intent.requested_outcomes == ["read_crm"]
        and len(intent.target_entities) == 1
        and intent.target_entities[0].type == "company"
        and intent.target_entities[0].attributes == {"connector": "hubspot", "research_mode": "crm_read"}
        and intent.target_entities[0].name
        and intent.interpretation_ready
        and not intent.ambiguity
        and not intent.contradictions
    ):
        original, _, _ = interpret_instruction_with_profile(intent.raw_instruction, profile=profile)
        if original != intent:
            return None
        for named_verb in ("Review", "Read"):
            rendered = f"{named_verb} the HubSpot CRM record for {intent.target_entities[0].name}."
            if rendered == intent.normalized_instruction:
                continue
            replay, _, _ = interpret_instruction_with_profile(rendered, profile=profile)
            if reciprocal_material(replay) == reciprocal_material(intent):
                return rendered
        return None
    if (
        intent.interpreter_version in {"43", "44", "45", "46", "47", "48", "49", "50"}
        and "research_prospects" in intent.requested_outcomes
    ):
        return _reproduce_prospect_understanding(intent, profile=profile)
    ordered = set(intent.context_requirements) == {"temporal_operation_scope"}
    verify_order = ordered and bool(intent.temporal_source_overrides or intent.target_entities)
    terms: tuple[tuple[str, str, str], ...] = ()
    if intent.temporal_source_overrides and (not ordered or profile is None):
        return None
    if verify_order:
        if (
            not intent.interpretation_ready
            or intent.unmatched_material_clauses
            or intent.unmatched_material_units
            or intent.timing_constraints
            or intent.semantic_evidence_omitted_count
        ):
            return None
        original, _, _ = interpret_instruction_with_profile(intent.raw_instruction, profile=profile)
        if original != intent:
            return None
        terms = resolved_temporal_source_terms(
            intent.language_source(), intent.normalized_instruction, intent.temporal_source_overrides
        )
    if profile is not None and not ordered:
        learned = _reproduce_learned_source_understanding(intent, profile=profile)
        if learned is not None:
            return learned
    if (
        intent.ambiguity
        or intent.contradictions
        or intent.unsupported_outcomes
        or intent.constraints
        or intent.effective_forbidden_actions()
        or (intent.target_entities and not verify_order)
        or intent.requested_quantity is not None
        or intent.qualification_quantity is not None
        or intent.deliverable_request is not None
        or intent.budget_limits is not None
        or any(
            getattr(intent, k).mode != "unknown"
            for k in ("send_policy", "contact_policy", "publish_policy", "write_policy")
        )
    ):
        return None
    from backend.services.mission_composition.interpretation.tgse_grouping import group_evidence

    groups = group_evidence(intent.interpretation_evidence)
    if groups is None:
        return None
    nodes, edges, comparisons = (groups[k] for k in ("semantic_events", "semantic_edges", "comparison_relations"))
    source = intent.normalized_instruction
    if set(intent.context_requirements) == {"temporal_operation_scope"} and edges and nodes and not comparisons:
        if any(set(edge) != {"before", "after"} for edge in edges.values()):
            return None
        successor = {}
        incoming = set()
        for edge in edges.values():
            a, b = edge["before"], edge["after"]
            if a not in nodes or b not in nodes or a in successor or b in incoming:
                return None
            successor[a] = b
            incoming.add(b)
        roots = set(nodes) - incoming
        if len(roots) != 1:
            return None
        chain = []
        key = next(iter(roots))
        while key not in chain:
            chain.append(key)
            if key not in successor:
                break
            key = successor[key]
        if len(chain) != len(nodes) or len(edges) != len(nodes) - 1:
            return None
        # All remaining text must be connective syntax. This is stricter than
        # merely checking the recognized outcomes; omitted clauses are not lost.
        remainder = list(source)
        outcome_map = {
            "mail": "read_email",
            "calendar": "read_calendar",
            "profile": "read_business_profile",
            "revenue": "read_revenue",
            "github": "read_github",
            "salesforce": "query_salesforce",
            "contacts": "read_contacts",
        }
        if {outcome_map.get(n["source"]) for n in nodes.values()} != set(intent.requested_outcomes):
            return None
        for key, n in nodes.items():
            match = re.fullmatch(r"e(\d+)_(\d+)", key)
            if not match:
                return None
            left, right = map(int, match.groups())
            if source[left:right] != n["span"]:
                return None
            remainder[left:right] = " " * (right - left)
        if re.sub(
            r"\b(?:first|then|next|subsequently|afterwards|after|before)\b|[\s,.;!?]",
            "",
            "".join(remainder),
            flags=re.I,
        ):
            return None
        # Entity extraction records an explicit sender as a recipient-shaped
        # target. Only a literal from-address on a mail event is covered here;
        # no recipient is inferred and no send operation is introduced.
        if intent.target_entities and any(
            entity.type != "recipient"
            or not entity.email
            or entity.provenance != "explicit"
            or not any(
                n["source"] == "mail" and re.search(r"\bfrom\s+" + re.escape(entity.email) + r"\b", n["span"], re.I)
                for n in nodes.values()
            )
            for entity in intent.target_entities
        ):
            return None
        pieces = []
        expected = []
        for key in chain:
            span = canonical_ordered_read_span(nodes[key]["span"], terms)
            verb = re.match(
                r"^(?:please\s+)?(?:read(?:ing)?|check(?:ing)?|inspect(?:ing)?|review(?:ing)?|list(?:ing)?|query(?:ing)?|retriev(?:e|ing)|fetch(?:ing)?)\b\s*",
                span,
                re.I,
            )
            tail = span[verb.end() :] if verb else span
            # Preserve query data exactly. Only the read verb and connective
            # are paraphrased; ellipsis receives an explicit read verb.
            synonym = "inspect" if verb and verb.group().strip().lower().startswith("read") else "read"
            pieces.append(synonym + " " + tail)
            expected.append((nodes[key]["source"], pieces[-1]))
        rendered = (
            _generated_language("First ")
            + pieces[0]
            + _generated_language("; then ")
            + _generated_language("; then ").join(pieces[1:])
            + "."
        )
        if verify_order:
            other, _, _ = interpret_instruction_with_profile(rendered, profile=profile)
            observed = temporal_observations(other.normalized_instruction)
            if len(observed) != len(expected) - 1 or not observed:
                return None
            if (
                [(observed[0].before_source, observed[0].before)] + [(r.after_source, r.after) for r in observed]
            ) != expected:
                return None
            excluded = {
                "raw_instruction",
                "normalized_instruction",
                "objective",
                "interpreted_clauses",
                "semantic_units",
                "interpretation_evidence",
                "temporal_source_overrides",
                "minimum_field_confidence",
                "interpretation_passes",
                "interpretation_stop_reason",
                "components_available",
                "components_executed",
                "components_contributing",
                "components_active",
            }
            if other.model_dump(mode="python", exclude=excluded) != intent.model_dump(mode="python", exclude=excluded):
                return None
        return rendered
    if set(intent.context_requirements) == {"comparison_scope"} and not nodes and len(comparisons) == 1:
        data = next(iter(comparisons.values()))
        metric = data.get("metric")
        operands = [data.get("left"), data.get("right")] + [
            v for k, v in data.items() if k.startswith("additional_operand")
        ]
        if (
            not metric
            or not all(operands)
            or set(intent.requested_outcomes) != {"read_revenue"}
            or metric.casefold() != "revenue"
        ):
            return None
        # Independent full-request coverage check plus the original relation
        # owner's evidence check. Do not reproduce arbitrary trailing work.
        match = re.fullmatch(r"\s*(?:compare|contrast)\s+revenue\s+(?:for|across)\s+([^.?!;]+)[.?!]?\s*", source, re.I)
        relations = comparison_observations(source)
        if not match or len(relations) != 1:
            return None
        comparison = relations[0]
        if comparison.metric != metric or [comparison.left, comparison.right, *comparison.additional] != operands:
            return None
        concrete_operands = [operand for operand in operands if operand is not None]
        return (
            _generated_language("Contrast revenue across ")
            + (", ".join(concrete_operands[:-1]) + " and " + concrete_operands[-1])
            + "."
        )
    return None


def _generated_qualification_matches(fragment: str, *, excluded: bool) -> bool:
    """Check generated qualification grammar with the existing lexical owners.

    This is a bounded production check, not an intent or permission decision.
    The complete rendered request still requires canonical round-trip validation.
    """
    from backend.services.mission_composition.interpretation.lexical import (
        classify_lexical_frame,
        partition_clause_polarity,
        qualification_prohibition_observations,
    )

    positive, negative = partition_clause_polarity(fragment)
    spans, unresolved = qualification_prohibition_observations(fragment)
    if excluded:
        return not positive and len(negative) == 1 and spans == (fragment,) and not unresolved
    frame = classify_lexical_frame(fragment)
    return (
        len(positive) == 1
        and not negative
        and not spans
        and not unresolved
        and fragment.casefold() == "qualify prospects"
        and frame.verb == "qualify"
        and frame.entity == "prospects"
        and frame.operation == "research"
    )


def _reproduce_prospect_understanding(intent: MissionIntent, *, profile: Any = None) -> str | None:
    """Render a complete simple prospect request from final typed meaning.

    The lexical owner supplies exclusion observations. Match the entire source
    to this renderer's deliberately limited output capacity; never infer or
    silently discard another operation. Canonical re-interpretation validates
    original and generated meaning without selecting actions or granting authority.
    """
    import re

    from backend.services.mission_composition.interpretation.feedback_contract import (
        qualification_concept_terms,
        qualification_terms_for_selection,
    )
    from backend.services.mission_composition.interpretation.lexical import (
        affirmative_evaluation_terms,
        qualification_prohibition_observations,
    )

    if intent.verified_result_target is not None:
        from backend.services.mission_composition.interpretation.lexical import (
            express_verified_result_selection,
            verified_result_selection,
        )

        selection = verified_result_selection(intent.normalized_instruction)
        if selection is None:
            return None
        target = intent.target_entities[0]
        subject = f"{intent.requested_quantity} {target.industry} companies in {target.location}"
        # The shared source observation may carry more context than this
        # renderer can express. Abstain rather than discard that context.
        if not re.fullmatch(
            r"(?:find|research|identify|discover|locate|search for)\s+(?:\w+)\s+"
            + re.escape(f"{target.industry} companies in {target.location}"),
            selection.antecedent_span,
            re.I,
        ):
            return None
        excluded = intent.forbidden_canonical_outcomes == ["qualify_prospects"]
        no_send = intent.send_policy.mode == "forbid"
        if (
            intent.forbidden_canonical_outcomes not in ([], ["qualify_prospects"])
            or intent.send_policy.mode not in {"unknown", "forbid"}
            or intent.constraints
            != (["Do not qualify prospects"] if excluded else []) + (["Do not send messages"] if no_send else [])
            or any(getattr(intent, k).mode != "unknown" for k in ("contact_policy", "publish_policy", "write_policy"))
        ):
            return None
        remaining = (
            intent.normalized_instruction[: selection.occurrence.start]
            + intent.normalized_instruction[selection.occurrence.end :]
        )
        remaining = remaining.replace(selection.antecedent_span, "", 1).strip(" .;")
        # Use established restriction observations, not arbitrary source copying.
        if remaining:
            if not re.fullmatch(
                r"do not (?:send messages(?: or qualify prospects)?|qualify prospects(?: or send messages)?)(?:[.;]\s*do not (?:send messages|qualify prospects))?",
                remaining,
                re.I,
            ):
                return None
        original, _, _ = interpret_instruction_with_profile(intent.raw_instruction, profile=profile)
        if original != intent:
            return None
        verb = "Find" if selection.antecedent_span.casefold().startswith("research") else "Research"
        if excluded and no_send:
            restrictions = ". Do not send messages or qualify prospects"
        elif excluded:
            restrictions = ". Do not qualify prospects"
        elif no_send:
            restrictions = ". Do not send messages"
        else:
            restrictions = ""
        rendered = (
            f"{_generated_language(verb)} {subject}. "
            + express_verified_result_selection(
                selection,
                verb="return" if selection.occurrence.observation.consequent.startswith("report") else "report",
            )
            + restrictions
            + "."
        )
        replay, _, _ = interpret_instruction_with_profile(rendered, profile=profile)
        return rendered if reciprocal_material(replay) == reciprocal_material(intent) else None

    outcomes = set(intent.requested_outcomes)
    qualified = outcomes == {"research_prospects", "qualify_prospects"}
    excluded = intent.forbidden_canonical_outcomes == ["qualify_prospects"]
    if (
        outcomes not in ({"research_prospects"}, {"research_prospects", "qualify_prospects"})
        or qualified == excluded
        or not intent.interpretation_ready
        or intent.ambiguity
        or intent.contradictions
        or intent.unsupported_outcomes
        or intent.unmatched_material_clauses
        or intent.unmatched_material_units
        or intent.semantic_evidence_omitted_count
        or intent.context_requirements
        or intent.timing_constraints
        or intent.budget_limits is not None
        or intent.deliverable_request is not None
        or intent.qualification_quantity is not None
        or intent.requested_quantity is None
        or intent.quantity_provenance != "explicit"
        or len(intent.target_entities) != 1
        or any(getattr(intent, k).mode != "unknown" for k in ("contact_policy", "publish_policy", "write_policy"))
    ):
        return None
    target = intent.target_entities[0]
    if (
        target.type != "company"
        or target.provenance != "explicit"
        or not target.industry
        or not target.location
        or target.name
        or target.radius_km is not None
        or target.domain
        or target.url
        or target.email
        or target.attributes
    ):
        return None
    no_send = intent.send_policy.mode == "forbid"
    if intent.send_policy.mode not in {"unknown", "forbid"}:
        return None
    expected_constraints = (["Do not qualify prospects"] if excluded else []) + (
        ["Do not send messages"] if no_send else []
    )
    if intent.constraints != expected_constraints:
        return None

    # Surface coverage is a renderer boundary, not another meaning extractor.
    # The only input values used to build the output are the canonical slots.
    subject = f"{intent.requested_quantity} {target.industry} companies in {target.location}"
    source = intent.normalized_instruction
    parts = [part.strip() for part in source.removesuffix(".").split(";")]
    if len(parts) != 2 + int(no_send) or not re.fullmatch(
        r"(?:please\s+)?(?:find|research|identify|discover|locate|search for)\s+" + re.escape(subject), parts[0], re.I
    ):
        return None
    overrides, conflicts = _tenant_semantic_overrides(profile)
    concept_selection = build_semantic_selection(
        instruction=source,
        requested_outcomes=(),
        selected_job_keys=(),
        tenant_overrides=overrides,
        tenant_override_conflicts=conflicts,
        validate_job_bindings=False,
    )
    spans, unresolved = qualification_prohibition_observations(source, qualification_concept_terms(concept_selection))
    if excluded:
        if unresolved or spans != (parts[1],):
            return None
    elif spans or unresolved:
        return None
    elif parts[1].casefold() != "qualify prospects":
        # Require the existing semantic and lexical owners to account for
        # the entire source clause. Do not introduce renderer-only aliases.
        terms = qualification_terms_for_selection(source, concept_selection)
        if not affirmative_evaluation_terms(parts[1], terms, complete=True):
            return None
    if no_send and parts[2].casefold() != "do not send messages":
        return None

    # Exclude only wording and diagnostic provenance; compare all remaining
    # fields, including policies, restrictions, targets, quantities and criteria.
    def meaning(value: MissionIntent) -> dict[str, Any]:
        return value.model_dump(
            mode="python",
            exclude={
                "raw_instruction",
                "normalized_instruction",
                "objective",
                "interpreted_clauses",
                "semantic_units",
                "interpretation_evidence",
                "interpretation_passes",
                "interpretation_stop_reason",
                "components_available",
                "components_executed",
                "components_contributing",
                "components_active",
            },
        )

    original, _, _ = interpret_instruction_with_profile(intent.raw_instruction, profile=profile)
    if (
        original.normalized_instruction != source
        or original.interpreted_clauses != intent.interpreted_clauses
        or original.semantic_units != intent.semantic_units
        or meaning(original) != meaning(intent)
    ):
        return None
    # Alternate the expression instead of replaying the prompt. Qualification
    # and send restrictions come only from the final corrected contract.
    verb = "Find" if re.match(r"research\b", parts[0], re.I) else "Research"
    qualification = _generated_language("do not qualify prospects" if excluded else "qualify prospects")
    if not _generated_qualification_matches(qualification, excluded=excluded):
        return None
    rendered = f"{_generated_language(verb)} {subject}; " + qualification
    if no_send:
        rendered += _generated_language("; do not send messages")
    rendered += "."
    reproduced, _, _ = interpret_instruction_with_profile(rendered, profile=profile)
    if meaning(reproduced) != meaning(intent):
        return None
    return rendered


def _reproduce_learned_source_understanding(intent: MissionIntent, *, profile: Any) -> str | None:
    """Express complete direct learned-source operations via the same relation."""

    from backend.services.mission_composition.interpretation.lexical import (
        learned_source_terms,
        source_read_observations,
    )

    if (
        not intent.interpretation_ready
        or intent.unmatched_material_clauses
        or intent.unmatched_material_units
        or intent.ambiguity
        or intent.contradictions
        or intent.unsupported_outcomes
        or intent.semantic_evidence_omitted_count
    ):
        return None
    source = intent.normalized_instruction
    overrides, conflicts = _tenant_semantic_overrides(profile)
    selection = build_semantic_selection(
        instruction=source,
        requested_outcomes=(),
        selected_job_keys=(),
        tenant_overrides=overrides,
        tenant_override_conflicts=conflicts,
        validate_job_bindings=False,
    )
    observations = source_read_observations(source, learned_terms=learned_source_terms(selection))
    parts = [part.strip() for part in source.removesuffix(".").split(";")]
    if not observations or not any(o.canonical_span for o in observations):
        return None
    if intent.interpreter_version in {"49", "50"} and set(intent.context_requirements).intersection(
        {"mail_request_summary", "calendar_conflict_summary", "joint_commitment_summary"}
    ):
        # Preserve the dependent report clause. Replace only the uniquely
        # observed learned operand, then replay the same interpreter below.
        rendered = source
        for row in observations:
            if row.canonical_span is not None:
                if rendered.count(row.span) != 1:
                    return None
                rendered = rendered.replace(row.span, row.canonical_span, 1)
    else:
        if len(parts) != len(observations):
            return None
        if any(part != row.span for part, row in zip(parts, observations, strict=True)):
            return None
        # Only the source names are rendered; original query/date scope is retained.
        rendered = "; ".join(row.canonical_span or row.span for row in observations) + "."

    original, _, _ = interpret_instruction_with_profile(intent.raw_instruction, profile=profile)
    if (
        original.normalized_instruction != source
        or original.interpreted_clauses != intent.interpreted_clauses
        or original.semantic_units != intent.semantic_units
        or reciprocal_material(original) != reciprocal_material(intent)
    ):
        return None
    result, _, _ = interpret_instruction_with_profile(rendered, profile=profile)
    return rendered if reciprocal_material(result) == reciprocal_material(intent) else None
