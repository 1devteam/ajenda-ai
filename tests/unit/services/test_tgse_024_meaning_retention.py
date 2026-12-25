"""Regression coverage for source, result and restriction retention."""

import pytest

from backend.services.mission_composition.acceptance_contract import build_mission_acceptance_contract
from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.lexical import send_exclusion_observations
from backend.services.mission_composition.job_catalog import report_uses_joint_commitments, report_uses_mail_requests
from backend.services.mission_intake_quality import _has_scope_signal


@pytest.mark.parametrize("verb", ["give me", "provide", "produce"])
def test_report_directive_retains_result(verb):
    intent = interpret_instruction(
        f"Find 3 software development companies in Austin and {verb} a verified report with their websites and services."
    )
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"research_prospects", "synthesize_research_report"}


@pytest.mark.parametrize(
    "instruction",
    [
        "Read my unread emails and list outstanding requests without sending messages.",
        "Summarize outstanding requests from unread emails, and do not reply.",
    ],
)
def test_mail_result_with_exclusion(instruction):
    intent = interpret_instruction(instruction)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"read_email", "synthesize_research_report"}
    assert report_uses_mail_requests(intent)
    assert intent.send_policy.mode == "forbid"
    assert intent.send_policy.source == "explicit"
    assert build_action_input(action_name="gtm.email_check", intent=intent)["include_body"] is True


def test_no_outreach_is_an_explicit_restriction_not_a_draft():
    intent = interpret_instruction(
        "Find three plumbing companies in Austin and save the verified companies to the CRM. No outreach."
    )
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"research_prospects", "update_crm"}
    assert intent.send_policy.mode == "forbid"
    assert intent.send_policy.source == "explicit"


@pytest.mark.parametrize(
    "text",
    [
        "No outreach?",
        "No messages were found.",
        'Translate "no outreach".',
        "If the client asks, no outreach.",
        "Find no messages from yesterday.",
    ],
)
def test_nominal_exclusions_do_not_capture_assertions_or_questions(text):
    assert not send_exclusion_observations(text)


def test_joint_use_both_preserves_source_and_result():
    text = "Use both email and calendar events to identify unresolved commitments; do not send messages."
    intent = interpret_instruction(text)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert set(intent.requested_outcomes) == {"read_email", "read_calendar", "synthesize_research_report"}
    assert report_uses_joint_commitments(intent)
    assert intent.send_policy.mode == "forbid"
    assert build_mission_acceptance_contract(intent, score_threshold_10=7)["joint_commitment_summary_required"]
    assert _has_scope_signal(text)
    assert not report_uses_joint_commitments(interpret_instruction("Use both email and calendar events."))


@pytest.mark.parametrize(
    "instruction",
    [
        "Please locate 2 HVAC companies in Dallas. No prospect qualification and no messages.",
        "Find three plumbing companies in Austin without qualifying prospects or sending messages.",
    ],
)
def test_coordinated_exclusions_survive_as_typed_policy(instruction):
    intent = interpret_instruction(instruction)
    assert intent.interpretation_ready, intent.interpretation_readiness_reasons
    assert intent.requested_outcomes == ["research_prospects"]
    assert {"sales.qualify", "sales.score_lead", "gtm.email_send"} <= set(intent.forbidden_actions)
    assert intent.send_policy.mode == "forbid"
    assert intent.send_policy.source == "explicit"
    assert "Do not qualify prospects" in intent.constraints


def test_partial_qualifying_exclusion_is_not_global_withdrawal():
    from backend.services.mission_composition.interpretation.lexical import qualification_prohibition_observations

    positive, unresolved = qualification_prohibition_observations(
        "Find three companies without qualifying prospects who lack websites."
    )
    assert not positive
    assert unresolved
    assert not qualification_prohibition_observations("No prospect qualification was performed.")[0]
