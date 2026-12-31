import pytest
from pydantic import ValidationError

from backend.api.routes.mission_composition import ComposeMissionRequest
from backend.services.mission_composition.service import MissionCompositionService


def test_mission_action_scope_accepts_full_current_action_catalog() -> None:
    actions = [f"action.{index}" for index in range(51)]
    request = ComposeMissionRequest(instruction="Read records", allowed_actions=actions)
    assert request.allowed_actions == actions
    assert ComposeMissionRequest(instruction="Read records").allowed_actions is None
    assert ComposeMissionRequest(instruction="Read records", allowed_actions=[]).allowed_actions == []


def test_mission_action_scope_remains_bounded() -> None:
    with pytest.raises(ValidationError):
        ComposeMissionRequest(instruction="Read records", allowed_actions=["record.read"] * 101)


def test_full_permission_catalog_survives_composition_and_unknown_actions_never_grant() -> None:
    actions = ["record.search", *[f"unknown.action.{index}" for index in range(50)]]
    proposal = MissionCompositionService().compose(
        tenant_id="permission-catalog-fixture",
        instruction="Review two existing companies from Ajenda internal CRM records.",
        requested_allowed_actions=actions,
    )
    assert proposal.ready_to_start
    assert proposal.requested_allowed_actions == actions
    assert proposal.allowed_actions == ["record.search"]
