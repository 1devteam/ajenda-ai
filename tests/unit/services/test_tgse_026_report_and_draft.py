"""Reconcile result-first report scope, explicit comparison criteria and stored drafts."""

from uuid import uuid4

import pytest

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.lexical import (
    send_exclusion_observations,
    verified_market_report_observation,
)
from backend.services.mission_composition.job_catalog import draft_uses_existing_prospects
from backend.services.mission_composition.service_comparison import (
    explicit_service_breadth_requested,
    service_comparison_requested,
    strongest_match_requested,
)
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation
from backend.services.tools.standalone_actions import research_synthesize_report


@pytest.mark.parametrize(
    ("text", "count", "city", "industry"),
    [
        (
            "I need a verified report for five Austin software development companies, including websites and services.",
            5,
            "Austin",
            "software development",
        ),
        (
            "Provide a verified report for 3 New York roofing companies with their services and websites.",
            3,
            "New York",
            "roofing",
        ),
        (
            "Give me a verified report for two plumbing companies in Dallas, including websites and services.",
            2,
            "Dallas",
            "plumbing",
        ),
    ],
)
def test_result_first_market_report(text, count, city, industry):
    intent = interpret_instruction(text)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"research_prospects", "synthesize_research_report"}
    assert intent.requested_quantity == count
    assert intent.quantity_provenance == "explicit"
    assert len(intent.target_entities) == 1
    target = intent.target_entities[0]
    assert (target.location, target.industry) == (city, industry)
    assert build_action_input(action_name="web.research", intent=intent)["limit"] == count


@pytest.mark.parametrize(
    "text",
    [
        "I need a verified report for five software development companies, including websites and services.",
        "I need a verified report for five austin software development companies, including websites and services.",
        "I need a verified report for five Austin Software Development companies, including websites and services.",
        "I need a verified report for five Austin existing CRM companies, including websites and services.",
        "I need a verified report for five Austin software development companies, including pricing and private contacts.",
        "I need a verified report for five Austin software development companies, including websites and services and save those to the CRM.",
        'Translate "I need a verified report for five Austin software development companies, including websites and services".',
        "If approved, I need a verified report for five Austin software development companies, including websites and services.",
    ],
)
def test_no_invented_report_market_or_unrepresented_fields(text):
    assert verified_market_report_observation(text) is None


@pytest.mark.parametrize("preposition", ["by", "using", "based on"])
def test_recommendation_criterion_aliases(preposition):
    text = f"Find three electrical companies in Austin; compare their verified services and recommend the strongest match {preposition} breadth of verified services."
    intent = interpret_instruction(text)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"research_prospects", "synthesize_research_report"}
    assert service_comparison_requested(text)
    assert strongest_match_requested(text)
    assert explicit_service_breadth_requested(text)


def test_clarification_answer_does_not_replace_send_prohibition():
    text = "Find three electrical companies in Austin, compare their verified services and recommend the strongest match. Do not send messages."
    intent = interpret_instruction(text)
    assert not intent.interpretation_ready
    assert any(c.field == "recommendation_criterion" for c in intent.ambiguity)
    assert intent.blocks_send()
    revised = text.replace(
        "recommend the strongest match.", "recommend the strongest match by breadth of verified services."
    )
    corrected = interpret_instruction(revised)
    assert corrected.interpretation_ready, corrected.interpretation_readiness_reasons
    assert corrected.blocks_send()
    assert corrected.send_policy.source == "explicit"
    assert set(corrected.requested_outcomes) == {"research_prospects", "synthesize_research_report"}


