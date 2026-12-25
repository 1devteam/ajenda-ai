import uuid
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.services.draft_generation import generate_and_persist_draft
from backend.services.mission_acceptance import evaluate_mission_acceptance
from backend.services.mission_composition.acceptance_contract import build_mission_acceptance_contract
from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.job_catalog import (
    BUSINESS_JOBS_BY_KEY,
    draft_uses_existing_prospects,
    job_for_intent,
)
from backend.services.tools.sales_actions import record_search, sales_draft_followup
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation

OBJECTIVE = "Draft follow-up messages for existing prospects without sending them."


@pytest.mark.parametrize(
    "text",
    [
        OBJECTIVE,
        "Prepare follow-up drafts for saved prospects. Do not send.",
        "Draft follow-up emails for all stored prospects without sending.",
    ],
)
def test_existing_prospects_semantics(text):
    intent = interpret_instruction(text)
    assert intent.interpretation_ready
    assert set(intent.requested_outcomes) == {"read_crm", "prepare_outreach"}
    assert draft_uses_existing_prospects(intent)
    assert intent.blocks_send()
    assert build_action_input(action_name="record.search", intent=intent) == {
        "record_type": "contact",
        "query": "",
        "limit": 20,
        "active_prospects_only": True,
    }
    assert "gtm.email_send" in intent.effective_forbidden_actions()
    assert job_for_intent(BUSINESS_JOBS_BY_KEY["email.prepare_outreach"], intent).depends_on_jobs == (
        "crm.read_records",
    )
    assert (
        build_action_input(action_name="sales.draft_followup", intent=intent)["context"]["existing_prospect_followup"]
        is True
    )


@pytest.mark.parametrize(
    "text",
    [
        "Draft follow-up messages for existing prospects in Dallas without sending them.",
        "Draft follow-up messages for existing prospects and send them.",
        "Do not draft follow-up messages for existing prospects.",
    ],
)
def test_unsupported_scope_or_mutation_not_admitted(text):
    intent = interpret_instruction(text)
    assert not intent.interpretation_ready
    assert not draft_uses_existing_prospects(intent)


def _ctx():
    return ActionRuntimeContext(
        tenant_id=str(uuid.uuid4()),
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="worker",
        lease_id=str(uuid.uuid4()),
    )


def _rows():
    return [
        {
            "id": "a",
            "name": "Alice",
            "company": "Alpha",
            "source": "internal_crm",
            "lifecycle_stage": "engaging",
            "email": "a@alpha.example",
        },
        {"id": "b", "name": "Bob", "company": "Beta", "source": "internal_crm", "lifecycle_stage": "qualified"},
        {"id": "c", "name": "Chris", "company": "Gamma", "source": "internal_crm", "lifecycle_stage": "customer"},
        {"id": "d", "name": "Dana", "company": "Delta", "source": "internal_crm", "lifecycle_stage": "disqualified"},
    ]


def _provider(rows):
    provider = MagicMock()
    provider.search_records.side_effect = lambda **kw: [
        r for r in rows if r.get("lifecycle_stage") == kw["filters"]["lifecycle_stage"]
    ][: kw["limit"]]
    return provider


def test_active_prospect_scope_excludes_nonprospects():
    ctx = _ctx()
    inv = ToolInvocation(
        action="record.search", input={"record_type": "contact", "active_prospects_only": True, "limit": 20}
    )
    provider = _provider(_rows())
    with patch("backend.services.tools.sales_actions._provider", return_value=provider):
        out = record_search(inv, ctx).output
    assert out["complete_active_prospect_collection"]
    assert {r["id"] for r in out["crm_records"]} == {"a", "b"}
    assert all(r["existing_prospect_observed"] is True for r in out["crm_records"])
    assert not provider.write_record.called


@pytest.mark.parametrize("variant", ["empty", "over_limit", "duplicate", "bad_scope"])
def test_incomplete_or_wrong_read_rejected(variant):
    rows = _rows()
    limit = 20
    record_type = "contact"
    if variant == "empty":
        rows = [rows[-1]]
    if variant == "over_limit":
        limit = 1
    if variant == "duplicate":
        rows.append(rows[0])
    if variant == "bad_scope":
        record_type = "account"
    inv = ToolInvocation(
        action="record.search", input={"record_type": record_type, "active_prospects_only": True, "limit": limit}
    )
    with (
        patch("backend.services.tools.sales_actions._provider", return_value=_provider(rows)),
        pytest.raises(ValueError),
    ):
        record_search(inv, _ctx())


