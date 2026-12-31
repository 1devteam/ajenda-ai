from __future__ import annotations

import uuid
from unittest.mock import MagicMock

from backend.domain.execution_task import ExecutionTask
from backend.repositories.execution_task_repository import ExecutionTaskRepository


def test_cancel_superseded_by_ids_for_mission_only_updates_matching_planned_tasks() -> None:
    tenant_id = str(uuid.uuid4())
    mission_id = uuid.uuid4()
    task_id = uuid.uuid4()
    task = ExecutionTask(
        id=task_id,
        tenant_id=tenant_id,
        mission_id=mission_id,
        title="Materialized task",
        description="Planned materialized task",
        status="planned",
        metadata_json={},
    )
    session = MagicMock()
    session.scalars.return_value = [task]
    session.scalar.return_value = None  # Planned task has no issued dispatch.

    result = ExecutionTaskRepository(session).cancel_superseded_by_ids_for_mission(
        tenant_id=tenant_id,
        mission_id=mission_id,
        task_ids=[task_id],
    )

    assert result == [task]
    assert task.status == "cancelled"
    statement = session.scalars.call_args.args[0]
    compiled = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert "execution_tasks.id" in compiled
    assert "execution_tasks.tenant_id" in compiled
    assert "execution_tasks.mission_id" in compiled
    assert "execution_tasks.status" in compiled
    assert tenant_id in compiled
    session.add.assert_called_once_with(task)
    session.flush.assert_called_once_with()
    session.refresh.assert_called_once_with(task)


def test_cancel_superseded_by_ids_for_mission_skips_empty_id_list() -> None:
    session = MagicMock()

    result = ExecutionTaskRepository(session).cancel_superseded_by_ids_for_mission(
        tenant_id="tenant-a",
        mission_id=uuid.uuid4(),
        task_ids=[],
    )

    assert result == []
    session.scalars.assert_not_called()
    session.flush.assert_not_called()


def test_list_for_mission_for_tenant_enforces_both_scope_keys() -> None:
    tenant_id = str(uuid.uuid4())
    mission_id = uuid.uuid4()
    task = MagicMock(spec=ExecutionTask)
    session = MagicMock()
    session.scalars.return_value = [task]

    result = ExecutionTaskRepository(session).list_for_mission_for_tenant(
        mission_id=mission_id,
        tenant_id=tenant_id,
    )

    assert result == [task]
    statement = session.scalars.call_args.args[0]
    compiled = statement.compile()
    sql = str(compiled)
    assert "execution_tasks.mission_id" in sql
    assert "execution_tasks.tenant_id" in sql
    assert mission_id in compiled.params.values()
    assert tenant_id in compiled.params.values()
    assert "ORDER BY execution_tasks.created_at ASC, execution_tasks.id ASC" in sql


def test_retirement_cancels_only_unstarted_tasks_in_exact_receipt() -> None:
    tid, mid = str(uuid.uuid4()), uuid.uuid4()
    tasks = [
        ExecutionTask(
            id=uuid.uuid4(),
            tenant_id=tid,
            mission_id=mid,
            title="Task",
            description="Task",
            status=state,
            metadata_json={},
        )
        for state in ("queued", "pending_review", "planned", "completed", "failed")
    ]
    dispatch = MagicMock(status="published", published_at=object(), cancelled_at=None)
    session = MagicMock()
    session.scalars.return_value = tasks
    session.scalar.side_effect = [dispatch, None, None]
    retired = ExecutionTaskRepository(session).cancel_superseded_by_ids_for_mission(
        tenant_id=tid, mission_id=mid, task_ids=[t.id for t in tasks]
    )
    assert retired == tasks[:3]
    assert [t.status for t in tasks] == ["cancelled", "cancelled", "cancelled", "completed", "failed"]
    assert dispatch.status == "cancelled"
    assert dispatch.cancelled_at is None  # Existing maintainer owns published cleanup.
    assert tasks[0].metadata_json["superseded_previous_status"] == "queued"


def test_retirement_is_atomic_if_previous_generation_is_executing() -> None:
    import pytest

    from backend.repositories.execution_task_repository import MaterializationInFlightError

    tid, mid = str(uuid.uuid4()), uuid.uuid4()
    tasks = [
        ExecutionTask(
            id=uuid.uuid4(),
            tenant_id=tid,
            mission_id=mid,
            title="Task",
            description="Task",
            status=state,
            metadata_json={},
        )
        for state in ("queued", "claimed")
    ]
    session = MagicMock()
    session.scalars.return_value = tasks
    with pytest.raises(MaterializationInFlightError):
        ExecutionTaskRepository(session).cancel_superseded_by_ids_for_mission(
            tenant_id=tid, mission_id=mid, task_ids=[t.id for t in tasks]
        )
    assert [t.status for t in tasks] == ["queued", "claimed"]
    session.flush.assert_not_called()