@pytest.mark.parametrize("confirmed", [False, True])
def test_report_only_recommends_confirmed_criterion(confirmed):
    objective = "Compare their verified services and recommend the strongest match"
    if confirmed:
        objective += " using breadth of verified services"
    rows = [
        {
            "company": "A",
            "website": "https://a.example",
            "identity_status": "verified",
            "source": "local_fixture",
            "services": ["a", "b"],
        },
        {
            "company": "B",
            "website": "https://b.example",
            "identity_status": "verified",
            "source": "local_fixture",
            "services": ["a"],
        },
    ]
    result = research_synthesize_report(
        ToolInvocation(action="research.synthesize_report", input={"objective": objective, "prospects": rows}),
        ActionRuntimeContext(tenant_id="t", task_id=uuid4(), mission_id=uuid4(), worker_id="w", lease_id="l"),
    ).output["research_report"]
    if confirmed:
        assert result["recommendation"]["website"] == "https://a.example"
    else:
        assert "recommendation" not in result
        assert "Recommendation criterion has not been confirmed." in result["evidence_gaps"]


@pytest.mark.parametrize(
    "text",
    [
        "Create draft follow-ups for existing prospects only, leaving the messages unsent.",
        "Prepare draft follow-ups for saved prospects, leaving the emails unsent.",
    ],
)
def test_stored_prospect_explicit_unsent(text):
    intent = interpret_instruction(text)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"read_crm", "prepare_outreach"}
    assert draft_uses_existing_prospects(intent)
    assert intent.send_policy.mode == "forbid"
    assert intent.send_policy.source == "explicit"
    assert build_action_input(action_name="record.search", intent=intent)["active_prospects_only"] is True


@pytest.mark.parametrize(
    "text",
    [
        "Create draft follow-ups for existing prospects in Dallas, leaving the messages unsent.",
        "Do not create draft follow-ups for existing prospects, leaving the messages unsent.",
        "Create draft follow-ups for existing prospects only, leaving the messages unsent?",
        "Describe leaving the messages unsent.",
    ],
)
def test_no_unbound_unsent_observation(text):
    assert not send_exclusion_observations(text)


@pytest.mark.parametrize(
    "defect", ["none", "missing", "invented", "unattributed", "missing_recommendation", "wrong_recommendation"]
)
def test_service_report_acceptance_reconciles_durable_observations(defect):
    from copy import deepcopy
    from types import SimpleNamespace

    from backend.services.mission_acceptance import evaluate_mission_acceptance
    from backend.services.mission_composition.acceptance_contract import build_mission_acceptance_contract

    objective = "Find two electrical companies in Austin and compare their verified services and recommend the strongest match using breadth of verified services."
    intent = interpret_instruction(objective)
    contract = build_mission_acceptance_contract(intent, score_threshold_10=7)
    assert contract["verified_service_report_required"] is True
    assert contract["service_breadth_recommendation_required"] is True
    rows = [
        {
            "company": "A",
            "website": "https://a.example",
            "identity_status": "verified",
            "source": "local_fixture",
            "services": ["a", "b"],
        },
        {
            "company": "B",
            "website": "https://b.example",
            "identity_status": "verified",
            "source": "local_fixture",
            "services": ["a"],
        },
    ]
    result = research_synthesize_report(
        ToolInvocation(action="research.synthesize_report", input={"objective": objective, "prospects": rows}),
        ActionRuntimeContext(tenant_id="t", task_id=uuid4(), mission_id=uuid4(), worker_id="w", lease_id="l"),
    ).output
    if defect == "missing":
        result["research_report"]["comparison"][0]["services"] = []
    elif defect == "invented":
        result["research_report"]["comparison"][0]["services"] = ["a", "b", "made up"]
    elif defect == "unattributed":
        rows = deepcopy(rows)
        rows[0]["source"] = "public"
    elif defect == "missing_recommendation":
        result["research_report"].pop("recommendation")
    elif defect == "wrong_recommendation":
        result["research_report"]["recommendation"]["website"] = "https://b.example"

    def task(action, output):
        return SimpleNamespace(
            status="completed",
            metadata_json={"tool_invocation": {"action": action}, "handler_result": {"output": output}},
        )

    verified = task("research.verify_public_candidates", {"verified_prospect_candidates": rows})
    report = task("research.synthesize_report", result)
    ok, reasons = evaluate_mission_acceptance(tasks=[verified, report], contract=contract)
    assert ok == (defect == "none"), reasons
