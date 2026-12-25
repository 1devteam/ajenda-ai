"""Fragment roles are bound once, before versioned interpretation."""

import pytest

from backend.services.mission_composition.interpretation.lexical import bind_fragment_relations
from backend.services.mission_composition.interpretation.normalize import (
    normalize_instruction_text,
    verified_normalization,
)
from tests.unit.services.test_tgse_031_recursive_learning import lessons
from tests.unit.services.test_tgse_collective_relationships import _compose, _profile, _project


@pytest.mark.parametrize(
    "raw,expected",
    [
        (
            "Denver plumbing companies. Four. Find them; report verified matches with websites only.",
            "Find four plumbing companies in Denver and report only verified matches with websites.",
        ),
        (
            "Phoenix: 7 roofing companies. Find them. Verified report: websites and services.",
            "Find 7 roofing companies in Phoenix and produce a verified report containing websites and services.",
        ),
        (
            "Electrical companies in Boston 2. Find then save verified results to CRM.",
            "Find 2 Electrical companies in Boston and save verified results to the CRM.",
        ),
        (
            "Six existing CRM companies. Inspect them for missing information.",
            "Review six existing CRM companies and identify missing information.",
        ),
        (
            "Calendar events plus emails. Review together for unresolved commitments.",
            "Review emails and calendar events together to identify unresolved commitments.",
        ),
    ],
)
def test_bound_unseen_constituent_group(raw, expected):
    result = normalize_instruction_text(raw)
    assert result.normalized == expected
    assert result.original == raw
    assert verified_normalization(raw, expected, fragment_binding=True) is not None
    assert verified_normalization(raw, expected, fragment_binding=False) is None


@pytest.mark.parametrize(
    "raw",
    [
        "Denver plumbing companies. Four. Five. Find them.",
        "Denver plumbing companies. Four. Find them; delete existing records.",
        "Denver plumbing companies. Four. Send messages.",
        'Denver plumbing companies. Four. Find "Propects LLC".',
        "Denver plumbing companies. Four. If verified, save results.",
        "Denver plumbing companies. Find them.",
        "Denver plumbing companies. Four. Find them; report unverified matches.",
        "Unread emails. Review. Send all messages.",
    ],
)
def test_no_unbound_or_invented_relation(raw):
    assert bind_fragment_relations(raw) == raw


@pytest.mark.parametrize(
    "raw,scope,actions",
    [
        (
            "Review unread dawn compass and summarize outstanding requests.",
            "mail_request_summary",
            ["gtm.email_check", "research.synthesize_report"],
        ),
        (
            "Review upcoming east beacon events and identify scheduling conflicts.",
            "calendar_conflict_summary",
            ["google_calendar.events_read", "research.synthesize_report"],
        ),
        (
            "Review silver dash and east beacon together to identify unresolved commitments.",
            "joint_commitment_summary",
            ["gtm.email_check", "google_calendar.events_read", "research.synthesize_report"],
        ),
    ],
)
def test_learned_source_roles_transfer_into_dependent_reports(raw, scope, actions):
    cold = _compose(raw, profile=_profile(_project(minimum=3)))
    assert not cold.ready_to_start
    qualified = _compose(raw, profile=_profile(_project(*lessons(), minimum=3)))
    assert qualified.ready_to_start
    assert scope in qualified.intent.context_requirements
    assert [step.action_name for step in qualified.planned_steps] == actions
    from backend.services.mission_composition.interpretation.entrypoint import reproduce_understanding

    assert reproduce_understanding(qualified.intent, profile=_profile(_project(*lessons(), minimum=3))) is not None


def test_fragmented_recommendation_criterion_is_not_invented_or_lost():
    raw = "Boston electrical companies, three. Find, verify information, compare services, recommend strongest match"
    first = bind_fragment_relations(raw)
    assert first.endswith("recommend the strongest match.")
    revised = bind_fragment_relations(raw + " by breadth of verified services.")
    assert revised.endswith("recommend the strongest match by breadth of verified services.")


def test_contradicted_read_relation_does_not_survive_in_report_scope():
    from tests.unit.services.test_tgse_031_recursive_learning import updates

    raw = "Review unread dawn compass and summarize outstanding requests."
    contested = _compose(raw, profile=_profile(_project(*lessons(), *updates("calendar", 1), minimum=3)))
    assert not contested.ready_to_start
    revised = _compose(raw, profile=_profile(_project(*lessons(), *updates("calendar", 3), minimum=3)))
    assert not revised.ready_to_start
