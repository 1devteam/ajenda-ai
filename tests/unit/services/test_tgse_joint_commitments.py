from copy import deepcopy
from types import SimpleNamespace

import pytest

from backend.services.mission_acceptance import evaluate_mission_acceptance
from backend.services.mission_composition.acceptance_contract import build_mission_acceptance_contract
from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.job_catalog import (
    BUSINESS_JOBS_BY_KEY,
    job_for_intent,
    report_uses_joint_commitments,
)
from backend.services.tools.standalone_actions import synthesize_joint_commitment_observation

OBJECTIVE = "Review emails and calendar events together to identify unresolved commitments."


@pytest.mark.parametrize(
    "text",
    [
        OBJECTIVE,
        "Inspect calendar events and emails together to list pending commitments.",
        "Review unread emails and upcoming calendar events together and summarize outstanding commitments.",
    ],
)
def test_joint_source_meaning(text):
    intent = interpret_instruction(text)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert report_uses_joint_commitments(intent)
    assert set(intent.requested_outcomes) == {"read_email", "read_calendar", "synthesize_research_report"}
    assert build_action_input(action_name="gtm.email_check", intent=intent)["include_body"] is True
    assert build_action_input(action_name="google_calendar.events_read", intent=intent)["require_complete"] is True
    assert (
        build_action_input(action_name="research.synthesize_report", intent=intent)["source_kind"]
        == "joint_commitments"
    )
    j = job_for_intent(BUSINESS_JOBS_BY_KEY["research.synthesize_report"], intent)
    assert set(j.depends_on_jobs) == {"email.read_messages", "ops.calendar_briefing"}
    assert set(j.required_inputs) == {"email_messages", "calendar_events"}


@pytest.mark.parametrize(
    "text",
    [
        "Identify unresolved commitments.",
        "Review emails to identify unresolved commitments.",
        "Review calendar events to identify unresolved commitments.",
        "Do not review emails and calendar events together to identify unresolved commitments.",
    ],
)
def test_no_unbound_joint_outcome(text):
    assert not report_uses_joint_commitments(interpret_instruction(text))


def _mail():
    return {
        "source": "gmail",
        "real": True,
        "complete": True,
        "query": "in:inbox",
        "limit": 50,
        "content_mode": "plain_text",
        "messages": [
            {
                "id": "m1",
                "thread_id": "t1",
                "from": "Sender <sender@example.com>",
                "subject": "Re: Project review",
                "source": "gmail",
                "body": "This request is still pending. Could you confirm the project date?\n> Please call me.",
            },
            {
                "id": "m2",
                "thread_id": "t2",
                "from": "supplier@example.com",
                "subject": "Quote",
                "source": "gmail",
                "body": "I will provide the quote on Friday.",
            },
            {
                "id": "m3",
                "thread_id": "t3",
                "from": "done@example.com",
                "subject": "Closed",
                "source": "gmail",
                "body": "This request has been resolved.",
            },
        ],
    }


def _calendar():
    def event(eid, title, email, **extra):
        return {
            "id": eid,
            "summary": title,
            "start": {"dateTime": "2027-01-02T10:00:00Z"},
            "end": {"dateTime": "2027-01-02T11:00:00Z"},
            "attendees": [{"email": email}],
            **extra,
        }

    return {
        "source": "google_calendar_api",
        "real": True,
        "complete": True,
        "calendar_id": "primary",
        "start": "2027-01-01T00:00:00Z",
        "end": "2027-01-08T00:00:00Z",
        "limit": 50,
        "time_zone": "UTC",
        "events": [
            event("c1", "Project review", "sender@example.com"),
            event("c2", "Project review", "wrong@example.com"),
            event("c3", "Different subject", "supplier@example.com"),
            event("c4", "Quote", "supplier@example.com", transparency="transparent"),
            {"id": "c5", "status": "cancelled"},
        ],
    }


def test_cross_source_join_requires_both_subject_and_participant():
    report = synthesize_joint_commitment_observation(_mail(), _calendar(), OBJECTIVE)
    assert report["reviewed_message_ids"] == ["m1", "m2", "m3"]
    assert report["reviewed_event_ids"] == ["c1", "c2", "c3", "c4", "c5"]
    assert (
        report["candidate_count"] == 2 and report["paired_candidate_count"] == 1 and report["reported_open_count"] == 1
    )
    a, b = report["commitment_candidates"]
    assert a["message_id"] == "m1" and a["resolution_status"] == "reported_open"
    assert a["resolution_evidence"]["text"] == "This request is still pending."
    assert [x["event_id"] for x in a["calendar_evidence"]] == ["c1"]
    assert b["kind"] == "explicit_sender_commitment" and b["calendar_evidence"] == []
    assert b["resolution_status"] == "not_verified"
    assert a["resolution_verification"] == b["resolution_verification"] == "not_verified"
    assert [x["event_id"] for x in report["calendar_only_commitments"]] == ["c2", "c3"]


