import pytest
from pydantic import ValidationError

from backend.api.routes.mission_composition import ComposeMissionRequest


def test_mission_action_scope_accepts_full_current_action_catalog() -> None:
    actions = [f"action.{index}" for index in range(51)]
    request = ComposeMissionRequest(instruction="Read records", allowed_actions=actions)
    assert request.allowed_actions == actions
    assert ComposeMissionRequest(instruction="Read records").allowed_actions is None
    assert ComposeMissionRequest(instruction="Read records", allowed_actions=[]).allowed_actions == []


def test_mission_action_scope_remains_bounded() -> None:
    with pytest.raises(ValidationError):
        ComposeMissionRequest(instruction="Read records", allowed_actions=["record.read"] * 101)
