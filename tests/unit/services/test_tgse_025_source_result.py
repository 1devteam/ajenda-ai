"""The same explicit source, operation and result survive either clause order."""

from datetime import datetime, timedelta

import pytest

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.lexical import (
    calendar_rolling_days,
    crm_collection_observation,
    joint_commitment_requested,
)
from backend.services.mission_composition.job_catalog import (
    report_uses_calendar_conflicts,
    report_uses_joint_commitments,
)


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("Identify missing information for one existing CRM company.", 1),
        ("Find missing information among three existing CRM companies. Do not modify the records.", 3),
        ("Report missing website and phone for two existing HubSpot companies.", 2),
    ],
)
def test_result_first_crm_collection(text, count):
    intent = interpret_instruction(text)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert intent.requested_outcomes == ["read_crm"]
    assert intent.requested_quantity == count
    target = intent.target_entities[0]
    assert target.attributes["connector"] == "hubspot"
    assert target.attributes["requested_quantity"] == count
    assert target.attributes["missing_attribute_fields"]
    if "Do not modify" in text:
        assert intent.write_policy.mode == "forbid"
        assert {"gtm.crm_upsert", "record.write"} <= set(intent.forbidden_actions)


@pytest.mark.parametrize(
    "text",
    [
        "Identify missing information for one new CRM company.",
        "Identify missing information for two existing CRM company.",
        "Identify missing information for one existing CRM company in Dallas.",
        "Identify missing information for one existing CRM company and find companies in Austin.",
        'Translate "Identify missing information for one existing CRM company".',
        "Identify missing information for one existing CRM company?",
        "If approved, identify missing information for one existing CRM company.",
    ],
)
def test_no_broadened_collection(text):
    assert not crm_collection_observation(text)


@pytest.mark.parametrize(
    "text",
    [
        "Look at upcoming calendar events and identify scheduling conflicts.",
        "Identify scheduling conflicts in my upcoming calendar events without changing the calendar.",
        "Review calendar events over the next 7 days and identify overlapping appointments.",
    ],
)
def test_calendar_source_result(text):
    intent = interpret_instruction(text)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"read_calendar", "synthesize_research_report"}
    assert report_uses_calendar_conflicts(intent)
    payload = build_action_input(action_name="google_calendar.events_read", intent=intent)
    assert payload["require_complete"] is True
    assert datetime.fromisoformat(payload["end"]) - datetime.fromisoformat(payload["start"]) == timedelta(days=7)
    if "without changing" in text:
        assert "calendar.create_event" in intent.forbidden_actions
        assert "Do not change the calendar" in intent.constraints


@pytest.mark.parametrize("days", [1, 3, 14, 30])
def test_bounded_explicit_rolling_calendar_window(days):
    intent = interpret_instruction(
        f"Review calendar events over the next {days} days and identify overlapping appointments."
    )
    payload = build_action_input(action_name="google_calendar.events_read", intent=intent)
    assert datetime.fromisoformat(payload["end"]) - datetime.fromisoformat(payload["start"]) == timedelta(days=days)


@pytest.mark.parametrize(
    "text",
    [
        "Review calendar events over the next 31 days and identify overlapping appointments.",
        "Review calendar events next week and identify overlapping appointments.",
        "Review calendar events over the next 7 days after approval and identify overlapping appointments.",
        "Do not review calendar events over the next 7 days.",
        'Translate "Review calendar events over the next 7 days".',
    ],
)
def test_rolling_scope_not_inferred(text):
    assert calendar_rolling_days(text) is None


def test_result_first_joint_source():
    text = "Find unresolved commitments by reviewing emails together with upcoming calendar events."
    intent = interpret_instruction(text)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"read_email", "read_calendar", "synthesize_research_report"}
    assert report_uses_joint_commitments(intent)
    assert not joint_commitment_requested("Find unresolved commitments by reviewing emails.")
    assert not joint_commitment_requested(
        "Do not find unresolved commitments by reviewing emails together with upcoming calendar events."
    )


@pytest.mark.parametrize(
    "text",
    [
        "Identify missing information for one existing CRM company and find companies in Austin.",
        "Do not modify the records? Find missing information among three existing CRM companies.",
    ],
)
def test_partial_local_collection_cannot_authorize_incomplete_aggregate(text):
    intent = interpret_instruction(text)
    assert not intent.interpretation_ready
    assert intent.unmatched_material_clauses
