"""Compile composition selections into plan steps and task-graph preview.

Does not materialize ExecutionTasks or queue work.
"""

from __future__ import annotations

from typing import Any

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.contracts import (
    AbilitySelection,
    BusinessJob,
    JobAssignment,
    MissionIntent,
    PlannedStepPreview,
)
from backend.services.mission_composition.job_catalog import (
    BUSINESS_JOBS_BY_KEY,
    crm_uses_observed_contact_destination,
    draft_uses_existing_prospects,
    job_for_intent,
)
from backend.services.tools.action_registry import get_default_action_registry
from backend.services.tools.schemas import SideEffectClass


def _slug(action: str) -> str:
    return action.replace(".", "-")


def _resolved_dependency_job_keys(job: BusinessJob, *, selected_keys: set[str]) -> list[str]:
    """Resolve hard + typed dependencies into job keys present in this composition.

    Catalog entries may leave ``depends_on_jobs`` empty when using conditional
    ``dependencies``. When the dep job was expanded into the same plan, wire an
    edge so downstream steps still bind upstream outputs.
    """

    if job.depends_on_jobs:
        return [key for key in job.depends_on_jobs if key in selected_keys]
    keys: list[str] = []
    for dep in job.dependencies:
        if dep.job_key in selected_keys and dep.job_key not in keys:
            keys.append(dep.job_key)
    return keys


def _binding_input_path(*, action_name: str, output_name: str) -> str | None:
    """Map upstream job products onto fields the downstream input model accepts.

    Returns None when the binding should be omitted (e.g. introduction_drafts → gtm.email_send
    cannot land on a forbidden ``prospects`` field).
    """
    if action_name in {"sales.qualify", "sales.score_lead"} and output_name == "observed_contacts":
        return "$.input.context.observed_contacts"
    if action_name in {
        "sales.qualify",
        "sales.score_lead",
        "gtm.lead_enrich",
        "gtm.email_draft",
        "sales.draft_followup",
        "research.observe_contacts",
        "research.verify_public_candidates",
    }:
        return "$.input.prospects"
    if action_name == "research.synthesize_report":
        return f"$.input.{output_name}" if output_name in {"email_messages", "calendar_events"} else "$.input.prospects"
    if action_name in {"vertical.finance.prepare_reconciliation", "vertical.finance.prepare_invoice_drafts"}:
        return "$.input.revenue_records"
    if action_name == "decision.recommend_next_action":
        if output_name == "business_profile_facts":
            return "$.input.context.business_profile_facts"
        if output_name == "observed_contacts":
            return "$.input.context.observed_contacts"
        if output_name == "retrieved_knowledge":
            return "$.input.context.retrieved_knowledge"
        return "$.input.context.upstream"
    if action_name == "knowledge.retrieve_current":
        return None
    if action_name == "record.write" and output_name in {"qualified_prospects", "observed_contacts"}:
        return f"$.input.context.{output_name}"
    if action_name == "record.write" and output_name == "enriched_prospects":
        return "$.input.context.enriched_prospects"
    if action_name == "record.write" and output_name == "prospect_candidates":
        return None
    if action_name in {"record.write", "sales.log_activity"}:
        return f"$.input.data.{output_name}"
    if action_name in {"gtm.crm_upsert", "gtm.social_publish"}:
        if output_name in {
            "prospect_candidates",
            "qualified_prospects",
            "enriched_prospects",
            "researched_prospects",
            "verified_prospect_candidates",
        }:
            return f"$.input.context.{output_name}"
        return "$.input.context.upstream"
    if action_name == "gtm.email_send":
        # GtmEmailSendInput forbids extras; carry draft/world-state only under context.
        if output_name in {"introduction_drafts", "enriched_prospects", "qualified_prospects", "prospect_candidates"}:
            return f"$.input.context.{output_name}"
        return "$.input.context.upstream"
    # Default: keep world-state under context for unknown actions with forbid-extra schemas.
    return f"$.input.context.{output_name}"


