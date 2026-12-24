"""Exercise exclusion scope through the canonical composition service."""

from itertools import permutations

import pytest

from backend.services.mission_composition.interpretation.lexical import qualification_prohibition_observations
from backend.services.mission_composition.service import MissionCompositionService

_BASE = "Find three commercial HVAC companies in Dallas, Texas using public web research. "
_ITEMS = ("qualify prospects", "save records to CRM", "send messages", "contact anyone")


@pytest.mark.parametrize("items", list(permutations(_ITEMS)))
def test_negative_list_order(items: tuple[str, ...]) -> None:
    """Changing list order must never introduce forbidden work."""
    clause = "Do not " + ", ".join(items[:-1]) + ", or " + items[-1]
    record = MissionCompositionService().compose(tenant_id="scope", instruction=_BASE + clause + ".")
    assert record.ready_to_start
    assert "qualify_prospects" in record.intent.forbidden_canonical_outcomes
    assert {"sales.qualify", "gtm.crm_upsert", "gtm.email_send"} <= set(record.forbidden_actions)
    assert {step.action_name for step in record.planned_steps} == {"web.research", "research.verify_public_candidates"}


def test_reporting_condition_is_independent() -> None:
    """A reporting condition cannot change the preceding exclusion."""
    record = MissionCompositionService().compose(
        tenant_id="scope",
        instruction=_BASE.replace(", Texas", "")
        + "Do not send messages or qualify prospects. If fewer than three companies can be verified, report only the verified results.",
    )
    assert "sales.qualify" in record.forbidden_actions
    assert "sales.qualify" not in record.allowed_actions
    assert record.ready_to_start
    assert record.intent.verified_result_target == 3
    assert not any(g.code == "conditional_plan_unsupported" for g in record.intelligence_envelope.layer_gaps)
    verifier = next(step for step in record.planned_steps if step.action_name == "research.verify_public_candidates")
    assert verifier.tool_input["minimum_verified_quantity"] == 0
    assert verifier.tool_input["requested_quantity"] == 3


@pytest.mark.parametrize(
    "text",
    [
        "Do not send messages or qualify prospects in Houston.",
        "Do not send messages or qualify prospects?",
        "If approved, then do not send messages or qualify prospects.",
        "Do not qualify prospects unless approved.",
        "Do not save records to CRM, qualify prospects.",
    ],
)
def test_no_global_withdrawal(text: str) -> None:
    """Preserve uncertainty about a scoped or ambiguous directive."""
    assert not qualification_prohibition_observations(text)[0]


def test_report_condition_preserves_coverage_and_planner_gaps() -> None:
    """A separate reporting constraint remains material without authorizing work."""
    exclusion = "Do not qualify prospects, save records to CRM, send messages, or contact anyone"
    limit = "If fewer than three companies can be verified, report only the verified results"
    record = MissionCompositionService().compose(
        tenant_id="scope",
        instruction="Find three commercial HVAC companies in Dallas, Texas, using publicly available information. "
        "Verify each company's official website and business location. Return a consolidated report containing "
        "the company name, official website, business address, services offered, and supporting source URLs. "
        f"{exclusion}. {limit}.",
    )
    assert record.intent.interpretation_ready
    assert not record.intent.unmatched_material_clauses
    for clause, expected in zip(record.intent.interpreted_clauses[-2:], (exclusion, limit), strict=True):
        assert clause.text == expected
        assert clause.material and clause.status == "recognized"
        assert not clause.mapped_outcomes
    assert set(record.intent.requested_outcomes) == {"research_prospects", "synthesize_research_report"}
    assert not record.ready_to_start
    assert record.planned_steps and all(step.compile_gap for step in record.planned_steps)
    assert not record.task_graph_preview.get("nodes")
    assert {"conditional_plan_unsupported", "deliverable_field_unsupported", "deliverable_requirement_unresolved"} <= {
        gap.code for gap in record.intelligence_envelope.layer_gaps
    }