def _observed():
    return [{**r, "prospect_id": r["id"], "existing_prospect_observed": True} for r in _rows()[:2]]


def _draft_request(rows):
    return ToolInvocation(
        action="sales.draft_followup", input={"prospects": rows, "context": {"existing_prospect_followup": True}}
    )


def test_draft_rows_are_individually_bound_pending_without_fabricated_addresses():
    ctx = _ctx()
    ctx.session_factory = MagicMock()

    def fake_draft(*a, **kw):
        return {
            "artifact_id": "follow_up-" + kw["extra_context"]["prospect_id"],
            "draft": "Hi " + kw["recipient_name"] + ", looking at possible next steps.",
        }

    with patch("backend.services.draft_generation.generate_and_persist_draft", side_effect=fake_draft) as generator:
        out = sales_draft_followup(_draft_request(_observed()), ctx).output
    assert generator.call_count == 2
    rows = out["introduction_drafts"]
    assert {r["prospect_id"] for r in rows} == {"a", "b"}
    assert all(
        r["recipient"] is None and r["recipient_bound"] is False and r["history_verified"] is False for r in rows
    )
    assert all(r["review_status"] == "pending" for r in rows)


@pytest.mark.parametrize("variant", ["empty", "duplicate", "wrong_stage", "not_observed", "missing_durability"])
def test_invalid_bound_source_fails_before_any_draft(variant):
    rows = _observed()
    ctx = _ctx()
    ctx.session_factory = MagicMock()
    if variant == "empty":
        rows = []
    if variant == "duplicate":
        rows.append(rows[0])
    if variant == "wrong_stage":
        rows[1]["lifecycle_stage"] = "customer"
    if variant == "not_observed":
        rows[1]["existing_prospect_observed"] = False
    if variant == "missing_durability":
        ctx.session_factory = None
    with patch("backend.services.draft_generation.generate_and_persist_draft") as generator, pytest.raises(ValueError):
        sales_draft_followup(_draft_request(rows), ctx)
    assert generator.call_count == 0


def test_specialized_followup_template_never_calls_llm_or_claims_past_contact():
    ctx = _ctx()
    biz = SimpleNamespace(business_name=None, company=None, products_services=[], source="missing")
    with (
        patch("backend.services.draft_generation.resolve_business_context", return_value=biz),
        patch("backend.services.draft_generation.generate_text") as llm,
    ):
        out = generate_and_persist_draft(
            ctx,
            artifact_type="follow_up",
            topic="next steps",
            tone="professional",
            recipient_name="Alice",
            extra_context={"existing_prospect_followup": True, "prospect_id": "a", "record_source": "internal_crm"},
        )
    assert not llm.called
    assert out["draft"].startswith("Hi Alice,") and "possible next steps" in out["draft"]
    assert "our conversation" not in out["draft"]


def test_acceptance_requires_every_observed_prospect_draft():
    intent = interpret_instruction(OBJECTIVE)
    contract = build_mission_acceptance_contract(intent, score_threshold_10=7)
    records = _observed()
    drafts = [
        {
            "prospect_id": r["id"],
            "artifact_id": "draft-" + r["id"],
            "recipient": None,
            "recipient_bound": False,
            "recipient_name": r["name"],
            "review_status": "pending",
            "history_verified": False,
            "source": r["source"],
            "draft": "checking in",
        }
        for r in records
    ]
    tasks = [
        SimpleNamespace(
            status="completed",
            metadata_json={
                "tool_invocation": {"action": "record.search", "input": {"active_prospects_only": True, "limit": 20}},
                "handler_result": {
                    "output": {
                        "crm_records": records,
                        "complete_active_prospect_collection": True,
                        "selection_limit": 20,
                    }
                },
            },
        ),
        SimpleNamespace(
            status="completed",
            metadata_json={
                "tool_invocation": {
                    "action": "sales.draft_followup",
                    "input": {"context": {"existing_prospect_followup": True}},
                },
                "handler_result": {"output": {"introduction_drafts": drafts}},
            },
        ),
    ]
    assert evaluate_mission_acceptance(tasks=tasks, contract=contract)[0]
    bad = deepcopy(tasks)
    bad[1].metadata_json["handler_result"]["output"]["introduction_drafts"].pop()
    assert not evaluate_mission_acceptance(tasks=bad, contract=contract)[0]
    bad = deepcopy(tasks)
    bad[1].metadata_json["handler_result"]["output"]["introduction_drafts"][0]["recipient"] = "fabricated@address.com"
    assert not evaluate_mission_acceptance(tasks=bad, contract=contract)[0]
