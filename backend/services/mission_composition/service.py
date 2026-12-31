"""MissionCompositionService — compose (read-only) and confirm (governed mutation).

Compose: no missions, plans, graphs, tasks, queue, leases, or provider side effects.
Confirm: creates mission intake + plan + task graph contracts only; never queues.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from sqlalchemy.orm import Session

from backend.domain.enums import MissionPlanStatus, MissionState
from backend.domain.mission import (
    MISSION_GRAPH_MATERIALIZATION_METADATA_KEY,
    MISSION_INTAKE_METADATA_KEY,
    MISSION_RUNTIME_ADMISSION_METADATA_KEY,
    MISSION_RUNTIME_TASK_MATERIALIZATION_METADATA_KEY,
    MISSION_TASK_GRAPH_METADATA_KEY,
    Mission,
    build_graph_materialization_metadata,
    build_mission_intake_metadata,
    build_mission_plan_contract_metadata,
    build_mission_task_graph_contract_metadata,
    normalize_mission_task_graph_contract_metadata,
)
from backend.repositories.business_profile_repository import BusinessProfileRepository
from backend.repositories.execution_task_repository import ExecutionTaskRepository, MaterializationInFlightError
from backend.repositories.mission_plan_repository import MissionPlanRepository
from backend.repositories.mission_repository import MissionRepository
from backend.repositories.provider_runtime_credential_repository import (
    ProviderRuntimeCredentialRepository,
)
from backend.repositories.tenant_internal_record_repository import TenantInternalRecordRepository
from backend.services.mission_composition.acceptance_contract import (
    build_mission_acceptance_contract,
    composition_acceptance_contract,
)
from backend.services.mission_composition.capability_resolver import resolve_jobs, route_jobs_for_intent
from backend.services.mission_composition.contracts import (
    COMPOSITION_SCHEMA_VERSION,
    AllowedActionsProvenance,
    Clarification,
    CompositionProvenance,
    MissionCompositionRecord,
    MissionIntent,
    PlannedStepPreview,
    ScopedActionInput,
    ScopedCompositionPreview,
    is_ranking_only_instruction,
    scoped_plans_executable,
)
from backend.services.mission_composition.coverage import (
    assess_coverage,
    coverage_mode_for_intent,
    crm_collection_scope_key,
)
from backend.services.mission_composition.deliverable_contract import (
    DeliverableFieldRequirement,
    DeliverableRequest,
)
from backend.services.mission_composition.deliverable_runtime_state import (
    DELIVERABLE_RUNTIME_STATE_METADATA_KEY,
    build_deliverable_runtime_state,
)
from backend.services.mission_composition.epistemic import build_epistemic_context
from backend.services.mission_composition.intelligence_envelope import (
    build_intelligence_envelope,
    clarifications_from_layer_gaps,
)
from backend.services.mission_composition.interpretation.entrypoint import (
    _profile_context,  # noqa: F401 - legacy import for existing callers
    _tenant_semantic_overrides,  # noqa: F401 - compatibility with tenant terminology tests
    interpret_instruction_with_profile,
    reciprocal_material,
)
from backend.services.mission_composition.interpretation.lexical import (
    express_company_attribute_filter,
    learned_source_terms,
)
from backend.services.mission_composition.job_catalog import BUSINESS_JOBS_BY_KEY, job_for_intent
from backend.services.mission_composition.plan_compiler import (
    compile_job_assignments,
    compile_plan_payload,
    compile_planned_steps,
    compile_task_graph_preview,
    scope_planned_steps,
)
from backend.services.mission_composition.proposal_store import (
    get_proposal,
    load_thread_failure_context,
    mark_superseded,
    put_proposal,
)
from backend.services.mission_composition.semantic_lattice.resolver import build_semantic_selection
from backend.services.mission_composition.shadow_preview import try_build_shadow_preview
from backend.services.mission_composition.structured_planner import (
    PlannerRequest,
    StructuredPlannerProvider,
    validate_planner_proposal,
)
from backend.services.mission_composition.vertical_know_how import (
    REVOPS_V1_KNOW_HOW,
    select_vertical_know_how,
    validate_know_how_runtime_references,
)
from backend.services.mission_intake_quality import (
    MissionIntakeQualityDeniedError,
    validate_mission_intake_prompt,
)
from backend.services.mission_runtime_projection import supersede_runtime_task_materialization
from backend.services.operating_charter import (
    default_operating_charter,
    load_operating_charter,
    narrow_operating_charter,
    requested_mission_actions,
)
from backend.services.quota_enforcement import (
    BudgetGateDeniedError,
    QuotaEnforcementService,
    QuotaExceededError,
)


class MissionCompositionError(ValueError):
    def __init__(self, *, code: str, message: str, violations: list[dict[str, Any]] | None = None) -> None:
        self.code = code
        self.message = message
        self.violations = violations
        super().__init__(message)


def _runtime_deliverable_request(intent: MissionIntent) -> DeliverableRequest | None:
    """Return the explicit request or the server-declared research artifact contract.

    Short operator requests often name the research outcome without spelling out
    a report field list.  The compiler already owns that outcome and its
    ``prospect_candidates`` artifact, so it can persist the minimal typed read
    model needed to display that artifact.  No rows are invented here; runtime
    completion still validates the materialized payload against this contract.
    """

    if intent.deliverable_request is not None:
        return intent.deliverable_request
    outcomes = set(intent.requested_outcomes)
    if not outcomes.intersection(
        {
            "research_prospects",
            "read_crm",
            "qualify_prospects",
            "prepare_outreach",
            "observe_web_page",
            "verify_public_identity",
        }
    ):
        return None

    fields: list[DeliverableFieldRequirement] = []
    if "research_prospects" in outcomes:
        fields.extend(
            (
                DeliverableFieldRequirement(field_key="website", source_text="website"),
                DeliverableFieldRequirement(field_key="research_summary", source_text="research summary"),
                DeliverableFieldRequirement(field_key="sources", source_text="sources"),
            )
        )
    if "read_crm" in outcomes or "qualify_prospects" in outcomes:
        fields.append(DeliverableFieldRequirement(field_key="company_name", source_text="company name"))
    if "read_crm" in outcomes and any(
        crm_collection_scope_key(entity) is not None and entity.attributes.get("related_object") == "contact"
        for entity in intent.target_entities
    ):
        fields.append(DeliverableFieldRequirement(field_key="contacts", source_text="associated contacts"))
    if "read_crm" in outcomes and any(
        crm_collection_scope_key(entity) is not None and entity.attributes.get("missing_attribute_fields")
        for entity in intent.target_entities
    ):
        fields.append(
            DeliverableFieldRequirement(field_key="missing_information", source_text="missing company attributes")
        )
    if "qualify_prospects" in outcomes:
        fields.extend(
            (
                DeliverableFieldRequirement(field_key="qualification_score", source_text="qualification score"),
                DeliverableFieldRequirement(field_key="qualification_reasons", source_text="qualification reasons"),
                DeliverableFieldRequirement(field_key="qualification_evidence", source_text="qualification evidence"),
            )
        )
    if "prepare_outreach" in outcomes:
        fields.append(DeliverableFieldRequirement(field_key="drafts", source_text="introduction drafts"))
    if "observe_web_page" in outcomes:
        fields.extend(
            (
                DeliverableFieldRequirement(field_key="source_url", source_text="source URL"),
                DeliverableFieldRequirement(field_key="final_url", source_text="final URL"),
                DeliverableFieldRequirement(field_key="title", source_text="page title"),
                DeliverableFieldRequirement(field_key="extracted_observations", source_text="observed page content"),
                DeliverableFieldRequirement(field_key="observation_timestamp", source_text="observation timestamp"),
                DeliverableFieldRequirement(field_key="browser_trace", source_text="browser step trace"),
                DeliverableFieldRequirement(field_key="blocked_requests", source_text="blocked requests"),
                DeliverableFieldRequirement(field_key="observation_satisfied", source_text="observation completion"),
            )
        )
    if "verify_public_identity" in outcomes:
        fields.extend(
            (
                DeliverableFieldRequirement(field_key="source_url", source_text="source URL"),
                DeliverableFieldRequirement(field_key="expected_company", source_text="expected company"),
                DeliverableFieldRequirement(field_key="expected_industry", source_text="expected industry"),
                DeliverableFieldRequirement(field_key="expected_location", source_text="expected location"),
                DeliverableFieldRequirement(field_key="identity_status", source_text="identity status"),
                DeliverableFieldRequirement(field_key="identity_evidence_urls", source_text="identity evidence URLs"),
                DeliverableFieldRequirement(field_key="identity_match_reasons", source_text="identity match reasons"),
                DeliverableFieldRequirement(field_key="identity_gaps", source_text="identity gaps"),
            )
        )

    return DeliverableRequest(
        scope="mission" if {"observe_web_page", "verify_public_identity"}.intersection(outcomes) else "per_prospect",
        fields=tuple(dict((field.field_key, field) for field in fields).values()),
    )


def _acceptance_score_threshold(intent: MissionIntent) -> int:
    """Keep mission acceptance aligned with the qualification action contract."""

    if is_ranking_only_instruction(intent.objective):
        return 0
    if (
        intent.qualification_quantity is not None
        or "observe_contacts" in intent.requested_outcomes
        or "internal_crm_source" in set(intent.context_requirements)
        or "hubspot_source" in set(intent.context_requirements)
    ):
        return 5
    return 7


def _integrations_for_credential(record: object) -> set[str]:
    """Map persisted credential rows to integration tokens used by the resolver."""

    found: set[str] = set()
    provider = str(getattr(record, "provider", "") or "").strip().lower()
    credential_id = str(getattr(record, "credential_id", "") or "").strip().lower()
    hosts_raw = getattr(record, "trusted_destination_hosts", None) or []
    hosts = {str(host).strip().lower() for host in hosts_raw if str(host).strip()}

    # SMTP is send-only — never treat it as Gmail (gtm.email_check requires Gmail API).
    is_smtp = "smtp" in credential_id or (
        provider == "external_email" and str(getattr(record, "integration", "") or "").lower() == "smtp"
    )
    if is_smtp:
        found.add("smtp")
    elif provider == "external_email" or "gmail" in credential_id or "gmail.googleapis.com" in hosts:
        found.add("gmail")
    if provider == "external_crm" or "hubspot" in credential_id or "hubapi.com" in " ".join(hosts):
        found.add("hubspot")
    # Credential-id first so Contacts never masquerades as Calendar via shared API host.
    if "google-contacts" in credential_id or "contacts" in credential_id or "people.googleapis.com" in hosts:
        found.add("google_contacts")
    if (
        "google-calendar" in credential_id
        or ("calendar" in credential_id and "contacts" not in credential_id)
        or (
            "www.googleapis.com" in hosts
            and "people.googleapis.com" not in hosts
            and "google-contacts" not in credential_id
        )
    ):
        found.add("google_calendar")
    if "salesforce" in credential_id or any("salesforce.com" in host for host in hosts):
        found.add("salesforce")
    if "linkedin" in credential_id or "api.linkedin.com" in hosts:
        found.add("linkedin")
    if "github" in credential_id or "api.github.com" in hosts:
        found.add("github")

    # Explicit integration attr if present on future schemas / projections.
    integration = getattr(record, "integration", None)
    if isinstance(integration, str) and integration.strip():
        found.add(integration.strip().lower())
    return found


def _connected_sets(
    db: Session | None, tenant_id: str
) -> tuple[set[str], set[str], dict[str, tuple[str, str]], dict[str, str]]:
    """Return credential ids, integrations, preferred (id, type) per integration, type by id."""

    if db is None:
        return set(), set(), {}, {}
    try:
        records = ProviderRuntimeCredentialRepository(db).list_for_tenant(tenant_id=tenant_id)
    except Exception:
        return set(), set(), {}, {}
    credential_ids: set[str] = set()
    integrations: set[str] = set()
    preferred_by_integration: dict[str, tuple[str, str]] = {}
    type_by_credential_id: dict[str, str] = {}
    for record in records:
        if getattr(record, "revoked", False) or getattr(record, "deleted", False):
            continue
        if getattr(record, "enabled", True) is False:
            continue
        cred_id = str(record.credential_id)
        cred_type = str(getattr(record, "credential_type", "") or "api_key").strip() or "api_key"
        credential_ids.add(cred_id)
        type_by_credential_id[cred_id] = cred_type
        for integ in _integrations_for_credential(record):
            integrations.add(integ)
            preferred_by_integration.setdefault(integ, (cred_id, cred_type))
    for catalog_id, integ in (
        ("gmail-email", "gmail"),
        ("hubspot-crm", "hubspot"),
        ("google-calendar-read", "google_calendar"),
        ("google-contacts-read", "google_contacts"),
        ("salesforce-read", "salesforce"),
        ("linkedin-read", "linkedin"),
        ("github-read", "github"),
    ):
        if catalog_id in type_by_credential_id and integ in preferred_by_integration:
            preferred_by_integration[integ] = (catalog_id, type_by_credential_id[catalog_id])
    return credential_ids, integrations, preferred_by_integration, type_by_credential_id


def _load_charter(db: Session | None, tenant_id: str) -> Any:
    if db is None:
        return default_operating_charter()
    profile = BusinessProfileRepository(db).get_active_profile_for_tenant(tenant_id=tenant_id)
    facts = getattr(profile, "approved_facts", None) if profile is not None else None
    if not isinstance(facts, dict):
        facts = {}
    return load_operating_charter(approved_facts=facts)


class MissionCompositionService:
    """Coordinates intent → jobs → abilities → proposal without runtime authority."""

    def __init__(self, db: Session | None = None, *, planner_provider: StructuredPlannerProvider | None = None) -> None:
        self._db = db
        self._planner_provider = planner_provider

    def compose(
        self,
        *,
        tenant_id: str,
        instruction: str,
        actor_id: str | None = None,
        interpretation_thread_id: str | None = None,
        requested_allowed_actions: list[str] | None = None,
        persist_proposal: bool = True,
        reconstruct_scopes: bool = True,
    ) -> MissionCompositionRecord:
        if not instruction or not instruction.strip():
            raise MissionCompositionError(code="INSTRUCTION_REQUIRED", message="instruction is required")

        # Preserve exact raw instruction; validation uses strip only for emptiness.
        raw_instruction = instruction
        thread_id = (interpretation_thread_id or "").strip() or str(uuid.uuid4())
        prior = load_thread_failure_context(
            tenant_id=tenant_id,
            actor_id=actor_id,
            interpretation_thread_id=thread_id,
            db=self._db,
        )

        profile = None
        if self._db is not None:
            profile = BusinessProfileRepository(self._db).get_active_profile_for_tenant(tenant_id=tenant_id)
        intent, tenant_semantic_overrides, tenant_override_conflicts = interpret_instruction_with_profile(
            raw_instruction,
            profile=profile,
            reconstruct_scopes=reconstruct_scopes,
        )
        if intent.objective_scope_status is not None:
            return self._compose_scope_preview(
                tenant_id=tenant_id,
                instruction=raw_instruction,
                intent=intent,
                actor_id=actor_id,
                thread_id=thread_id,
                requested_allowed_actions=requested_allowed_actions,
                persist_proposal=persist_proposal,
            )
        # Escalation only for same actor+thread interpretation failures (durable required).
        if prior and prior.get("durable") and intent.ambiguity and not intent.interpretation_ready:
            shared = set(prior.get("unresolved_fields") or []) & {c.field for c in intent.ambiguity}
            if shared:
                example = (
                    "Find five roofing companies in Northwest Arkansas, qualify them, "
                    "and prepare draft emails for review without sending them."
                )
                escalated = []
                for item in intent.ambiguity:
                    if item.field in shared:
                        escalated.append(
                            item.model_copy(
                                update={
                                    "question": (
                                        f"{item.question} The revised mission still does not include "
                                        f"required detail for '{item.field}'. Restate the full mission "
                                        f"in this form: '{example}'"
                                    )[:1000]
                                }
                            )
                        )
                    else:
                        escalated.append(item)
                intent = intent.model_copy(update={"ambiguity": escalated})

        charter = narrow_operating_charter(_load_charter(self._db, tenant_id), requested_allowed_actions)
        connected_ids, connected_integrations, preferred_creds, type_by_id = _connected_sets(self._db, tenant_id)
        internal_capacity: int | None = None
        if self._db is not None and coverage_mode_for_intent(intent) == "internal_crm":
            internal_capacity = TenantInternalRecordRepository(self._db).count_records(
                tenant_id=tenant_id,
                record_type="account",
            )
        coverage_assessment = assess_coverage(intent, internal_capacity=internal_capacity)
        epistemic_context = build_epistemic_context(intent, coverage_assessment)
        jobs = route_jobs_for_intent(intent)
        know_how = select_vertical_know_how(
            intent.requested_outcomes,
            context_requirements=intent.context_requirements,
        )
        if know_how is not None:
            validate_know_how_runtime_references(know_how)
        planner_proposal: dict[str, Any] | None = None
        planner_provenance: dict[str, Any] | None = None
        if know_how is not None and self._planner_provider is not None:
            material_clauses = tuple(
                {
                    "clause_id": clause.clause_id,
                    "text": clause.text,
                    "mapped_outcomes": list(clause.mapped_outcomes),
                    "status": clause.status,
                }
                for clause in intent.interpreted_clauses
                if clause.material
            )
            request = PlannerRequest(
                instruction=raw_instruction,
                raw_instruction_sha256=hashlib.sha256(raw_instruction.encode("utf-8")).hexdigest(),
                know_how_id=know_how.know_how_id,
                know_how_version=know_how.know_how_version,
                allowed_job_keys=tuple(job_key for stage in know_how.stages for job_key in stage.job_keys),
                material_clauses=material_clauses,
            )
            try:
                planner_result = self._planner_provider.propose(request)
                validate_planner_proposal(
                    planner_result.proposal,
                    know_how=know_how,
                    expected_material_clause_ids={str(item["clause_id"]) for item in material_clauses},
                    required_job_keys={job.job_key for job in jobs},
                    connected_integrations=connected_integrations,
                    intent=intent,
                )
            except Exception as exc:
                planner_provenance = {
                    "status": "rejected",
                    "reason_code": f"PLANNER_{type(exc).__name__.upper()}",
                    "message": str(exc)[:500],
                    "grants_execution_authority": False,
                }
            else:
                planner_proposal = planner_result.proposal.model_dump(mode="json")
                planner_provenance = {
                    "status": "validated_proposal",
                    "provider": planner_result.provider,
                    "model": planner_result.model,
                    "provider_request_id": planner_result.provider_request_id,
                    "instruction_sha256": request.raw_instruction_sha256,
                    "grants_execution_authority": False,
                }
                jobs = [
                    job_for_intent(BUSINESS_JOBS_BY_KEY[item.job_key], intent) for item in planner_result.proposal.jobs
                ]
        selections, missing = resolve_jobs(
            jobs,
            intent=intent,
            charter=charter,
            connected_credential_ids=connected_ids,
            connected_integrations=connected_integrations,
            preferred_credential_by_integration=preferred_creds,
            credential_type_by_id=type_by_id,
        )
        if epistemic_context.budget_status == "exceeded":
            missing.append(
                {
                    "kind": "epistemic_budget_exceeded",
                    "message": "; ".join(epistemic_context.budget_excesses),
                }
            )
        semantic_selection = build_semantic_selection(
            instruction=intent.normalized_instruction,
            requested_outcomes=intent.requested_outcomes,
            selected_job_keys=(job.job_key for job in jobs),
            tenant_overrides=tenant_semantic_overrides,
            tenant_override_conflicts=tenant_override_conflicts,
        )
        for conflict in semantic_selection.conflicts:
            missing.append({"kind": "semantic_conflict", "message": conflict})
        planner_compile_error: str | None = None
        try:
            planned_steps = compile_planned_steps(selections, intent=intent)
        except ValueError as exc:
            # Keep named jobs even when a selected action cannot bind inputs.
            # This is a planner gap on the shared envelope, not an API abort
            # and not an interpretation failure.
            planner_compile_error = str(exc)
            try:
                planned_steps = compile_planned_steps(selections, intent=None)
            except ValueError:
                planned_steps = []
        job_assignments = compile_job_assignments(selections, intent=intent)
        task_graph_preview = compile_task_graph_preview(
            planned_steps,
            selections=selections,
        )
        intelligence_envelope = build_intelligence_envelope(
            tenant_id=tenant_id,
            instruction=raw_instruction,
            intent=intent,
            jobs=jobs,
            planned_steps=planned_steps,
            selections=selections,
            missing_connections=missing,
            planner_provenance=planner_provenance,
            planner_proposal=planner_proposal,
            planner_compile_error=planner_compile_error,
        )
        allowed_actions = [
            item.action_name for item in selections if item.selection_status == "selected" and item.readiness == "ready"
        ]
        forbidden = list(intent.effective_forbidden_actions())
        approval_gates: list[str] = []
        if any(
            item.side_effect_class in {"external_send", "external_write", "external_publish"} for item in selections
        ):
            approval_gates.append("review_before_external_side_effect")
        if intent.approval_preference:
            approval_gates.append(intent.approval_preference)

        ready_job_keys = {
            item.job_key for item in selections if item.selection_status == "selected" and item.readiness == "ready"
        }
        required_jobs_ready = all(job.job_key in ready_job_keys for job in jobs if job.maturity == "runtime_bound")
        interpretation_ok = bool(intent.interpretation_ready) and not intent.ambiguity
        composition_ok = bool(allowed_actions) and required_jobs_ready and not semantic_selection.conflicts
        connection_blocked = bool(missing) and not composition_ok
        blocking_gaps = [gap for gap in intelligence_envelope.layer_gaps if gap.blocking]
        ready_to_start = (
            interpretation_ok
            and composition_ok
            and not connection_blocked
            and not blocking_gaps
            and coverage_assessment.ready
        )
        named_work = bool(jobs)

        if not named_work:
            proposal_status: str = "interpretation_failed"
        elif connection_blocked:
            proposal_status = "connection_required"
        elif blocking_gaps or not composition_ok or not coverage_assessment.ready:
            proposal_status = "gaps_open"
        else:
            proposal_status = "proposal_ready"

        record = MissionCompositionRecord(
            schema_version=COMPOSITION_SCHEMA_VERSION,
            proposal_id=str(uuid.uuid4()),
            interpretation_thread_id=thread_id,
            proposal_status=proposal_status,  # type: ignore[arg-type]
            instruction=raw_instruction,
            raw_instruction=raw_instruction,
            normalized_instruction=intent.normalized_instruction or raw_instruction,
            intent=intent,
            job_assignments=job_assignments,
            ability_selections=selections,
            forbidden_actions=forbidden,
            allowed_actions=allowed_actions,
            allowed_actions_provenance=AllowedActionsProvenance(),
            requested_allowed_actions=requested_allowed_actions,
            missing_connections=missing,
            approval_gates=sorted(set(approval_gates)),
            planned_steps=planned_steps,
            intelligence_envelope=intelligence_envelope,
            coverage_assessment=coverage_assessment,
            epistemic_context=epistemic_context,
            task_graph_preview=task_graph_preview,
            planner_proposal=planner_proposal,
            planner_provenance=planner_provenance,
            clarifications=clarifications_from_layer_gaps(
                intelligence_envelope.layer_gaps,
                existing=list(intent.ambiguity),
            ),
            ready_to_start=ready_to_start,
            composition_provenance=CompositionProvenance(
                authority_class="read_model",
                know_how_id=know_how.know_how_id if know_how is not None else None,
                know_how_version=know_how.know_how_version if know_how is not None else None,
                components_active=list(intent.components_executed or intent.components_active),
                semantic_selection=semantic_selection,
            ),
        )
        # Only interpretation failures escalate via thread history.
        failure_count = 0
        superseded_id = None
        if proposal_status == "interpretation_failed" and prior and prior.get("durable"):
            failure_count = int(prior.get("repeated_failure_count") or 0)
            superseded_id = str(prior["proposal_id"]) if prior.get("proposal_id") else None
        if persist_proposal:
            put_proposal(
                tenant_id=tenant_id,
                record=record,
                db=self._db,
                actor_id=actor_id,
                normalized_instruction=intent.normalized_instruction or raw_instruction,
                repeated_failure_count=failure_count,
                superseded_proposal_id=superseded_id,
                require_durable=False,
            )
            if superseded_id and proposal_status == "interpretation_failed":
                mark_superseded(
                    tenant_id=tenant_id,
                    proposal_id=superseded_id,
                    superseding_proposal_id=record.proposal_id,
                    db=self._db,
                )
        return record

    def _compose_scope_preview(
        self,
        *,
        tenant_id: str,
        instruction: str,
        intent: MissionIntent,
        actor_id: str | None,
        thread_id: str,
        requested_allowed_actions: list[str] | None,
        persist_proposal: bool,
    ) -> MissionCompositionRecord:
        """Reuse ordinary composition for each verified local meaning.

        Local planning and governance own execution readiness. Acceptance is
        independently evaluated after the governed tasks return; a missing
        result verifier must not discard otherwise executable local plans.
        """
        from backend.services.mission_composition.action_inputs import build_action_input
        from backend.services.tools.action_registry import get_default_action_registry

        previews = []
        children = MissionCompositionService(self._db)  # existing deterministic planner; no external planner call
        clarifications = []
        for scope in intent.objective_scopes:
            child = children.compose(
                tenant_id=tenant_id,
                instruction=scope.canonical_instruction,
                requested_allowed_actions=requested_allowed_actions,
                persist_proposal=False,
                reconstruct_scopes=False,
            )
            if reciprocal_material(child.intent) != reciprocal_material(scope.intent):
                raise MissionCompositionError(
                    code="SCOPE_RECONSTRUCTION_DIVERGED", message="Local meaning changed during plan reconstruction"
                )
            witnesses = []
            for selection in child.ability_selections:
                try:
                    payload = build_action_input(
                        action_name=selection.action_name, intent=child.intent, vertical_role=selection.vertical_role
                    )
                    definition = get_default_action_registry().get(selection.action_name)
                    if definition.input_model is not None:
                        definition.input_model.model_validate(payload)
                    witnesses.append(
                        ScopedActionInput(job_key=selection.job_key, action_name=selection.action_name, input=payload)
                    )
                except (ValueError, TypeError, KeyError) as exc:
                    witnesses.append(
                        ScopedActionInput(
                            job_key=selection.job_key, action_name=selection.action_name, error=str(exc)[:500]
                        )
                    )
            previews.append(
                ScopedCompositionPreview(
                    scope_id=scope.scope_id,
                    named_job_keys=child.intelligence_envelope.named_job_keys if child.intelligence_envelope else (),
                    job_assignments=child.job_assignments,
                    ability_selections=child.ability_selections,
                    planned_steps=scope_planned_steps(scope.scope_id, child.planned_steps),
                    action_inputs=witnesses,
                    clarifications=child.clarifications,
                    local_plan_ready=child.ready_to_start and not any(w.error for w in witnesses),
                    acceptance_contract=build_mission_acceptance_contract(
                        child.intent, score_threshold_10=_acceptance_score_threshold(child.intent)
                    ),
                    expected_deliverable=_runtime_deliverable_request(child.intent),
                )
            )
            clarifications.extend(child.clarifications)
        ready = scoped_plans_executable(intent, previews)
        steps: list[PlannedStepPreview] = []
        if ready:
            for preview in previews:
                for step in preview.planned_steps:
                    steps.append(step.model_copy(update={"sequence": len(steps) + 1}))
        selections = [item for preview in previews for item in preview.ability_selections] if ready else []
        assignments = [item for preview in previews for item in preview.job_assignments] if ready else []
        actions = sorted(
            {
                item.action_name
                for item in selections
                if item.selection_status == "selected" and item.readiness == "ready"
            }
        )
        code = (
            "independent_scope_runtime_binding"
            if intent.objective_scope_status == "complete"
            else "source_scope_unresolved"
        )
        message = (
            "Independent objectives reconstructed, but at least one local plan is not executable. "
            "No combined graph was created."
            if intent.objective_scope_status == "complete"
            else "Some independent objectives were reconstructed, but remaining material source is unresolved. No executable graph was created."
        )
        # Actual local plan holds remain distinct from unresolved source meaning.
        # No substitution of a flattened global selection.
        structural = Clarification(field="planner.scoped_result_binding", question=message, reason=code)
        clarification_items = [structural, *clarifications]
        record = MissionCompositionRecord(
            schema_version=COMPOSITION_SCHEMA_VERSION,
            proposal_id=str(uuid.uuid4()),
            interpretation_thread_id=thread_id,
            proposal_status="proposal_ready" if ready else "gaps_open",
            instruction=instruction,
            raw_instruction=instruction,
            normalized_instruction=intent.normalized_instruction or instruction,
            intent=intent,
            requested_allowed_actions=requested_allowed_actions,
            scoped_previews=previews,
            forbidden_actions=intent.effective_forbidden_actions(),
            allowed_actions=actions,
            job_assignments=assignments,
            ability_selections=selections,
            planned_steps=steps,
            task_graph_preview=compile_task_graph_preview(steps, selections=selections),
            clarifications=[] if ready else clarification_items[:40],
            ready_to_start=ready,
        )
        if persist_proposal:
            put_proposal(
                tenant_id=tenant_id,
                record=record,
                db=self._db,
                actor_id=actor_id,
                normalized_instruction=record.normalized_instruction,
                require_durable=False,
            )
        return record

    def confirm(
        self,
        *,
        tenant_id: str,
        proposal_id: str | None = None,
        composition: MissionCompositionRecord | MissionIntent | dict[str, Any] | None = None,
        actor_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Persist mission intake + plan + task graph from a composition proposal.

        Does not materialize runtime tasks, admit to queue, or invoke tools.
        """
        if self._db is None:
            raise MissionCompositionError(code="DB_REQUIRED", message="database session is required for confirm")

        key = (idempotency_key or "").strip() or None
        if not proposal_id:
            raise MissionCompositionError(code="PROPOSAL_REQUIRED", message="server proposal identity is required")
        cached = get_proposal(tenant_id=tenant_id, proposal_id=proposal_id, db=self._db, lock=True)
        if cached is None:
            raise MissionCompositionError(code="PROPOSAL_NOT_FOUND", message="proposal_id not found for tenant")
        if composition is not None:
            supplied = composition.model_dump() if isinstance(composition, MissionCompositionRecord) else composition
            if not isinstance(supplied, dict) or (
                supplied.get("proposal_id", proposal_id) != proposal_id
                or supplied.get("instruction", cached.instruction) != cached.instruction
                or (
                    "requested_allowed_actions" in supplied
                    and supplied["requested_allowed_actions"] != cached.requested_allowed_actions
                )
            ):
                raise MissionCompositionError(
                    code="PROPOSAL_CONFLICT", message="client composition differs from server proposal; recompose"
                )
        receipt = cached.confirm_receipt
        if isinstance(receipt, dict) and receipt.get("mission_id"):
            return {
                "mission_id": str(receipt["mission_id"]),
                "proposal_id": proposal_id,
                "plan_id": str(receipt["plan_id"]),
                "allowed_actions": list(receipt["allowed_actions"]),
                "forbidden_actions": list(receipt["forbidden_actions"]),
                "task_graph": dict(receipt["task_graph"]),
                "ready_to_start": bool(receipt["ready_to_start"]),
                "runtime_queued": False,
                "grants_execution_authority": False,
                "next_steps": list(receipt["next_steps"]),
            }
        record = self.compose(
            tenant_id=tenant_id,
            instruction=cached.instruction,
            actor_id=actor_id,
            interpretation_thread_id=cached.interpretation_thread_id,
            requested_allowed_actions=cached.requested_allowed_actions,
            persist_proposal=False,
        ).model_copy(update={"proposal_id": proposal_id})

        if not record.allowed_actions:
            raise MissionCompositionError(
                code="NO_RUNTIME_ACTIONS",
                message="composition has no runtime-ready allowed_actions",
            )
        if not record.ready_to_start:
            raise MissionCompositionError(
                code="PROPOSAL_NOT_READY",
                message=(
                    "composition is not ready_to_start; resolve missing connections, "
                    "charter blocks, or required jobs before confirm"
                ),
            )

        success_criteria = [
            {
                "description": item.description,
                "evidence": ["composition evidence package", "action_result_evidence"],
            }
            for item in record.intent.success_criteria
        ]
        if not success_criteria:
            success_criteria = [
                {
                    "description": "At least 1 composition deliverable with governed evidence",
                    "evidence": ["action_result_evidence"],
                }
            ]
        constraints: list[dict[str, Any]] = [
            {
                "name": item[:120],
                "description": item,
                "hard": True,
            }
            for item in record.intent.constraints
        ]
        if "gtm.email_send" in record.forbidden_actions or record.intent.send_policy.mode in {
            "forbid",
            "conditional",
        }:
            if not any("do not send" in c["description"].lower() for c in constraints):
                mode = record.intent.send_policy.mode
                constraints.append(
                    {
                        "name": "Send policy",
                        "description": (
                            "Do not send messages; drafts require human review before any future send."
                            if mode == "forbid"
                            else f"Send is conditional ({record.intent.send_policy.condition}); "
                            "not authorized for immediate delivery."
                        ),
                        "hard": True,
                    }
                )

        scope_limits = [
            (
                (
                    f"{entity.attributes.get('requested_quantity', 'All')} {entity.attributes['object_type']} records in {entity.attributes['connector']}"
                    + (
                        " " + express_company_attribute_filter(entity.attributes["company_attribute_filter"])
                        if entity.attributes.get("company_attribute_filter")
                        else ""
                    )
                    + (" and their associated contacts" if entity.attributes.get("related_object") == "contact" else "")
                    + (
                        "; inspect missing attributes: " + ", ".join(entity.attributes["missing_attribute_fields"])
                        if entity.attributes.get("missing_attribute_fields")
                        else ""
                    )
                    + " only"
                )
                if crm_collection_scope_key(entity) is not None
                else f"{entity.location or 'region'} {entity.industry or entity.type} prospects only".strip()
            )
            for entity in record.intent.target_entities
        ] or ["composition-selected outcomes for this mission only"]

        try:
            validate_mission_intake_prompt(
                objective=record.intent.objective,
                success_criteria=success_criteria,
                constraints=constraints,
                scope_limits=scope_limits,
                allowed_actions=record.allowed_actions,
                operator_notes=(
                    f"Composed from proposal {record.proposal_id}; abilities selected by mission_composition_engine."
                ),
                allow_legacy_v1=False,
                # Confirmation recomposed server-side against the active tenant
                # profile. The quality owner may observe the same verified
                # source names; no client supplies these relationships.
                learned_source_terms=learned_source_terms(record.composition_provenance.semantic_selection)
                if record.composition_provenance.semantic_selection
                else (),
            )
        except MissionIntakeQualityDeniedError as exc:
            raise MissionCompositionError(
                code="INTAKE_QUALITY",
                message=exc.to_detail().get("message", str(exc)),
                violations=[item.model_dump(mode="json") for item in exc.violations],
            ) from exc

        quota = QuotaEnforcementService(self._db)
        tid = uuid.UUID(str(tenant_id))
        try:
            quota.enforce_mission_budget_gate(tid, None)
            quota.check_and_record_mission_creation(tid)
        except BudgetGateDeniedError as exc:
            raise MissionCompositionError(code="BUDGET_DENIED", message=str(exc)) from exc
        except QuotaExceededError as exc:
            raise MissionCompositionError(code="QUOTA_EXCEEDED", message=str(exc)) from exc

        deliverable_runtime_state = build_deliverable_runtime_state(
            _runtime_deliverable_request(record.intent) if not record.scoped_previews else None,
            coverage_assessment=record.coverage_assessment,
            epistemic_context=record.epistemic_context,
            know_how=select_vertical_know_how(
                record.intent.requested_outcomes,
                context_requirements=record.intent.context_requirements,
            )
            or REVOPS_V1_KNOW_HOW,
            minimum_rows=record.intent.requested_quantity or 0,
            minimum_rows_by_artifact={
                "qualified_prospects": record.intent.qualification_quantity or record.intent.requested_quantity or 0,
                "introduction_drafts": record.intent.qualification_quantity or record.intent.requested_quantity or 0,
            },
            shadow_preview=try_build_shadow_preview(
                proposal_id=record.proposal_id,
                preview_id=f"{record.proposal_id}:shadow",
                task_graph=record.task_graph_preview,
                planned_artifact_keys=tuple(step.output_contract for step in record.planned_steps),
                coverage_assessment=record.coverage_assessment,
                epistemic_context=record.epistemic_context,
            ),
            graph_lineage=record.composition_provenance.graph_lineage,
        )
        intake = build_mission_intake_metadata(
            success_criteria=success_criteria,
            constraints=constraints,
            operator_notes=f"Composed from proposal {record.proposal_id} by mission_composition_engine",
            context={
                "composition": {
                    "proposal_id": record.proposal_id,
                    "schema_version": record.schema_version,
                    "instruction": record.instruction,
                    "job_assignments": [item.model_dump(mode="json") for item in record.job_assignments],
                    "ability_selections": [item.model_dump(mode="json") for item in record.ability_selections],
                    "intelligence_envelope": (
                        record.intelligence_envelope.model_dump(mode="json")
                        if record.intelligence_envelope is not None
                        else None
                    ),
                    "forbidden_actions": record.forbidden_actions,
                    "allowed_actions_provenance": record.allowed_actions_provenance.model_dump(mode="json"),
                    "missing_connections": record.missing_connections,
                    "composition_provenance": record.composition_provenance.model_dump(mode="json"),
                    "coverage_assessment": (
                        record.coverage_assessment.model_dump(mode="json")
                        if record.coverage_assessment is not None
                        else None
                    ),
                    "epistemic_context": (
                        record.epistemic_context.model_dump(mode="json")
                        if record.epistemic_context is not None
                        else None
                    ),
                    "actor_id": actor_id,
                    **(
                        {DELIVERABLE_RUNTIME_STATE_METADATA_KEY: deliverable_runtime_state}
                        if deliverable_runtime_state is not None
                        else {}
                    ),
                    "acceptance_contract": composition_acceptance_contract(
                        record, score_threshold_10=_acceptance_score_threshold(record.intent)
                    ),
                }
            },
            priority="normal",
            approval_required=bool(record.approval_gates),
            approval_expectations=list(record.approval_gates),
            budget_limits=None,
            scope_limits=scope_limits,
            allowed_actions=list(record.allowed_actions),
            requested_allowed_actions=record.requested_allowed_actions,
            allowed_tools=[],
            allow_legacy_v1=False,
        )

        mission = MissionRepository(self._db).add(
            Mission(
                tenant_id=str(tenant_id),
                objective=record.intent.objective,
                status=MissionState.PLANNED.value,
                compliance_category="operational",
                jurisdiction="US-ALL",
                metadata_json=intake,
            )
        )

        plan_body = compile_plan_payload(
            objective=record.intent.objective,
            steps=record.planned_steps,
            success_criteria=[item.description for item in record.intent.success_criteria],
            constraints=list(record.intent.constraints),
        )
        plan_metadata = build_mission_plan_contract_metadata(**plan_body)
        plan = MissionPlanRepository(self._db).create_or_get_active_for_mission(
            mission=mission,
            status=MissionPlanStatus.DRAFT.value,
            metadata_json=plan_metadata,
        )

        graph = compile_task_graph_preview(
            record.planned_steps,
            selections=list(record.ability_selections),
        )
        graph_metadata = build_mission_task_graph_contract_metadata(
            nodes=graph.get("nodes") if isinstance(graph.get("nodes"), list) else [],
            edges=graph.get("edges") if isinstance(graph.get("edges"), list) else [],
            metadata={
                "generated_by": "mission_composition_engine",
                "proposal_id": record.proposal_id,
                "operator_notes": "Confirmed composition graph; runtime admission not performed.",
            },
        )
        # Persist task graph on mission metadata (same storage as mission routes).
        from backend.domain.mission import MISSION_TASK_GRAPH_METADATA_KEY

        mission_metadata = dict(mission.metadata_json or {})
        normalized_graph = normalize_mission_task_graph_contract_metadata(graph_metadata)
        mission_metadata[MISSION_TASK_GRAPH_METADATA_KEY] = normalized_graph
        # keep intake
        if MISSION_INTAKE_METADATA_KEY not in mission_metadata and MISSION_INTAKE_METADATA_KEY in intake:
            mission_metadata[MISSION_INTAKE_METADATA_KEY] = intake[MISSION_INTAKE_METADATA_KEY]
        mission.metadata_json = mission_metadata
        self._db.flush()

        result = {
            "mission_id": str(mission.id),
            "proposal_id": record.proposal_id,
            "plan_id": str(plan.id),
            "allowed_actions": list(record.allowed_actions),
            "forbidden_actions": list(record.forbidden_actions),
            "task_graph": normalized_graph,
            "ready_to_start": record.ready_to_start,
            "runtime_queued": False,
            "grants_execution_authority": False,
            "next_steps": [
                "POST /v1/missions/{mission_id}/materialize-graph",
                "POST /v1/missions/{mission_id}/runtime-admission",
                "POST /v1/missions/{mission_id}/runtime-task-materialization",
                "POST /v1/missions/{mission_id}/runtime-queue-admission",
            ],
        }
        receipt = {
            "idempotency_key": key,
            "mission_id": result["mission_id"],
            "proposal_id": result["proposal_id"],
            "plan_id": result["plan_id"],
            "allowed_actions": result["allowed_actions"],
            "forbidden_actions": result["forbidden_actions"],
            "task_graph": result["task_graph"],
            "ready_to_start": result["ready_to_start"],
            "next_steps": result["next_steps"],
        }
        stored = record.model_copy(
            update={
                "confirm_receipt": receipt,
                "proposal_status": "confirmed",
                "ready_to_start": True,
            }
        )
        persisted = put_proposal(
            tenant_id=tenant_id,
            record=stored,
            db=self._db,
            actor_id=actor_id,
            require_durable=True,
        )
        if not persisted:
            raise MissionCompositionError(
                code="CONFIRM_RECEIPT_PERSIST_FAILED",
                message=(
                    "mission was composed but the confirmation receipt could not be "
                    "durably stored; retry with the same idempotency_key after the store recovers"
                ),
            )
        return result

    def compile_for_mission(
        self,
        *,
        tenant_id: str,
        mission_id: uuid.UUID,
        instruction: str | None = None,
        persist: bool = True,
        source: str = "mission_compile",
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """Compile a server-owned plan/graph for an existing mission.

        Re-runs composition from the stored composition instruction when present
        (confirmed composition missions), else client instruction, else mission objective.
        Does not queue work, create leases, or invoke tools.

        Preferring stored composition.instruction avoids recompiling from the mission
        objective restatement, which is often lossy and can fail ready_to_start even
        when the original confirmed instruction was ready.

        When persist=True, replaces mission task graph + refreshes intake allowed_actions,
        supersedes stale graph admission/materialization metadata, supersedes any active
        runtime_task_materialization, and cancels planned ExecutionTasks from the prior
        materialization so queue-admission cannot enqueue stale task IDs.
        """
        if self._db is None:
            raise MissionCompositionError(code="DB_REQUIRED", message="database session is required for compile")

        repo = MissionRepository(self._db)
        mission = (
            repo.lock_for_tenant(mission_id=mission_id, tenant_id=tenant_id)
            if persist
            else repo.get_for_tenant(mission_id=mission_id, tenant_id=tenant_id)
        )
        if mission is None:
            raise MissionCompositionError(code="MISSION_NOT_FOUND", message="mission not found for tenant")

        metadata = dict(mission.metadata_json or {})
        intake = metadata.get(MISSION_INTAKE_METADATA_KEY)
        if not isinstance(intake, dict):
            intake = {}

        # Instruction resolution for compile:
        # 1) Explicit non-empty client instruction (intentional recompile) wins.
        # 2) Else stored composition.instruction (confirmed mission source of truth).
        # 3) Else mission.objective.
        # Dispatch UI omits instruction so it does not re-send lossy objective restatements.
        raw_context = intake.get("context")
        context: dict[str, Any] = raw_context if isinstance(raw_context, dict) else {}
        raw_composition = context.get("composition")
        composition: dict[str, Any] = raw_composition if isinstance(raw_composition, dict) else {}
        stored_instruction = composition.get("instruction")
        client_instruction = (instruction or "").strip()
        instruction_text = ""
        if client_instruction:
            instruction_text = client_instruction
        elif isinstance(stored_instruction, str) and stored_instruction.strip():
            instruction_text = stored_instruction.strip()
        else:
            instruction_text = str(mission.objective or "").strip()
        if not instruction_text:
            raise MissionCompositionError(
                code="INSTRUCTION_REQUIRED",
                message="mission has no objective/instruction to compile",
            )

        record = self.compose(
            tenant_id=tenant_id,
            instruction=instruction_text,
            requested_allowed_actions=requested_mission_actions(metadata),
        )
        graph_preview = compile_task_graph_preview(
            record.planned_steps,
            selections=list(record.ability_selections),
        )
        binding_manifest = _binding_manifest_from_steps(record.planned_steps)
        required_credentials = _required_credentials_from_selections(record.ability_selections)
        side_effect_summary = _side_effect_summary_from_selections(record.ability_selections)

        display_steps = [
            {
                "sequence": step.sequence,
                "step_key": step.step_key,
                "title": step.title,
                "action": step.action_name,
                "job_key": step.job_key,
                "summary": step.description,
            }
            for step in record.planned_steps
        ]

        compile_status = "ready"
        blockers: list[dict[str, str]] = []
        if not record.allowed_actions:
            compile_status = "blocked"
            blockers.append({"code": "NO_RUNTIME_ACTIONS", "message": "no runtime-ready abilities selected"})
        elif not record.ready_to_start:
            compile_status = "blocked" if not record.clarifications else "needs_clarification"
            if record.missing_connections:
                blockers.append(
                    {
                        "code": "MISSING_CONNECTIONS",
                        "message": "required connections missing for one or more jobs",
                    }
                )
            if record.clarifications:
                clarification_msgs = [
                    str(getattr(c, "question", None) or getattr(c, "reason", None) or "").strip()
                    for c in record.clarifications
                ]
                clarification_msgs = [m for m in clarification_msgs if m]
                detail = "; ".join(clarification_msgs[:5]) if clarification_msgs else ""
                blockers.append(
                    {
                        "code": "AMBIGUITY",
                        "message": (
                            f"instruction needs clarification before ready_to_start: {detail}"
                            if detail
                            else "instruction needs clarification before ready_to_start"
                        ),
                    }
                )
            if compile_status == "blocked" and not blockers:
                blockers.append(
                    {
                        "code": "PROPOSAL_NOT_READY",
                        "message": "composition is not ready_to_start",
                    }
                )

        validation_status = "valid" if compile_status == "ready" else "invalid"
        if compile_status == "needs_clarification":
            validation_status = "warning"

        graph_metadata = build_mission_task_graph_contract_metadata(
            nodes=graph_preview.get("nodes") if isinstance(graph_preview.get("nodes"), list) else [],
            edges=graph_preview.get("edges") if isinstance(graph_preview.get("edges"), list) else [],
            metadata={
                "generated_by": "ajenda-mission-compiler",
                "compiler_name": COMPILER_NAME,
                "compiler_version": COMPILER_VERSION,
                "source": source,
                "proposal_id": record.proposal_id,
                "operator_notes": "Server-compiled graph; client graph compilers are not authority.",
            },
        )
        normalized_graph = normalize_mission_task_graph_contract_metadata(graph_metadata)

        # Fingerprint + version when persisting (same as mission task-graph route).
        graph_version = 1
        if persist and compile_status == "ready":
            from datetime import UTC, datetime

            existing_graph = metadata.get(MISSION_TASK_GRAPH_METADATA_KEY)
            if isinstance(existing_graph, dict):
                prev = existing_graph.get("graph_version")
                graph_version = int(prev) + 1 if isinstance(prev, int) and prev >= 1 else 1

            # Stamp identity fields consistent with mission routes.
            import hashlib
            import json

            content = {
                "nodes": normalized_graph.get("nodes"),
                "edges": normalized_graph.get("edges"),
                "schema_version": normalized_graph.get("schema_version"),
            }
            fingerprint = (
                "sha256:" + hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode("utf-8")).hexdigest()
            )
            normalized_graph = {
                **normalized_graph,
                "mission_id": str(mission_id),
                "graph_version": graph_version,
                "graph_fingerprint": fingerprint,
            }

            # Refresh intake allowed_actions from server composition (not kitchen-sink catalog).
            intake_updated = dict(intake)
            intake_updated["allowed_actions"] = list(record.allowed_actions)
            intake_updated["forbidden_actions"] = list(record.forbidden_actions)
            context = (
                dict(intake_updated.get("context") or {}) if isinstance(intake_updated.get("context"), dict) else {}
            )
            deliverable_runtime_state = build_deliverable_runtime_state(
                _runtime_deliverable_request(record.intent) if not record.scoped_previews else None,
                coverage_assessment=record.coverage_assessment,
                epistemic_context=record.epistemic_context,
                know_how=select_vertical_know_how(
                    record.intent.requested_outcomes,
                    context_requirements=record.intent.context_requirements,
                )
                or REVOPS_V1_KNOW_HOW,
                minimum_rows=record.intent.requested_quantity or 0,
                minimum_rows_by_artifact={
                    "qualified_prospects": record.intent.qualification_quantity
                    or record.intent.requested_quantity
                    or 0,
                    "introduction_drafts": record.intent.qualification_quantity
                    or record.intent.requested_quantity
                    or 0,
                },
                shadow_preview=try_build_shadow_preview(
                    proposal_id=record.proposal_id,
                    preview_id=f"{record.proposal_id}:shadow",
                    task_graph=graph_preview,
                    planned_artifact_keys=tuple(step.output_contract for step in record.planned_steps),
                    coverage_assessment=record.coverage_assessment,
                    epistemic_context=record.epistemic_context,
                ),
                graph_lineage=record.composition_provenance.graph_lineage,
            )
            context["composition"] = {
                "proposal_id": record.proposal_id,
                "schema_version": record.schema_version,
                "instruction": record.instruction,
                "compiled_by": COMPILER_NAME,
                "compiler_version": COMPILER_VERSION,
                "source": source,
                "actor_id": actor_id,
                "job_assignments": [item.model_dump(mode="json") for item in record.job_assignments],
                "ability_selections": [item.model_dump(mode="json") for item in record.ability_selections],
                "intelligence_envelope": (
                    record.intelligence_envelope.model_dump(mode="json")
                    if record.intelligence_envelope is not None
                    else None
                ),
                # These fields are part of the confirmed composition contract.
                # Recompile is a refresh of the same mission meaning; it must not
                # erase the acceptance, authority provenance, or fail-closed gaps
                # that admission and worker rollup consume downstream.
                "forbidden_actions": list(record.forbidden_actions),
                "allowed_actions_provenance": record.allowed_actions_provenance.model_dump(mode="json"),
                "missing_connections": list(record.missing_connections),
                "composition_provenance": record.composition_provenance.model_dump(mode="json"),
                "coverage_assessment": (
                    record.coverage_assessment.model_dump(mode="json")
                    if record.coverage_assessment is not None
                    else None
                ),
                "epistemic_context": (
                    record.epistemic_context.model_dump(mode="json") if record.epistemic_context is not None else None
                ),
                "acceptance_contract": composition_acceptance_contract(
                    record, score_threshold_10=_acceptance_score_threshold(record.intent)
                ),
                **(
                    {DELIVERABLE_RUNTIME_STATE_METADATA_KEY: deliverable_runtime_state}
                    if deliverable_runtime_state is not None
                    else {}
                ),
            }
            intake_updated["context"] = context
            metadata[MISSION_INTAKE_METADATA_KEY] = intake_updated
            metadata[MISSION_TASK_GRAPH_METADATA_KEY] = normalized_graph

            now = datetime.now(UTC).isoformat()
            # Supersede stale admission so old client graphs cannot be re-used.
            adm = metadata.get(MISSION_RUNTIME_ADMISSION_METADATA_KEY)
            if isinstance(adm, dict):
                superseded_adm = dict(adm)
                superseded_adm["admission_status"] = "superseded"
                superseded_adm["updated_at"] = now
                superseded_adm["superseded_at"] = now
                superseded_adm["superseded_reason"] = "mission_recompiled"
                metadata[MISSION_RUNTIME_ADMISSION_METADATA_KEY] = superseded_adm

            # Supersede prior runtime task materialization and cancel planned tasks so
            # runtime-queue-admission cannot enqueue stale ExecutionTasks from the old graph.
            cancelled_task_ids: list[str] = []
            task_materialization = metadata.get(MISSION_RUNTIME_TASK_MATERIALIZATION_METADATA_KEY)
            if isinstance(task_materialization, dict):
                raw_task_ids = task_materialization.get("created_execution_task_ids")
                task_ids: list[uuid.UUID] = []
                if isinstance(raw_task_ids, list):
                    for raw_task_id in raw_task_ids:
                        try:
                            task_ids.append(uuid.UUID(str(raw_task_id)))
                        except ValueError:
                            continue
                if task_ids:
                    try:
                        cancelled_tasks = ExecutionTaskRepository(self._db).cancel_superseded_by_ids_for_mission(
                            tenant_id=tenant_id, mission_id=mission_id, task_ids=task_ids
                        )
                    except MaterializationInFlightError as exc:
                        raise MissionCompositionError(code="MATERIALIZATION_IN_FLIGHT", message=str(exc)) from exc
                    cancelled_task_ids = [str(task.id) for task in cancelled_tasks]
                supersede_runtime_task_materialization(
                    metadata=metadata,
                    reason="mission_recompiled",
                    updated_at=now,
                    supersession={
                        "superseded_by_graph_version": graph_version,
                        "superseded_by_graph_fingerprint": fingerprint,
                        "cancelled_execution_task_ids": cancelled_task_ids,
                    },
                )

            # Server-owned materialization (no client validation claims).
            previous_mat = metadata.get(MISSION_GRAPH_MATERIALIZATION_METADATA_KEY)
            previous_version = 0
            if isinstance(previous_mat, dict):
                prev_v = previous_mat.get("materialization_version")
                if isinstance(prev_v, int) and prev_v >= 0:
                    previous_version = prev_v
            capability_selections: list[dict[str, Any]] = []
            for node in normalized_graph.get("nodes") or []:
                if not isinstance(node, dict):
                    continue
                node_key = node.get("key") or node.get("node_key")
                if not isinstance(node_key, str) or not node_key.strip():
                    continue
                raw_cap = node.get("capability_reference")
                cap: dict[str, Any] = raw_cap if isinstance(raw_cap, dict) else {}
                capability_selections.append(
                    {
                        "node_key": node_key,
                        "capability_name": cap.get("name") or f"bridge_{node_key}",
                        "capability_version": cap.get("version") or "1.0.0",
                        "selection_reason": "Selected by ajenda-mission-compiler.",
                        "selected_by": COMPILER_NAME,
                        "alternatives_considered": [],
                    }
                )
            mat_envelope = build_graph_materialization_metadata(
                mission_id=str(mission_id),
                materialization_status="validated",
                materialization_source=COMPILER_NAME,
                materialization_source_version=COMPILER_VERSION,
                materialization_version=previous_version + 1,
                planner_provenance={
                    "planner_type": COMPILER_NAME,
                    "planner_id": COMPILER_NAME,
                    "planning_run_id": record.proposal_id,
                    "plan_schema_version": 1,
                },
                capability_selection_provenance=capability_selections,
                graph_validation_result={
                    "validation_status": "valid",
                    "summary": "Server compile validated graph structure and composition readiness.",
                    "validated_at": now,
                    "checks": [
                        {
                            "name": "compiler_ready",
                            "status": "passed",
                            "details": "compile_status=ready",
                        },
                        {
                            "name": "node_keys",
                            "status": "passed",
                            "details": f"nodes={len(capability_selections)}",
                        },
                        {
                            "name": "server_owned",
                            "status": "passed",
                            "details": "materialization authored by server compile",
                        },
                    ],
                },
                operator_review={
                    "status": "pending",
                    "notes": "Server-compiled materialization; operator review not required for draft ladder.",
                },
                graph_generation_metadata={
                    "generator": COMPILER_NAME,
                    "generation_mode": "deterministic",
                    "generated_at": now,
                    "compiler_version": COMPILER_VERSION,
                    "source_plan_version": "1",
                    "deterministic_inputs": {"source": source, "proposal_id": record.proposal_id},
                },
                deterministic_compilation_metadata={
                    "compiler_name": COMPILER_NAME,
                    "compiler_version": COMPILER_VERSION,
                    "compilation_boundary": "composition_to_task_graph",
                    "deterministic": True,
                    "input_fingerprint": fingerprint,
                    "output_fingerprint": fingerprint,
                },
                generation_notes=[
                    "Server compile wrote graph materialization; client validation claims are not accepted.",
                ],
                materialized_at=now,
                updated_at=now,
                graph_reference={
                    "metadata_key": MISSION_TASK_GRAPH_METADATA_KEY,
                    "schema_version": normalized_graph.get("schema_version"),
                    "graph_version": graph_version,
                    "graph_fingerprint": fingerprint,
                    "mission_id": str(mission_id),
                },
            )
            metadata.update(mat_envelope)

            plan_body = compile_plan_payload(
                objective=record.intent.objective,
                steps=record.planned_steps,
                success_criteria=[item.description for item in record.intent.success_criteria],
                constraints=list(record.intent.constraints),
            )
            plan_metadata = build_mission_plan_contract_metadata(**plan_body)
            MissionPlanRepository(self._db).create_or_get_active_for_mission(
                mission=mission,
                status=MissionPlanStatus.DRAFT.value,
                metadata_json=plan_metadata,
            )

            MissionRepository(self._db).update_metadata(mission=mission, metadata_json=metadata)
            self._db.flush()

        return {
            "compiler": {
                "name": COMPILER_NAME,
                "version": COMPILER_VERSION,
                "source": source,
            },
            "mission_id": str(mission_id),
            "proposal_id": record.proposal_id,
            "compile_status": compile_status,
            "blockers": blockers,
            "warnings": [
                {
                    "code": "CLARIFICATION",
                    "message": str(getattr(c, "question", None) or getattr(c, "reason", None) or "clarification"),
                }
                for c in record.clarifications
            ],
            "plan": compile_plan_payload(
                objective=record.intent.objective,
                steps=record.planned_steps,
                success_criteria=[item.description for item in record.intent.success_criteria],
                constraints=list(record.intent.constraints),
            ),
            "task_graph": normalized_graph,
            "binding_manifest": binding_manifest,
            "required_credentials": required_credentials,
            "required_approvals": list(record.approval_gates),
            "side_effect_summary": side_effect_summary,
            "validation": {
                "validation_status": validation_status,
                "summary": (
                    "Server composition compile completed."
                    if compile_status == "ready"
                    else "Server composition compile is not fully ready."
                ),
                "checks": [
                    {
                        "name": "allowed_actions_nonempty",
                        "status": "passed" if record.allowed_actions else "failed",
                        "details": f"count={len(record.allowed_actions)}",
                    },
                    {
                        "name": "ready_to_start",
                        "status": "passed" if record.ready_to_start else "failed",
                        "details": f"ready_to_start={record.ready_to_start}",
                    },
                    {
                        "name": "graph_nodes",
                        "status": "passed" if (normalized_graph.get("nodes") or []) else "failed",
                        "details": f"nodes={len(normalized_graph.get('nodes') or [])}",
                    },
                ],
                "validator": "server",
            },
            "display": {
                "steps": display_steps,
                "allowed_actions": list(record.allowed_actions),
                "forbidden_actions": list(record.forbidden_actions),
                "objective": record.intent.objective,
            },
            "persisted": bool(persist and compile_status == "ready"),
            "grants_execution_authority": False,
            "runtime_queued": False,
            "next_steps": [
                "POST /v1/missions/{mission_id}/materialize-graph",
                "POST /v1/missions/{mission_id}/runtime-admission",
                "POST /v1/missions/{mission_id}/runtime-task-materialization",
                "POST /v1/missions/{mission_id}/runtime-queue-admission",
            ],
        }


