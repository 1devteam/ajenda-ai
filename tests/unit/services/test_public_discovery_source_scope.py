from __future__ import annotations

import uuid

import pytest

from backend.services.abilities.catalog import ABILITY_MANIFESTS_BY_ACTION
from backend.services.abilities.runtime_governance import manifest_requires_human_approval
from backend.services.mission_composition.contracts import MissionCompositionRecord, PlannedStepPreview
from backend.services.mission_composition.service import MissionCompositionService
from backend.services.tools.action_registry import get_default_action_registry
from backend.services.tools.schemas import ToolInvocation


def _compose(instruction: str) -> MissionCompositionRecord:
    return MissionCompositionService().compose(tenant_id=str(uuid.uuid4()), instruction=instruction)


def _research(record: MissionCompositionRecord) -> PlannedStepPreview:
    assert record.ready_to_start
    return next(step for step in record.planned_steps if step.action_name == "web.research")


def _requires_review(step: PlannedStepPreview) -> bool:
    invocation = ToolInvocation(action=step.action_name, input=step.tool_input)
    action = get_default_action_registry().get(step.action_name)
    return manifest_requires_human_approval(
        ABILITY_MANIFESTS_BY_ACTION[step.action_name],
        invocation=invocation,
        effective_side_effect_class=action.side_effect_for(invocation),
    )


@pytest.mark.parametrize(
    "discovery",
    [
        "Find three municipal recycling centers in Denver and report their public hours.",
        "Find four public parks in Portland, Oregon. Verify their official websites and street addresses.",
        "Find two libraries in Sacramento, California. Verify their official websites.",
    ],
)
def test_public_discovery_does_not_inherit_unrelated_profile_source(discovery: str) -> None:
    standalone = _research(_compose(discovery))
    combined = _compose(discovery + " Read Ajenda's approved business profile.")
    step = _research(combined)
    assert step.tool_input == standalone.tool_input
    assert step.tool_input["public_only"] is True
    assert "profile" not in str(step.tool_input).casefold()
    assert not _requires_review(step)
    assert any(s.action_name == "retrieval.hybrid_search" for s in combined.planned_steps)


@pytest.mark.parametrize(
    "instruction",
    [
        "Read Ajenda's approved business profile. Based on it, find five relevant companies in Boston.",
        "Find three grant providers in Oregon using Ajenda's approved business profile.",
        "Find 3 HVAC companies in Dallas using local fixtures only. Read Ajenda's approved business profile.",
    ],
)
def test_unproven_or_private_discovery_scope_does_not_gain_public_exemption(instruction: str) -> None:
    record = _compose(instruction)
    step = _research(record)
    assert step.tool_input.get("public_only") is not True
    assert _requires_review(step)


def test_unrecognized_standalone_instruction_is_not_promoted_by_profile() -> None:
    discovery = "Locate two libraries in Sacramento, California. Verify their official websites."
    assert not _compose(discovery).ready_to_start
    combined = _compose(discovery + " Read Ajenda's approved business profile.")
    assert not any(step.action_name == "web.research" for step in combined.planned_steps)
