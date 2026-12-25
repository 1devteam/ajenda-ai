"""Typed, outcome-derived acceptance requirements for confirmed missions.

This module produces declarative data only. It does not grant runtime
authority, evaluate task results or transition a mission.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from backend.services.mission_composition.contracts import MissionIntent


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
    for key in ("verified_service_report_required", "service_breadth_recommendation_required"):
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
