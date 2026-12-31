"""Launch consumes real materialization status, not merely an admission flag."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from backend.api.routes import mission
from backend.services.mission_bridge.materialization import readiness_item


def test_launch_returns_materialization_blocker_without_queue_admission() -> None:
    mission_id, tenant_id = uuid4(), uuid4()
    blocker = readiness_item(
        code="runtime_task_preview_incomplete",
        status="failed",
        message="Materialization could not represent every admitted node.",
    )
    materialized = SimpleNamespace(
        materialization_status="blocked",
        created_execution_task_ids=[],
        blockers=[blocker],
    )
    with (
        patch("backend.api.routes.mission.require_route_permission"),
        patch("backend.services.mission_composition.service.MissionCompositionService") as composition,
        patch("backend.api.routes.mission.admit_mission_graph_to_runtime"),
        patch("backend.api.routes.mission.materialize_mission_runtime_tasks", return_value=materialized),
        patch("backend.api.routes.mission._admit_mission_runtime_queue") as queue,
    ):
        composition.return_value.compile_for_mission.return_value = {"compile_status": "ready"}
        result = mission.launch_mission(
            mission_id=mission_id,
            request=MagicMock(headers={}),
            body={},
            tenant_id=tenant_id,
            db=MagicMock(),
            queue=MagicMock(),
        )

    queue.assert_not_called()
    assert result.runtime_tasks_materialized == 0
    assert result.queued_task_ids == []
    assert result.blockers == [blocker.model_dump(mode="json")]


def test_launch_preserves_successful_materialization_and_queue_receipt() -> None:
    mission_id, tenant_id, task_id = uuid4(), uuid4(), uuid4()
    materialized = SimpleNamespace(
        materialization_status="materialized",
        created_execution_task_ids=[task_id],
        blockers=[],
    )
    with (
        patch("backend.api.routes.mission.require_route_permission"),
        patch("backend.services.mission_composition.service.MissionCompositionService") as composition,
        patch("backend.api.routes.mission.admit_mission_graph_to_runtime"),
        patch("backend.api.routes.mission.materialize_mission_runtime_tasks", return_value=materialized),
        patch(
            "backend.api.routes.mission._admit_mission_runtime_queue",
            return_value={"queued_task_ids": [str(task_id)], "blockers": []},
        ) as queue,
    ):
        composition.return_value.compile_for_mission.return_value = {"compile_status": "ready"}
        result = mission.launch_mission(
            mission_id=mission_id,
            request=MagicMock(headers={}),
            body={},
            tenant_id=tenant_id,
            db=MagicMock(),
            queue=MagicMock(),
        )

    queue.assert_called_once()
    assert result.runtime_tasks_materialized == 1
    assert result.queued_task_ids == [str(task_id)]
    assert result.blockers == []
