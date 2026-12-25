import base64
import json
import uuid
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.services.mission_acceptance import evaluate_mission_acceptance
from backend.services.mission_composition.acceptance_contract import build_mission_acceptance_contract
from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.job_catalog import (
    BUSINESS_JOBS_BY_KEY,
    job_for_intent,
    report_uses_mail_requests,
)
from backend.services.network_egress import NetworkEgressResponse
from backend.services.tools.action_registry import get_default_action_registry
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation
from backend.services.tools.standalone_actions import synthesize_mail_request_observation


@pytest.mark.parametrize(
    "instruction",
    [
        "Review unread emails and summarize outstanding requests.",
        "Inspect unread messages and identify pending requests.",
        "Read my unread emails and list open action items.",
    ],
)
def test_mail_summary_meaning(instruction):
    intent = interpret_instruction(instruction)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"read_email", "synthesize_research_report"}
    assert report_uses_mail_requests(intent)
    assert build_action_input(action_name="gtm.email_check", intent=intent)["include_body"] is True
    assert build_action_input(action_name="gtm.email_check", intent=intent)["query"] == "in:inbox is:unread"
    assert build_action_input(action_name="research.synthesize_report", intent=intent)["source_kind"] == "mail_requests"
    report_job = job_for_intent(BUSINESS_JOBS_BY_KEY["research.synthesize_report"], intent)
    assert report_job.depends_on_jobs == ("email.read_messages",)
    assert report_job.required_inputs == ("email_messages",)


def test_summary_without_mail_read_not_recognized():
    assert not report_uses_mail_requests(interpret_instruction("Summarize outstanding requests."))


def test_read_only_does_not_force_body():
    intent = interpret_instruction("Review unread emails.")
    assert intent.requested_outcomes == ["read_email"]
    assert "include_body" not in build_action_input(action_name="gtm.email_check", intent=intent)


def _obs():
    return {
        "query": "in:inbox is:unread",
        "limit": 10,
        "source": "gmail",
        "real": True,
        "complete": True,
        "content_mode": "plain_text",
        "messages": [
            {
                "id": "a",
                "thread_id": "t",
                "from": "ops@example.com",
                "subject": "Parts",
                "source": "gmail",
                "body": "Could you confirm the parts order?\n> Please send an old invoice.\nOn Monday, Sam wrote:\nPlease call me.",
            },
            {
                "id": "b",
                "thread_id": "u",
                "from": "ops@example.com",
                "subject": "Closed",
                "source": "gmail",
                "body": "The issue is resolved. Thank you.",
            },
        ],
    }


def test_request_report_and_valid_empty():
    report = synthesize_mail_request_observation(_obs(), "review")
    assert report["reviewed_message_ids"] == ["a", "b"]
    assert report["request_count"] == 1
    assert report["outstanding_requests"][0]["request"] == "Could you confirm the parts order?"
    assert report["outstanding_requests"][0]["resolution_status"] == "not_verified"
    empty = _obs()
    empty["messages"] = []
    assert synthesize_mail_request_observation(empty, "review")["reviewed_count"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"real": False},
        {"complete": False},
        {"content_mode": "list_metadata"},
        {"limit": 1},
        {"messages": [{}]},
    ],
)
def test_incomplete_mail_report_rejected(change):
    with pytest.raises(ValueError):
        synthesize_mail_request_observation({**_obs(), **change}, "review")


def test_duplicate_message_rejected():
    d = _obs()
    d["messages"].append(d["messages"][0])
    with pytest.raises(ValueError):
        synthesize_mail_request_observation(d, "review")


def test_acceptance_checks_source_and_exact_report():
    objective = "Review unread emails and summarize outstanding requests."
    contract = build_mission_acceptance_contract(interpret_instruction(objective), score_threshold_10=7)
    observation = _obs()
    report = synthesize_mail_request_observation(observation, objective)
    tasks = [
        SimpleNamespace(
            status="completed",
            metadata_json={
                "tool_invocation": {
                    "action": "gtm.email_check",
                    "input": {"include_body": True, "query": observation["query"], "limit": 10},
                },
                "handler_result": {"output": {"email_messages": observation}},
            },
        ),
        SimpleNamespace(
            status="completed",
            metadata_json={
                "tool_invocation": {
                    "action": "research.synthesize_report",
                    "input": {"source_kind": "mail_requests", "objective": objective},
                },
                "handler_result": {"output": {"research_report": report}},
            },
        ),
    ]
    assert evaluate_mission_acceptance(tasks=tasks, contract=contract)[0]
    bad = deepcopy(tasks)
    bad[1].metadata_json["handler_result"]["output"]["research_report"]["outstanding_requests"] = []
    assert not evaluate_mission_acceptance(tasks=bad, contract=contract)[0]
    assert not evaluate_mission_acceptance(tasks=tasks[1:], contract=contract)[0]


@pytest.mark.parametrize(
    "variant", ["good", "next_page", "duplicate", "wrong_id", "outside_scope", "missing_body", "truncated"]
)
def test_mail_detail_reads_fail_closed(variant):
    context = ActionRuntimeContext(
        tenant_id=str(uuid.uuid4()),
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="worker",
        lease_id=str(uuid.uuid4()),
    )
    context.runtime_credentials = {
        "gtm.email_check": {"secret_value": "fixture", "trusted_destination_hosts": ["gmail.googleapis.com"]}
    }
    listing = {"messages": [{"id": "a", "threadId": "t"}]}
    if variant == "next_page":
        listing["nextPageToken"] = "more"
    if variant == "duplicate":
        listing["messages"] *= 2
    detail = {
        "id": "a",
        "threadId": "t",
        "labelIds": ["UNREAD", "INBOX"],
        "payload": {
            "mimeType": "text/plain",
            "headers": [{"name": "From", "value": "ops@example.com"}],
            "body": {"data": base64.urlsafe_b64encode(b"Please confirm the order.").decode()},
        },
    }
    if variant == "wrong_id":
        detail["id"] = "b"
    if variant == "outside_scope":
        detail["labelIds"] = ["INBOX"]
    if variant == "missing_body":
        detail["payload"]["body"] = {}
    authority = MagicMock()
    authority.request.side_effect = lambda **kwargs: (
        None,
        NetworkEgressResponse(
            200, {}, json.dumps(detail if "/messages/" in kwargs["url"] else listing), variant == "truncated"
        ),
    )
    handler = get_default_action_registry().get("gtm.email_check").handler
    invocation = ToolInvocation(
        action="gtm.email_check", input={"query": "in:inbox is:unread", "limit": 10, "include_body": True}
    )
    with patch("backend.services.tools.gtm_actions.get_default_network_egress_authority", return_value=authority):
        if variant == "good":
            result = handler(invocation, context)
            assert result.output["email_messages"]["messages"][0]["body"] == "Please confirm the order."
            assert authority.request.call_count == 2
            assert all(call.kwargs["method"] == "GET" for call in authority.request.call_args_list)
        else:
            with pytest.raises(ValueError):
                handler(invocation, context)
