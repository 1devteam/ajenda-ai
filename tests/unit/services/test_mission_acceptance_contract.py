"""Acceptance contract parity between intent, evaluator, and legacy readers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.services.mission_acceptance import evaluate_mission_acceptance
from backend.services.mission_composition.acceptance_contract import (
    MissionAcceptanceContract,
    build_mission_acceptance_contract,
)
from backend.services.mission_composition.contracts import MissionIntent


def _intent(*outcomes: str, quantity: int | None = None) -> MissionIntent:
    return MissionIntent(
        objective="Find three software companies in Austin and write a research report",
        requested_outcomes=list(outcomes),
        requested_quantity=quantity,
    )


def _task(output: dict[str, object]) -> SimpleNamespace:
    return SimpleNamespace(metadata_json={"handler_result": {"output": output}})


def test_research_report_requires_verified_companies_not_unrequested_opportunities() -> None:
    contract = build_mission_acceptance_contract(
        _intent("research_prospects", "verify_public_identity", "synthesize_research_report", quantity=3),
        score_threshold_10=7,
    )
    assert contract["schema_version"] == 1
    assert contract["candidate_min"] == 3
    assert contract["require_verified_identity"] is True
    assert contract["research_report_required"] is True
    assert contract["market_opportunities_min"] == 0
    assert contract["require_observed_contacts"] is False
    tasks = [
        _task(
            {
                "verified_prospect_candidates": [
                    {"company": name, "identity_status": "verified"} for name in ("A", "B", "C")
                ]
            }
        ),
        _task(
            {
                "research_report": {
                    "comparison": [{"company": name, "identity_status": "verified"} for name in ("A", "B", "C")],
                    "market_opportunities": [],
                    "source_urls": ["https://example.com"],
                }
            }
        ),
    ]
    assert evaluate_mission_acceptance(tasks=tasks, contract=contract) == (True, [])


def test_report_acceptance_still_fails_without_real_results_or_report() -> None:
    contract = build_mission_acceptance_contract(
        _intent("research_prospects", "synthesize_research_report", quantity=3),
        score_threshold_10=7,
    )
    met, reasons = evaluate_mission_acceptance(
        tasks=[_task({"research_report": {"comparison": [], "market_opportunities": []}})],
        contract=contract,
    )
    assert met is False
    assert any("verified prospect identities" in reason for reason in reasons)


def test_contacts_only_required_when_explicitly_requested() -> None:
    without_contacts = build_mission_acceptance_contract(
        _intent("research_prospects", "synthesize_research_report", quantity=3),
        score_threshold_10=7,
    )
    with_contacts = build_mission_acceptance_contract(
        _intent("research_prospects", "observe_contacts", "synthesize_research_report", quantity=3),
        score_threshold_10=5,
    )
    assert without_contacts["require_observed_contacts"] is False
    assert with_contacts["require_observed_contacts"] is True
    assert with_contacts["score_threshold_10"] == 5


def test_crm_qualification_draft_and_business_review_requirements_preserved() -> None:
    contract = build_mission_acceptance_contract(
        _intent("qualify_prospects", "prepare_outreach", "persist_internal_crm", "review_business_income", quantity=3),
        score_threshold_10=5,
    )
    assert contract["qualified_min"] == 3
    assert contract["draft_min"] == 3
    assert contract["require_bound_drafts"] is True
    assert contract["internal_crm_records_min"] == 3
    assert contract["internal_crm_opportunities_min"] == 3
    assert contract["internal_crm_readback_required"] is True
    assert contract["business_review_required"] is True
    assert contract["business_opportunities_min"] == 3


def test_typed_contract_rejects_unrecognized_or_negative_requirements() -> None:
    with pytest.raises(ValidationError):
        MissionAcceptanceContract(score_threshold_10=7, market_opportunities_min=-1)
    with pytest.raises(ValidationError):
        MissionAcceptanceContract(score_threshold_10=7, unsafe_grant=True)
