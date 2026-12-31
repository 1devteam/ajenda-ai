"""Structural release regressions: independent scope only when meaning requires it."""

import pytest

from backend.services.mission_composition.service import MissionCompositionService


@pytest.mark.parametrize(
    "instruction",
    [
        "Find two public libraries in Austin, Texas. Verify their official websites and street addresses. Return a concise factual report with supporting source URLs.",
        "Find one public museum in Austin, Texas. Verify its official website, street address and opening hours. Return a concise factual report with supporting source URLs.",
    ],
)
def test_referenced_research_preserves_native_dependent_graph(instruction: str) -> None:
    result = MissionCompositionService().compose(tenant_id="release-compat-fixture", instruction=instruction)
    assert result.ready_to_start
    assert result.intent.objective_scope_status is None
    assert set(result.allowed_actions) == {
        "web.research",
        "research.verify_public_candidates",
        "research.synthesize_report",
    }
    # An absent new scope property must not change old canonical plan payloads.
    assert all("objective_scope_id" not in s.model_dump(mode="json") for s in result.planned_steps)


def test_independent_result_scope_identity_remains_on_graph_and_plan() -> None:
    result = MissionCompositionService().compose(
        tenant_id="release-compat-fixture",
        instruction="Review two existing companies from Ajenda internal CRM records. Read Ajenda's approved business profile.",
    )
    assert result.ready_to_start
    assert result.intent.objective_scope_status == "complete"
    assert len(result.planned_steps) == 2
    assert all(
        step.objective_scope_id and step.model_dump(mode="json")["objective_scope_id"] for step in result.planned_steps
    )
    assert len({step.objective_scope_id for step in result.planned_steps}) == 2
