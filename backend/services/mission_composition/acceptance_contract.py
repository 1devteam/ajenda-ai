"""Typed, outcome-derived acceptance requirements for confirmed missions.

This module produces declarative data only. It does not grant runtime
authority, evaluate task results or transition a mission.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from backend.services.mission_composition.contracts import (
    MissionCompositionRecord,
    MissionIntent,
    ScopedCompositionPreview,
)


class MissionAcceptanceContract(BaseModel):
    """Versioned persisted requirements consumed by the existing evaluator."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=1, ge=1, le=1)
    candidate_min: int = Field(default=0, ge=0)
    # Present only for an explicitly permitted verified shortfall.
    verified_candidate_target: int | None = Field(default=None, ge=1, le=20)
    qualified_min: int = Field(default=0, ge=0)
    draft_min: int = Field(default=0, ge=0)
    require_bound_drafts: bool = False
    existing_prospect_followup_required: bool = False
    research_report_required: bool = False
    verified_service_report_required: bool = False
    service_breadth_recommendation_required: bool = False
    mail_request_summary_required: bool = False
    calendar_conflict_summary_required: bool = False
    joint_commitment_summary_required: bool = False
    market_opportunities_min: int = Field(default=0, ge=0)
    approved_profile_required: bool = False
    business_review_required: bool = False
    business_opportunities_min: int = Field(default=0, ge=0)
    internal_crm_records_min: int = Field(default=0, ge=0)
    internal_crm_opportunities_min: int = Field(default=0, ge=0)
    internal_crm_readback_required: bool = False
    score_threshold_10: int = Field(ge=0, le=10)
    require_verified_identity: bool = False
    require_observed_contacts: bool = False


def build_mission_acceptance_contract(intent: MissionIntent, *, score_threshold_10: int) -> dict[str, object]:
    """Derive one contract for confirmation and recompilation from the same intent.

    A generic research report requires the artifact, not speculative commercial
    opportunities. Explicit business-income review retains its own requirements.
    """
    outcomes = set(intent.requested_outcomes)
    quantity = intent.requested_quantity or 0
    qualification_quantity = intent.qualification_quantity or quantity
    crm_quantity = intent.requested_quantity or 0

    target = intent.verified_result_target
    contract = MissionAcceptanceContract(
        candidate_min=0 if target is not None else (quantity or 1) if "research_prospects" in outcomes else 0,
        verified_candidate_target=target,
        qualified_min=qualification_quantity if "qualify_prospects" in outcomes else 0,
        draft_min=qualification_quantity if "prepare_outreach" in outcomes else 0,
        require_bound_drafts="prepare_outreach" in outcomes
        and bool({"research_prospects", "qualify_prospects", "enrich_contacts"} & outcomes),
        existing_prospect_followup_required="existing_prospect_followup" in intent.context_requirements,
        research_report_required="synthesize_research_report" in outcomes,
        verified_service_report_required="verified_service_report" in intent.context_requirements,
        service_breadth_recommendation_required="verified_service_recommendation" in intent.context_requirements,
        mail_request_summary_required="mail_request_summary" in intent.context_requirements,
        calendar_conflict_summary_required="calendar_conflict_summary" in intent.context_requirements,
        joint_commitment_summary_required="joint_commitment_summary" in intent.context_requirements,
        # No canonical intent outcome requests a specific commercial-opportunity
        # count in a generic research report. Never manufacture one.
        market_opportunities_min=0,
        approved_profile_required=outcomes == {"read_business_profile"},
        business_review_required="review_business_income" in outcomes,
        business_opportunities_min=3 if "review_business_income" in outcomes else 0,
        internal_crm_records_min=crm_quantity if "persist_internal_crm" in outcomes else 0,
        internal_crm_opportunities_min=crm_quantity if "persist_internal_crm" in outcomes else 0,
        internal_crm_readback_required="persist_internal_crm" in outcomes,
        score_threshold_10=score_threshold_10,
        require_verified_identity="research_prospects" in outcomes,
        require_observed_contacts="observe_contacts" in outcomes,
    )
    result = contract.model_dump(mode="json")
    for key in (
        "verified_service_report_required",
        "service_breadth_recommendation_required",
        "approved_profile_required",
    ):
        if not result[key]:
            result.pop(key)
    if not result["joint_commitment_summary_required"]:
        result.pop("joint_commitment_summary_required")
    if not result["existing_prospect_followup_required"]:
        result.pop("existing_prospect_followup_required")
    if not result["calendar_conflict_summary_required"]:
        result.pop("calendar_conflict_summary_required")
    if not result["mail_request_summary_required"]:
        result.pop("mail_request_summary_required")
    if target is None:
        result.pop("verified_candidate_target", None)
    return result


