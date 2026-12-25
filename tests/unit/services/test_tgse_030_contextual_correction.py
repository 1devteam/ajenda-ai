"""Contextual spelling: existing source and grammar, not mission-specific replacements."""

import pytest

from backend.services.mission_composition.contracts import MissionIntent
from backend.services.mission_composition.interpretation.entrypoint import (
    interpret_instruction_with_profile,
    reciprocal_material,
)
from backend.services.mission_composition.interpretation.normalize import (
    normalize_instruction_text,
    verified_normalization,
)
from backend.services.mission_composition.service import MissionCompositionService


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("Find four electrcial companies in Denver.", "Find four electrical companies in Denver."),
        (
            "List all HubSpot companis and identify missing webstes.",
            "List all HubSpot companies and identify missing websites.",
        ),
        ("Review unread emals and summrize pending requests.", "Review unread emails and summarize pending requests."),
        (
            "Find two HVAC companies in Phoenix; never qualifiy prospects.",
            "Find two HVAC companies in Phoenix; never qualify prospects.",
        ),
        (
            "Find six roofng companies in Boston and report only verifed matches.",
            "Find six roofing companies in Boston and report only verified matches.",
        ),
        (
            "Review upcoming calendr events and identify schedulng conflicts.",
            "Review upcoming calendar events and identify scheduling conflicts.",
        ),
        (
            "Draft follow-up mesages for saved prospe cts without sending them.",
            "Draft follow-up messages for saved prospects without sending them.",
        ),
    ],
)
def test_unseen_contextual_instances(raw: str, clean: str) -> None:
    result = normalize_instruction_text(raw)
    assert result.original == raw
    assert result.normalized == clean
    assert all(c.source.startswith("contextual.") for c in result.spelling_corrections)
    assert normalize_instruction_text(raw, spelling_enabled=False).normalized == raw
    assert verified_normalization(raw, clean, contextual_correction=False) is None
    intent, _, _ = interpret_instruction_with_profile(raw, profile=None)
    reference, _, _ = interpret_instruction_with_profile(clean, profile=None)
    assert reciprocal_material(intent) == reciprocal_material(reference)
    assert MissionIntent.model_validate(intent.model_dump(mode="json")) == intent


@pytest.mark.parametrize(
    "raw",
    [
        "Find three HVAC companies in Dallsa.",
        "Review one existing CRM record.",
        "Review unread email.",
        "Draft follow-up message for existing prospects.",
        "Do not qualify one prospect.",
        "Find two HVAC companies in Austin and calender events.",
        "Review Roofng LLC from CRM.",
        'Read "unread emials".',
        "Send or save the drfat for the existing contact.",
        "Svae verified results to CRM.",
        "List all HubSpot companies whose name is Roofng.",
        "Review upcoming CALENDR events.",
        "Find three HVAC companies in Dallas. Do not qaulify prospects if approved.",
        "Do not qaulify prospects or send to selected clients.",
        "Find three HVAC companies in Dallas. Do nto send messages.",
        "Find three HVAC companies in Dallas. Do not quxlify prospects.",
    ],
)
def test_unresolved_or_literal_not_rewritten(raw: str) -> None:
    assert normalize_instruction_text(raw).normalized == raw


def test_complete_coordinated_prohibition_is_reconciled() -> None:
    raw = "Find two HVAC companies in Denver. Do not qaulify prospects or send messges."
    record = MissionCompositionService(db=None).compose(tenant_id="tgse-context", instruction=raw)
    assert record.ready_to_start
    assert {"sales.qualify", "sales.score_lead", "gtm.email_send"} <= set(record.intent.forbidden_actions)
    assert not {"sales.qualify", "sales.score_lead", "gtm.email_send"} & set(record.allowed_actions)