def test_conflicting_open_closed_claim_remains_unknown():
    mail = _mail()
    mail["messages"][0]["body"] += "\nThis request has been resolved."
    r = synthesize_joint_commitment_observation(mail, _calendar(), OBJECTIVE)
    assert r["commitment_candidates"][0]["resolution_status"] == "not_verified"


def test_multiple_commitments_status_not_attributed_to_wrong_obligation():
    mail = _mail()
    mail["messages"][0]["body"] += "\nPlease send the revised date."
    r = synthesize_joint_commitment_observation(mail, _calendar(), OBJECTIVE)
    assert r["reported_open_count"] == 0


def test_duplicate_related_events_mark_ambiguous_and_no_fulfillment_claim():
    cal = _calendar()
    row = deepcopy(cal["events"][0])
    row["id"] = "c6"
    cal["events"].append(row)
    r = synthesize_joint_commitment_observation(_mail(), cal, OBJECTIVE)["commitment_candidates"][0]
    assert r["relation_status"] == "multiple_related_event_candidates"
    assert r["resolution_verification"] == "not_verified"


@pytest.mark.parametrize(
    "bad",
    ["mail_missing", "calendar_missing", "mail_partial", "calendar_partial", "duplicate_mail", "duplicate_calendar"],
)
def test_joint_requires_valid_both_sources(bad):
    mail = _mail()
    cal = _calendar()
    if bad == "mail_missing":
        mail = None
    elif bad == "calendar_missing":
        cal = None
    elif bad == "mail_partial":
        mail["complete"] = False
    elif bad == "calendar_partial":
        cal["complete"] = False
    elif bad == "duplicate_mail":
        mail["messages"].append(mail["messages"][0])
    elif bad == "duplicate_calendar":
        cal["events"].append(cal["events"][0])
    with pytest.raises(ValueError):
        synthesize_joint_commitment_observation(mail, cal, OBJECTIVE)


def test_joint_acceptance_aligns_both_completed_source_reads():
    mail, cal = _mail(), _calendar()
    report = synthesize_joint_commitment_observation(mail, cal, OBJECTIVE)
    c = build_mission_acceptance_contract(interpret_instruction(OBJECTIVE), score_threshold_10=7)
    tasks = [
        SimpleNamespace(
            status="completed",
            metadata_json={
                "tool_invocation": {
                    "action": "gtm.email_check",
                    "input": {"include_body": True, "query": mail["query"], "limit": mail["limit"]},
                },
                "handler_result": {"output": {"email_messages": mail}},
            },
        ),
        SimpleNamespace(
            status="completed",
            metadata_json={
                "tool_invocation": {
                    "action": "google_calendar.events_read",
                    "input": {
                        "require_complete": True,
                        **{k: cal[k] for k in ("calendar_id", "start", "end", "limit")},
                    },
                },
                "handler_result": {"output": {"calendar_events": cal}},
            },
        ),
        SimpleNamespace(
            status="completed",
            metadata_json={
                "tool_invocation": {
                    "action": "research.synthesize_report",
                    "input": {"source_kind": "joint_commitments", "objective": OBJECTIVE},
                },
                "handler_result": {"output": {"research_report": report}},
            },
        ),
    ]
    assert evaluate_mission_acceptance(tasks=tasks, contract=c)[0]
    assert not evaluate_mission_acceptance(tasks=tasks[1:], contract=c)[0]
    assert not evaluate_mission_acceptance(tasks=[tasks[0], tasks[2]], contract=c)[0]
    forgery = deepcopy(tasks)
    forgery[2].metadata_json["handler_result"]["output"]["research_report"]["paired_candidate_count"] = 2
    assert not evaluate_mission_acceptance(tasks=forgery, contract=c)[0]
    forgery = deepcopy(tasks)
    forgery[1].metadata_json["tool_invocation"]["input"]["start"] = "2026-12-01T00:00:00Z"
    assert not evaluate_mission_acceptance(tasks=forgery, contract=c)[0]
