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
    qualified_min: int = Field(default=0, ge=0)
    draft_min: int = Field(default=0, ge=0)
    require_bound_drafts: bool = False
    research_report_required: bool = False
    market_opportunities_min: int = Field(default=0, ge=0)
    business_review_required: bool = False
    business_opportunities_min: int = Field(default=0, ge=0)
    internal_crm_records_min: int = Field(default=0, ge=0)
    internal_crm_opportunities_min: int = Field(default=0, ge=0)
    internal_crm_readback_required: bool = False
    score_threshold_10: int = Field(ge=0, le=10)
    require_verified_identity: bool = False
    require_observed_contacts: bool = False


def build_mission_acceptance_contract(
    intent: MissionIntent, *, score_threshold_10: int
) -> dict[str, object]:
    """Derive one contract for confirmation and recompilation from the same intent.

    A generic research report requires the artifact, not speculative commercial
    opportunities. Explicit business-income review retains its own requirements.
    """
    outcomes = set(intent.requested_outcomes)
    quantity = intent.requested_quantity or 0
    qualification_quantity = intent.qualification_quantity or quantity
    crm_quantity = intent.requested_quantity or 0

    contract = MissionAcceptanceContract(
        candidate_min=(quantity or 1) if "research_prospects" in outcomes else 0,
        qualified_min=qualification_quantity if "qualify_prospects" in outcomes else 0,
        draft_min=qualification_quantity if "prepare_outreach" in outcomes else 0,
        require_bound_drafts="prepare_outreach" in outcomes
        and bool({"research_prospects", "qualify_prospects", "enrich_contacts"} & outcomes),
        research_report_required="synthesize_research_report" in outcomes,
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
    return contract.model_dump(mode="json")
