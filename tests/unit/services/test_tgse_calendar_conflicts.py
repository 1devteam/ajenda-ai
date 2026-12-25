import json
import uuid
from copy import deepcopy
from datetime import datetime, timedelta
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
    report_uses_calendar_conflicts,
)
from backend.services.network_egress import NetworkEgressResponse
from backend.services.tools.action_registry import get_default_action_registry
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation
from backend.services.tools.standalone_actions import synthesize_calendar_conflict_observation

OBJECTIVE = "Review upcoming calendar events and identify scheduling conflicts."


@pytest.mark.parametrize(
    "text",
    [
        OBJECTIVE,
        "Inspect upcoming calendar events and detect overlapping events.",
        "Check my upcoming calendar and find double bookings.",
        "Review upcoming calendar events and report scheduling conflicts.",
    ],
)
def test_calendar_conflict_meaning(text):
    intent = interpret_instruction(text)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"read_calendar", "synthesize_research_report"}
    assert report_uses_calendar_conflicts(intent)
    read = build_action_input(action_name="google_calendar.events_read", intent=intent)
    assert read["require_complete"] and read["calendar_id"] == "primary"
    assert datetime.fromisoformat(read["end"]) - datetime.fromisoformat(read["start"]) == timedelta(days=7)
    assert (
        build_action_input(action_name="research.synthesize_report", intent=intent)["source_kind"]
        == "calendar_conflicts"
    )
    assert job_for_intent(BUSINESS_JOBS_BY_KEY["research.synthesize_report"], intent).depends_on_jobs == (
        "ops.calendar_briefing",
    )


def test_no_invented_read_or_mutation():
    assert not report_uses_calendar_conflicts(interpret_instruction("Identify scheduling conflicts."))
    intent = interpret_instruction("Review upcoming calendar events.")
    assert intent.requested_outcomes == ["read_calendar"]
    assert "require_complete" not in build_action_input(action_name="google_calendar.events_read", intent=intent)
    assert not interpret_instruction(
        "Review upcoming calendar events and cancel conflicting meetings."
    ).interpretation_ready


@pytest.mark.parametrize(
    "text",
    [
        "Review calendar and identify scheduling conflicts.",
        "Review calendar next week and identify scheduling conflicts.",
        "Read my calendar between 2026-12-25 and 2026-12-27 and identify scheduling conflicts.",
    ],
)
def test_unknown_window_refuses_inference(text):
    intent = interpret_instruction(text)
    assert not intent.interpretation_ready or report_uses_calendar_conflicts(intent)
    if report_uses_calendar_conflicts(intent):
        with pytest.raises(ValueError):
            build_action_input(action_name="google_calendar.events_read", intent=intent)


def test_named_day():
    intent = interpret_instruction("Read my calendar on 2026-12-30 and identify scheduling conflicts.")
    payload = build_action_input(action_name="google_calendar.events_read", intent=intent)
    assert (payload["start"], payload["end"]) == ("2026-12-30T00:00:00Z", "2026-12-31T00:00:00Z")


def _event(eid, start, end, **extra):
    return {"id": eid, "start": {"dateTime": start}, "end": {"dateTime": end}, **extra}


def _obs():
    return {
        "calendar_id": "primary",
        "start": "2026-03-07T00:00:00Z",
        "end": "2026-03-11T00:00:00Z",
        "limit": 50,
        "time_zone": "America/Chicago",
        "real": True,
        "complete": True,
        "source": "google_calendar_api",
        "events": [
            _event("a", "2026-03-07T10:00:00-06:00", "2026-03-07T11:00:00-06:00"),
            _event("b", "2026-03-07T16:30:00Z", "2026-03-07T17:30:00Z"),
            _event("c", "2026-03-07T17:30:00Z", "2026-03-07T18:00:00Z"),
            {"id": "d", "start": {"date": "2026-03-08"}, "end": {"date": "2026-03-09"}},
            _event("e", "2026-03-09T04:00:00Z", "2026-03-09T06:00:00Z", status="tentative"),
            _event("f", "2026-03-07T16:15:00Z", "2026-03-07T17:00:00Z", transparency="transparent"),
            {"id": "g", "status": "cancelled"},
            _event(
                "h",
                "2026-03-07T16:15:00Z",
                "2026-03-07T17:00:00Z",
                attendees=[{"self": True, "responseStatus": "declined"}],
            ),
        ],
    }


def test_half_open_offsets_dst_and_exclusions():
    report = synthesize_calendar_conflict_observation(_obs(), OBJECTIVE)
    assert report["conflict_count"] == 2
    first, second = report["conflicts"]
    assert first["event_ids"] == ["a", "b"] and first["overlap_seconds"] == 1800
    assert first["overlap_start"] == "2026-03-07T16:30:00Z"
    assert second["event_ids"] == ["d", "e"] and second["overlap_seconds"] == 3600
    assert second["overlap_end"] == "2026-03-09T05:00:00Z"  # spring-forward all-day exclusive end
    assert second["status"] == "potential_conflict"
    assert [v["reason"] for v in report["excluded_events"]] == ["transparent", "cancelled", "declined"]