def _dependency_output_name(*, dependency: BusinessJob, downstream_action: str) -> str:
    """Choose the downstream-facing product when a job declares multiple outputs."""

    if dependency.job_key == "research.observe_sources" and downstream_action in {
        "sales.qualify",
        "sales.score_lead",
    }:
        # Observation is the terminal public-research boundary. Downstream
        # qualification must consume verified identities, while contacts are
        # supplementary evidence and must not stand in for companies.
        return "verified_prospect_candidates"
    if dependency.job_key == "research.verify_public_candidates":
        return "verified_prospect_candidates"
    if dependency.job_key == "research.observe_sources" and downstream_action == "gtm.crm_upsert":
        return "verified_prospect_candidates"
    if dependency.job_key == "research.observe_sources" and downstream_action == "record.write":
        return "observed_contacts"
    if dependency.job_key == "crm.read_records" and downstream_action in {
        "research.observe_contacts",
        "research.synthesize_report",
        "sales.qualify",
        "sales.score_lead",
        "gtm.lead_enrich",
        "gtm.email_draft",
        "sales.draft_followup",
    }:
        return "crm_records"
    return dependency.produced_outputs[0] if dependency.produced_outputs else "result"


def _temporal_read_binding(intent: MissionIntent | None) -> tuple[tuple[str, str], dict[str, str]] | None:
    """Return (predecessor, successor) for a supported explicit read sequence.

    Scope is exactly one pair of distinct, existing read jobs. The compiler
    consumes the canonical evidence contract, rather than reinterpreting words.
    """
    if (
        intent is None
        or intent.interpreter_version
        not in {
            "29",
            "30",
            "31",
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
        }
        or "temporal_operation_scope" not in intent.context_requirements
    ):
        return None
    try:
        intent.check_relationship_source_evidence()
    except ValueError:
        return None
    rows: dict[str, dict[str, str]] = {}
    for entry in intent.interpretation_evidence:
        parts = entry.field_path.split(".")
        if (
            entry.rule_id == "lexical.temporal_relation"
            and len(parts) == 3
            and parts[0] == "temporal_relations"
            and entry.normalized_value is not None
        ):
            row = rows.setdefault(parts[1], {})
            if parts[2] in row:
                return None
            row[parts[2]] = entry.normalized_value
    if len(rows) != 1:
        return None
    index, row = next(iter(rows.items()))
    span_evidence = [
        entry
        for entry in intent.interpretation_evidence
        if entry.field_path == f"temporal_span.{index}.bindable" and entry.rule_id == "lexical.temporal_relation"
    ]
    if len(span_evidence) != 1 or span_evidence[0].normalized_value != "true":
        return None
    if set(row) != {"connective", "before", "after", "before_source", "after_source"}:
        return None
    # Supported read-only jobs are intentionally narrow until actual provider
    # artifact and acceptance contracts have been qualified for other sources.
    catalog = {"mail": ("read_email", "email.read_messages"), "calendar": ("read_calendar", "ops.calendar_briefing")}
    first, second = catalog.get(row["before_source"]), catalog.get(row["after_source"])
    if first is None or second is None or first == second or set(intent.requested_outcomes) != {first[0], second[0]}:
        return None
    from backend.services.mission_composition.interpretation.lexical import (
        canonical_ordered_read_span,
        resolved_temporal_source_terms,
    )

    terms = resolved_temporal_source_terms(
        intent.language_source(), intent.normalized_instruction, intent.temporal_source_overrides
    )
    return (first[1], second[1]), {
        first[1]: canonical_ordered_read_span(row["before"], terms),
        second[1]: canonical_ordered_read_span(row["after"], terms),
    }


def temporal_read_dependency(intent: MissionIntent | None) -> tuple[str, str] | None:
    binding = _temporal_read_binding(intent)
    return binding[0] if binding is not None else None


def _dependency_jobs_for_selection(
    *,
    job: BusinessJob,
    selected_keys: set[str],
    intent: MissionIntent | None,
) -> list[str]:
    """Resolve catalog dependencies plus the internal CRM source edge."""

    job = job_for_intent(job, intent)
    dependencies = _resolved_dependency_job_keys(job, selected_keys=selected_keys)
    if (
        intent is not None
        and "internal_crm_source" in {str(item) for item in intent.context_requirements}
        and job.job_key
        in {
            "research.verify_public_candidates",
            "research.observe_sources",
            "sales.qualify_prospects",
            "gtm.enrich_contacts",
            "email.prepare_outreach",
        }
        and "crm.read_records" in selected_keys
    ):
        dependencies = ["crm.read_records", *dependencies]
    if (
        intent is not None
        and job.job_key == "crm.internal_persistence"
        and "enrich_contacts" in set(intent.requested_outcomes)
        and "gtm.enrich_contacts" in selected_keys
    ):
        # Explicit enrichment is part of the persistence payload, not an
        # unconsumed side branch. Keep the dependency conditional on the
        # requested outcome so missions that do not ask for enrichment retain
        # the smaller governed write graph.
        dependencies.append("gtm.enrich_contacts")
    if job.job_key == "research.synthesize_report" and "research.verify_public_candidates" in selected_keys:
        # Reports of public companies use independently verified identity artifacts,
        # never raw directory search hits.
        dependencies.append("research.verify_public_candidates")
    if job.job_key == "sales.qualify_prospects":
        public_research = (
            intent is not None
            and "research_prospects" in set(intent.requested_outcomes)
            and not ({"internal_crm_source", "hubspot_source"} & set(intent.context_requirements))
        )
        if public_research and "research.verify_public_candidates" in selected_keys:
            dependencies.append("research.verify_public_candidates")
    order = temporal_read_dependency(intent)
    if order is not None and job.job_key == order[1] and order[0] in selected_keys:
        dependencies.append(order[0])
    return list(dict.fromkeys(dependencies))