def scoped_acceptance_requirement(intent: MissionIntent, preview: ScopedCompositionPreview) -> dict[str, object] | None:
    """Declare the result contracts whose evidence owner can verify their scope.

    Unqualified verification is not a runtime admission decision. The caller
    preserves the local graph even when this evidence contract is unavailable.
    """
    if not preview.local_plan_ready or len(preview.planned_steps) != 1:
        return None
    step = preview.planned_steps[0]
    # The profile producer has a different result shape and source owner.
    # A profile read is a fact snapshot, not a fabricated record count.
    if (
        intent.requested_outcomes == ["read_business_profile"]
        and not intent.context_requirements
        and not intent.target_entities
        and intent.requested_quantity is None
        and step.action_name == "retrieval.hybrid_search"
        and step.output_contract == "business_profile_facts"
        and not step.depends_on
        and not step.input_bindings
        and not step.credential_reference
        and preview.expected_deliverable is None
        and preview.named_job_keys == ("intelligence.retrieve_business_profile",)
        and set(step.tool_input) == {"query", "limit"}
    ):
        return {
            "scope_id": preview.scope_id,
            "node_key": step.step_key,
            "action": step.action_name,
            "artifact": step.output_contract,
            "input": step.tool_input,
            "quantity": None,
            "acceptance": preview.acceptance_contract,
            "deliverable": None,
        }
    quantity = intent.requested_quantity
    if (
        intent.requested_outcomes != ["read_crm"]
        or set(intent.context_requirements) != {"internal_crm_source"}
        or intent.target_entities
        or not quantity
        or step.action_name != "record.search"
        or step.output_contract != "crm_records"
        or step.depends_on
        or step.input_bindings
        or step.credential_reference
        or step.tool_input != {"record_type": "account", "query": "", "limit": quantity}
        or preview.expected_deliverable is None
        or {f.field_key for f in preview.expected_deliverable.fields} != {"company_name"}
    ):
        return None
    return {
        "scope_id": preview.scope_id,
        "node_key": step.step_key,
        "action": step.action_name,
        "artifact": step.output_contract,
        "input": step.tool_input,
        "quantity": quantity,
        "acceptance": preview.acceptance_contract,
        "deliverable": preview.expected_deliverable.model_dump(mode="json"),
    }


def composition_acceptance_contract(record: MissionCompositionRecord, *, score_threshold_10: int) -> dict[str, object]:
    if record.intent.objective_scope_status is None:
        return build_mission_acceptance_contract(record.intent, score_threshold_10=score_threshold_10)
    if not record.ready_to_start or not record.scoped_previews:
        raise ValueError("independent objectives lack an executable plan")
    requirements: list[dict[str, object]] = []
    for scope, preview in zip(record.intent.objective_scopes, record.scoped_previews, strict=True):
        qualified = scoped_acceptance_requirement(scope.intent, preview)
        if qualified is not None:
            requirements.append(qualified)
            continue
        # Preserve the objective and each executable node, but never assert an
        # unsupported verification contract or count completion as proof.
        requirements.append(
            {
                "scope_id": preview.scope_id,
                "verification_status": "unqualified",
                "nodes": [
                    {"node_key": step.step_key, "action": step.action_name, "artifact": step.output_contract}
                    for step in preview.planned_steps
                ],
                "quantity": scope.intent.requested_quantity,
                "acceptance": preview.acceptance_contract,
                "deliverable": (
                    preview.expected_deliverable.model_dump(mode="json") if preview.expected_deliverable else None
                ),
            }
        )
    return {"schema_version": 1, "scope_requirements": requirements, "require_observed_contacts": False}