def test_clipped_window_and_empty():
    obs = _obs()
    obs["events"] = [
        _event("a", "2026-03-06T23:15:00Z", "2026-03-07T01:00:00Z"),
        _event("b", "2026-03-06T23:30:00Z", "2026-03-07T00:30:00Z"),
    ]
    report = synthesize_calendar_conflict_observation(obs, OBJECTIVE)
    assert report["conflicts"][0]["overlap_seconds"] == 1800
    assert report["conflicts"][0]["overlap_start"] == obs["start"]
    obs["events"] = []
    assert synthesize_calendar_conflict_observation(obs, OBJECTIVE)["conflict_count"] == 0


@pytest.mark.parametrize(
    "change",
    [
        {"real": False},
        {"complete": False},
        {"limit": 1},
        {"time_zone": "Unknown/Zone"},
        {"events": [_event("a", "2026-03-07T10:00:00", "2026-03-07T11:00:00")]},
        {"events": [_event("a", "2026-03-06T10:00:00Z", "2026-03-06T11:00:00Z")]},
        {"events": [_event("a", "2026-03-07T11:00:00Z", "2026-03-07T10:00:00Z")]},
        {"events": [{"id": "bad", "start": {"date": "2026-03-07"}, "end": {"dateTime": "2026-03-07T11:00:00Z"}}]},
    ],
)
def test_invalid_observation_rejected(change):
    with pytest.raises(ValueError):
        synthesize_calendar_conflict_observation({**_obs(), **change}, OBJECTIVE)


def test_duplicate_events_fail():
    obs = _obs()
    obs["events"].append(obs["events"][0])
    with pytest.raises(ValueError):
        synthesize_calendar_conflict_observation(obs, OBJECTIVE)


def test_acceptance_requires_exact_calendar_proof():
    observation = _obs()
    contract = build_mission_acceptance_contract(interpret_instruction(OBJECTIVE), score_threshold_10=7)
    inp = {k: observation[k] for k in ("calendar_id", "start", "end", "limit")}
    inp["require_complete"] = True
    report = synthesize_calendar_conflict_observation(observation, OBJECTIVE)
    tasks = [
        SimpleNamespace(
            status="completed",
            metadata_json={
                "tool_invocation": {"action": "google_calendar.events_read", "input": inp},
                "handler_result": {"output": {"calendar_events": observation}},
            },
        ),
        SimpleNamespace(
            status="completed",
            metadata_json={
                "tool_invocation": {
                    "action": "research.synthesize_report",
                    "input": {"source_kind": "calendar_conflicts", "objective": OBJECTIVE},
                },
                "handler_result": {"output": {"research_report": report}},
            },
        ),
    ]
    assert evaluate_mission_acceptance(tasks=tasks, contract=contract)[0]
    changed = deepcopy(tasks)
    changed[1].metadata_json["handler_result"]["output"]["research_report"]["conflicts"] = []
    assert not evaluate_mission_acceptance(tasks=changed, contract=contract)[0]
    changed = deepcopy(tasks)
    changed[0].metadata_json["tool_invocation"]["input"]["start"] = "2026-03-06T00:00:00Z"
    assert not evaluate_mission_acceptance(tasks=changed, contract=contract)[0]
    assert not evaluate_mission_acceptance(tasks=tasks[1:], contract=contract)[0]


@pytest.mark.parametrize("variant", ["good", "page", "truncated", "bad_shape", "invalid_zone", "missing_credentials"])
def test_complete_provider_collection(variant):
    ctx = ActionRuntimeContext(
        tenant_id=str(uuid.uuid4()),
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="worker",
        lease_id=str(uuid.uuid4()),
    )
    if variant != "missing_credentials":
        ctx.runtime_credentials = {
            "google_calendar.events_read": {
                "secret_value": "fixture",
                "trusted_destination_hosts": ["www.googleapis.com"],
            }
        }
    obs = _obs()
    data = {"items": obs["events"], "timeZone": obs["time_zone"]}
    if variant == "page":
        data["nextPageToken"] = "more"
    if variant == "bad_shape":
        data["items"].append("not an event")
    if variant == "invalid_zone":
        data["timeZone"] = "Nowhere/Invalid"
    authority = MagicMock()
    authority.request.return_value = (None, NetworkEgressResponse(200, {}, json.dumps(data), variant == "truncated"))
    handler = get_default_action_registry().get("google_calendar.events_read").handler
    invocation = ToolInvocation(
        action="google_calendar.events_read",
        input={**{k: obs[k] for k in ("calendar_id", "start", "end", "limit")}, "require_complete": True},
    )
    with patch(
        "backend.services.tools.google_calendar_actions.get_default_network_egress_authority", return_value=authority
    ):
        if variant == "good":
            out = handler(invocation, ctx).output
            assert out["calendar_events"] == obs
            assert authority.request.call_args.kwargs["method"] == "GET"
        else:
            with pytest.raises(ValueError):
                handler(invocation, ctx)


def test_intake_accepts_affirmative_upcoming_calendar_source_only():
    from backend.services.mission_intake_quality import MissionIntakeQualityDeniedError, validate_mission_intake_prompt

    criterion = [
        {"description": "Every overlap is listed with source evidence IDs", "evidence": ["research_report artifact"]}
    ]
    validate_mission_intake_prompt(objective=OBJECTIVE, success_criteria=criterion)
    with pytest.raises(MissionIntakeQualityDeniedError):
        validate_mission_intake_prompt(
            objective="Improve the upcoming calendar concept somehow.", success_criteria=criterion
        )