def _order_selected_jobs(
    *,
    ready: list[AbilitySelection],
    selected_keys: set[str],
    intent: MissionIntent | None,
) -> list[AbilitySelection]:
    """Topologically order selected jobs so bindings never point downstream."""

    by_key = {selection.job_key: selection for selection in ready}
    ordered: list[AbilitySelection] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(job_key: str) -> None:
        if job_key in visited:
            return
        if job_key in visiting:
            raise ValueError(f"mission composition job dependency cycle at {job_key}")
        selection = by_key.get(job_key)
        if selection is None:
            return
        visiting.add(job_key)
        job = BUSINESS_JOBS_BY_KEY.get(job_key)
        if job is not None:
            for dependency in _dependency_jobs_for_selection(
                job=job,
                selected_keys=selected_keys,
                intent=intent,
            ):
                visit(dependency)
        visiting.remove(job_key)
        visited.add(job_key)
        ordered.append(selection)

    for selection in ready:
        visit(selection.job_key)
    return ordered


def _relationship_contract_valid(intent: MissionIntent | None) -> bool:
    """Validate even typed mutable instances before producing a draft plan.

    Pydantic model_copy can bypass model validators. Do not infer that an
    absent scope flag means absent relationships. The canonical validator
    owns the consistency check; this is not runtime authorization.
    """
    if intent is None or intent.interpreter_version not in {
        "29",
        "30",
        "31",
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
        return True
    try:
        intent.check_relationship_source_evidence()
    except ValueError:
        return False
    return True


CONDITIONAL_PREVIEW_GAP = "Conditional relationship has no qualified execution binding; preview only."


def compile_planned_steps(
    selections: list[AbilitySelection],
    *,
    intent: MissionIntent | None = None,
) -> list[PlannedStepPreview]:
    """Build dependency-aware planned steps from ready selected abilities."""

    if not _relationship_contract_valid(intent):
        return []
    if intent is not None and {
        "mixed_source_scope",
        "unresolved_research_source",
        "repeated_source_scope",
        "quantity_scope_unsupported",
        "comparison_scope",
        "reference_language_scope",
        "inbox_draft_scope",
        "quotation_unresolved",
    }.intersection(intent.context_requirements):
        return []  # Existing compiler lacks source-specific quantity and artifact binding.
    # Named work survives an unresolved condition. The existing preview
    # contract carries its gap, but no executable graph or plan is emitted.
    from backend.services.mission_composition.interpretation.lexical import conditional_occurrences

    has_condition = intent is not None and (
        "conditional_operation_scope" in intent.context_requirements
        or bool(conditional_occurrences(intent.normalized_instruction))
    )
    conditional_hold = has_condition
    ready = [item for item in selections if item.selection_status == "selected" and item.readiness == "ready"]
    if conditional_hold and intent is not None and intent.verified_result_target is not None:
        # Only the existing source + identity-verification lane is supported.
        # No conditional writes, sends, or reports are authorized by this binding.
        conditional_hold = len(ready) != 2 or {item.action_name for item in ready} != {
            "web.research",
            "research.verify_public_candidates",
        }
    selected_keys = {item.job_key for item in ready}
    temporal_binding = _temporal_read_binding(intent)
    temporal = temporal_binding[0] if temporal_binding else None
    if intent is not None and "temporal_operation_scope" in intent.context_requirements:
        if temporal is None or set(temporal) != selected_keys:
            return []
    ready = _order_selected_jobs(ready=ready, selected_keys=selected_keys, intent=intent)
    step_by_job: dict[str, PlannedStepPreview] = {}
    steps: list[PlannedStepPreview] = []

    for index, selection in enumerate(ready, start=1):
        job = BUSINESS_JOBS_BY_KEY.get(selection.job_key)
        if job is not None and draft_uses_existing_prospects(intent):
            job = job_for_intent(job, intent)
        produced = job.produced_outputs[0] if job and job.produced_outputs else f"{selection.action_name}_result"
        depends_on: list[str] = []
        input_bindings: list[dict[str, str]] = []
        if job is not None:
            for dep_job in _dependency_jobs_for_selection(job=job, selected_keys=selected_keys, intent=intent):
                dep_step = step_by_job.get(dep_job)
                if dep_step is None:
                    continue
                depends_on.append(dep_step.step_key)
                if temporal is not None and (dep_job, selection.job_key) == temporal:
                    # Ordering is not an artifact dependency. Do not feed inbox
                    # rows into the calendar's typed tool input (or vice versa).
                    continue
                dep_job_spec = BUSINESS_JOBS_BY_KEY.get(dep_job)
                if (
                    dep_job == "research.discover_prospects"
                    and selection.action_name in {"sales.qualify", "sales.score_lead", "research.synthesize_report"}
                    and {"research.observe_sources", "research.verify_public_candidates"}.intersection(selected_keys)
                ):
                    # Raw discovery is an intermediate artifact. Once the
                    # observer is in the graph, bind only its verified terminal
                    # artifact so qualification cannot score unresolved hits.
                    continue
                if (
                    dep_job == "research.discover_prospects"
                    and selection.action_name in {"gtm.email_draft", "sales.draft_followup"}
                    and any(
                        key in selected_keys
                        for key in {"sales.qualify_prospects", "gtm.lead_enrich", "research.observe_sources"}
                    )
                ):
                    # Drafts consume the qualified/enriched terminal world-state;
                    # raw discovery is retained only as intermediate evidence.
                    continue
                output_name = (
                    _dependency_output_name(dependency=dep_job_spec, downstream_action=selection.action_name)
                    if dep_job_spec
                    else "result"
                )
                input_path = _binding_input_path(action_name=selection.action_name, output_name=output_name)
                if input_path is None:
                    continue
                if (
                    dep_job == "research.observe_sources"
                    and selection.action_name == "gtm.crm_upsert"
                    and crm_uses_observed_contact_destination(intent)
                ):
                    output_name = "observed_contacts"
                    input_path = "$.input.context.observed_contacts"
                if (
                    dep_job == "research.observe_sources"
                    and selection.action_name in {"sales.qualify", "sales.score_lead"}
                    and "research.verify_public_candidates" in selected_keys
                ):
                    # The independent identity verifier owns the company set.
                    output_name = "observed_contacts"
                    input_path = "$.input.context.observed_contacts"
                input_bindings.append(
                    {
                        "from_step": dep_step.step_key,
                        "output_path": f"$.{output_name}",
                        "to_step": f"ability-{_slug(selection.action_name)}",
                        "input_path": input_path,
                    }
                )
                if (
                    dep_job == "research.observe_sources"
                    and "research.verify_public_candidates" not in selected_keys
                    and selection.action_name
                    in {
                        "sales.qualify",
                        "sales.score_lead",
                    }
                ):
                    input_bindings.append(
                        {
                            "from_step": dep_step.step_key,
                            "output_path": "$.observed_contacts",
                            "to_step": f"ability-{_slug(selection.action_name)}",
                            "input_path": "$.input.context.observed_contacts",
                        }
                    )

        tool_input: dict[str, Any] = {}
        compile_gap: str | None = None
        if intent is not None:
            try:
                tool_input = build_action_input(
                    action_name=selection.action_name,
                    intent=intent,
                    vertical_role=selection.vertical_role,
                    source_scope=temporal_binding[1][selection.job_key] if temporal_binding else None,
                )
                definition = get_default_action_registry().get(selection.action_name)
                if definition.input_model is not None:
                    # Validate the same payload shape the runtime registry will
                    # enforce. This prevents a vertical handoff from reaching graph
                    # materialization with an input contract that can never run.
                    definition.input_model.model_validate(tool_input)
            except (ValueError, TypeError) as exc:
                compile_gap = str(exc)[:500]
                tool_input = {}

        if conditional_hold:
            compile_gap = CONDITIONAL_PREVIEW_GAP + (f" Input: {compile_gap}" if compile_gap else "")
            compile_gap = compile_gap[:500]

        step = PlannedStepPreview(
            step_key=f"ability-{_slug(selection.action_name)}",
            sequence=index,
            job_key=selection.job_key,
            action_name=selection.action_name,
            title=job.display_name if job else selection.action_name,
            description=selection.selection_reason,
            depends_on=depends_on,
            output_contract=produced,
            input_bindings=input_bindings,
            tool_input=tool_input,
            credential_reference=(
                dict(selection.credential_reference) if isinstance(selection.credential_reference, dict) else None
            ),
            compile_gap=compile_gap,
        )
        steps.append(step)
        step_by_job[selection.job_key] = step

    if has_condition and not conditional_hold:
        discovery = next((step for step in steps if step.action_name == "web.research"), None)
        verifier = next((step for step in steps if step.action_name == "research.verify_public_candidates"), None)
        if (
            discovery is None
            or verifier is None
            or any(step.compile_gap for step in steps)
            or discovery.tool_input.get("include_public_search") is not True
            or verifier.tool_input.get("local_fixture_only") is not False
            or verifier.tool_input.get("minimum_verified_quantity") != 0
            or discovery.step_key not in verifier.depends_on
        ):
            steps = [
                step.model_copy(
                    update={
                        "compile_gap": (
                            CONDITIONAL_PREVIEW_GAP + (f" Input: {step.compile_gap}" if step.compile_gap else "")
                        )[:500]
                    }
                )
                for step in steps
            ]
    # Re-number sequences after dependency-preserving order (already catalog-sorted upstream).
    for index, step in enumerate(steps, start=1):
        steps[index - 1] = step.model_copy(update={"sequence": index})
    return steps


def compile_job_assignments(
    selections: list[AbilitySelection], *, intent: MissionIntent | None = None
) -> list[JobAssignment]:
    if not _relationship_contract_valid(intent):
        return []
    assignments: list[JobAssignment] = []
    seen: set[str] = set()
    selected_keys = {
        item.job_key for item in selections if item.selection_status == "selected" and item.readiness == "ready"
    }
    for selection in selections:
        if selection.job_key in seen:
            continue
        if selection.selection_status != "selected" or selection.readiness != "ready":
            continue
        job = BUSINESS_JOBS_BY_KEY.get(selection.job_key)
        dep_keys = _dependency_jobs_for_selection(job=job, selected_keys=selected_keys, intent=intent) if job else []
        assignments.append(
            JobAssignment(
                job_key=selection.job_key,
                vertical_key=selection.vertical_role,
                display_name=job.display_name if job else selection.job_key,
                depends_on_jobs=dep_keys,
            )
        )
        seen.add(selection.job_key)
    return assignments


def _side_effect_has_effect(side_effect_class: str) -> bool:
    try:
        return SideEffectClass(side_effect_class).has_side_effect
    except ValueError:
        return side_effect_class in {
            "internal_write",
            "external_write",
            "external_send",
            "external_publish",
        }


def compile_task_graph_preview(
    steps: list[PlannedStepPreview],
    *,
    selections: list[AbilitySelection] | None = None,
) -> dict[str, Any]:
    # Prevent partial admission even when a caller uses this compiler directly.
    # The semantic proposal retains the steps; the executable graph does not.
    if any((step.compile_gap or "").startswith(CONDITIONAL_PREVIEW_GAP) for step in steps):
        steps = []
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    for step in steps:
        # Same naming as mission_bridge_runtime_authority so confirm → execute
        # provisions against the graph without renaming nodes.
        capability_name = f"bridge_{step.action_name.replace('.', '_')}"
        input_contract: dict[str, Any] = {
            "tool_invocation": {
                "schema_version": 1,
                "action": step.action_name,
                "input": dict(step.tool_input),
            }
        }
        if isinstance(step.credential_reference, dict):
            input_contract["credential_reference"] = dict(step.credential_reference)
        # Approval authority is issued only against a persisted, tenant-owned
        # task during human review, never while compiling this graph.
        # Public discovery is a source stage when the composition also selected
        # identity observation. Its raw hits must be handed to that downstream
        # verifier even when none is verified yet; they are never a completed
        # deliverable. The final typed artifact remains fail-closed.
        intermediate_public_discovery = (
            step.action_name == "web.research"
            and bool(step.tool_input.get("include_public_search"))
            and any(
                item.action_name in {"research.observe_contacts", "research.verify_public_candidates"}
                and any(binding.get("from_step") == step.step_key for binding in item.input_bindings)
                for item in steps
            )
        )
        output_contract: dict[str, Any] = {"artifact": step.output_contract}
        if step.objective_scope_id is not None:
            if not step.step_key.startswith(step.objective_scope_id + ":"):
                raise ValueError("objective scope and graph node disagree")
            output_contract["objective_scope_id"] = step.objective_scope_id
        nodes.append(
            {
                "node_key": step.step_key,
                "key": step.step_key,
                "title": step.title,
                "description": step.description,
                "capability_reference": {
                    "capability_id": None,
                    "name": capability_name,
                    "version": "1.0.0",
                    "purpose": f"Composition-selected ability {step.action_name}.",
                },
                "input_contract": input_contract,
                "output_contract": output_contract,
                "metadata": {
                    "sequence": step.sequence,
                    "action": step.action_name,
                    "job_key": step.job_key,
                    "selected_by": "mission_composition_engine",
                    # Runtime binder (ToolRuntimeAuthority) consumes these under lease.
                    "input_bindings": list(step.input_bindings),
                    "output_contract": step.output_contract,
                    "materialization_role": "intermediate" if intermediate_public_discovery else "terminal",
                    "allow_empty": intermediate_public_discovery,
                },
            }
        )
        for dep in step.depends_on:
            edges.append(
                {
                    "from_node_key": dep,
                    "to_node_key": step.step_key,
                    "dependency_type": "depends_on",
                    "metadata": {"description": "Compiled from business job dependencies."},
                }
            )

    return {
        "schema_version": 1,
        "graph_status": "draft",
        "nodes": nodes,
        "edges": edges,
        "metadata": {
            "generated_by": "mission_composition_engine",
            "operator_notes": "Preview only — not admitted to runtime.",
        },
    }


def compile_plan_payload(
    *,
    objective: str,
    steps: list[PlannedStepPreview],
    success_criteria: list[str],
    constraints: list[str],
) -> dict[str, Any]:
    """Payload compatible with MissionPlanCreate / build_mission_plan_contract_metadata."""

    if any((step.compile_gap or "").startswith(CONDITIONAL_PREVIEW_GAP) for step in steps):
        steps = []
    planned_steps: list[dict[str, Any]] = []
    key_to_sequence = {step.step_key: step.sequence for step in steps}
    for step in steps:
        depends_on = [key_to_sequence[dep] for dep in step.depends_on if dep in key_to_sequence]
        planned_steps.append(
            {
                "sequence": step.sequence,
                "title": step.title,
                "description": step.description,
                "depends_on": depends_on,
                "expected_output": step.output_contract,
                "metadata": {
                    "action": step.action_name,
                    "job_key": step.job_key,
                    "selected_by": "mission_composition_engine",
                    "input_bindings": step.input_bindings,
                    "tool_input": step.tool_input,
                },
            }
        )

    return {
        "objectives": [objective],
        "constraints": constraints or ["Operate only within mission composition allowed_actions envelope."],
        "assumptions": [
            "Composition engine selected abilities; runtime admission remains explicit.",
            "Missing external connections are reported and not simulated.",
        ],
        "acceptance_criteria": success_criteria or ["Each planned ability step produces governed evidence."],
        "planned_steps": planned_steps,
        "risk_notes": [
            "External side effects require charter allowance, credentials, and runtime authority.",
            "Draft-only missions must not include gtm.email_send.",
        ],
    }


def scope_planned_steps(scope_id: str, steps: list[PlannedStepPreview]) -> list[PlannedStepPreview]:
    """Carry scope-qualified identity through existing plan dependency bindings.

    Artifact type stays unchanged: a scoped identity is not a new handler
    output schema. Runtime materialization/acceptance must bind that identity
    before combining multiple independent scopes into an executable graph.
    """
    keys = {step.step_key: f"{scope_id}:{step.step_key}" for step in steps}
    if len(keys) != len(steps):
        raise ValueError("local plan contains duplicate identities")
    result = []
    for step in steps:
        bindings = []
        for binding in step.input_bindings:
            source = binding.get("from_step")
            target = binding.get("to_step")
            if source not in keys or target not in keys:
                raise ValueError("scope plan binding references another scope")
            bindings.append({**binding, "from_step": keys[source], "to_step": keys[target]})
        result.append(
            PlannedStepPreview.model_validate(
                {
                    **step.model_dump(mode="json"),
                    "step_key": keys[step.step_key],
                    "objective_scope_id": scope_id,
                    "depends_on": [keys[dep] for dep in step.depends_on],
                    "input_bindings": bindings,
                }
            )
        )
    return result