COMPILER_NAME = "ajenda-mission-compiler"
COMPILER_VERSION = "1.0.0"


def _binding_manifest_from_steps(steps: list[Any]) -> list[dict[str, Any]]:
    manifest: list[dict[str, Any]] = []
    for step in steps:
        bindings = getattr(step, "input_bindings", None) or []
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            manifest.append(
                {
                    "to_node": str(binding.get("to_step") or step.step_key),
                    "from_node": str(binding.get("from_step") or ""),
                    "output_path": str(binding.get("output_path") or ""),
                    "input_path": str(binding.get("input_path") or ""),
                    "required": True,
                    "action": step.action_name,
                }
            )
    return manifest


def _required_credentials_from_selections(selections: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in selections:
        if getattr(item, "selection_status", None) != "selected":
            continue
        if not getattr(item, "requires_connection", False) and getattr(item, "readiness", None) == "ready":
            continue
        status = "present" if getattr(item, "readiness", None) == "ready" else "missing"
        provider = None
        cred = getattr(item, "credential_reference", None)
        if isinstance(cred, dict):
            provider = cred.get("provider")
        out.append(
            {
                "action": item.action_name,
                "readiness": getattr(item, "readiness", None),
                "provider": provider,
                "status": status if getattr(item, "requires_connection", False) else "not_required",
            }
        )
    return out


def _side_effect_summary_from_selections(selections: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "action": item.action_name,
            "side_effect_class": item.side_effect_class,
            "readiness": item.readiness,
            "selection_status": item.selection_status,
        }
        for item in selections
        if item.selection_status == "selected"
    ]
