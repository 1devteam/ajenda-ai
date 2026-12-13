from __future__ import annotations

import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

from sqlalchemy.dialects import postgresql

from backend.domain.mission import Mission
from backend.repositories.mission_repository import MissionRepository


def test_get_for_tenant_uses_tenant_scoped_query() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    mission = Mission(tenant_id=tenant_id, objective="Tenant-scoped mission", metadata_json={})
    session = MagicMock()
    session.scalar.return_value = mission

    result = MissionRepository(session).get_for_tenant(mission_id=mission_id, tenant_id=tenant_id)

    assert result is mission
    statement = session.scalar.call_args.args[0]
    compiled = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert "missions.id" in compiled
    assert "missions.tenant_id" in compiled
    assert tenant_id in compiled


def test_get_for_tenant_pauses_review_hold_without_active_tasks() -> None:
    tenant_id = str(uuid.uuid4())
    mission = Mission(
        tenant_id=tenant_id,
        objective="Review-held mission",
        status="running",
        metadata_json={},
    )
    mission.id = uuid.uuid4()
    mission.updated_at = datetime.now(UTC)
    session = MagicMock()
    session.scalar.return_value = mission
    session.execute.return_value.all.return_value = [(mission.id, "pending_review", 1), (mission.id, "completed", 3)]

    result = MissionRepository(session).get_for_tenant(mission_id=mission.id, tenant_id=tenant_id)

    assert result is mission
    assert mission.status == "paused"
    assert mission.metadata_json["runtime_reconciliation"]["reason"] == "review_hold_without_active_tasks"
    session.flush.assert_called_once_with()


def test_lock_for_tenant_uses_tenant_scoped_for_update_query() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    mission = Mission(tenant_id=tenant_id, objective="Tenant-scoped mission", metadata_json={})
    session = MagicMock()
    session.scalar.return_value = mission

    result = MissionRepository(session).lock_for_tenant(mission_id=mission_id, tenant_id=tenant_id)

    assert result is mission
    statement = session.scalar.call_args.args[0]
    compiled = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "missions.id" in compiled
    assert "missions.tenant_id" in compiled
    assert tenant_id in compiled
    assert "FOR UPDATE" in compiled


def test_update_metadata_flushes_and_refreshes_existing_mission() -> None:
    mission = Mission(tenant_id="tenant-a", objective="Tenant-scoped mission", metadata_json={})
    session = MagicMock()

    result = MissionRepository(session).update_metadata(
        mission=mission,
        metadata_json={"mission_plan": {"schema_version": 1, "planning_status": "draft"}},
    )

    assert result is mission
    assert mission.metadata_json == {"mission_plan": {"schema_version": 1, "planning_status": "draft"}}
    session.add.assert_called_once_with(mission)
    session.flush.assert_called_once_with()
    session.refresh.assert_called_once_with(mission)


def test_list_by_tenant_pauses_review_hold_without_active_tasks() -> None:
    tenant_id = str(uuid.uuid4())
    mission = Mission(
        tenant_id=tenant_id,
        objective="Review-held mission",
        status="running",
        metadata_json={},
    )
    mission.id = uuid.uuid4()
    mission.updated_at = datetime.now(UTC)
    session = MagicMock()
    session.scalars.return_value = [mission]
    session.execute.return_value.all.return_value = [(mission.id, "pending_review", 1), (mission.id, "completed", 3)]

    result = MissionRepository(session).list_by_tenant(tenant_id)

    assert result == [mission]
    assert mission.status == "paused"
    assert mission.metadata_json["runtime_reconciliation"]["reason"] == "review_hold_without_active_tasks"
    session.flush.assert_called_once_with()


def test_mission_aggregate_counts_are_tenant_scoped_and_status_specific() -> None:
    tenant_id = str(uuid.uuid4())
    session = MagicMock()
    session.scalar.side_effect = [7, 3]
    repository = MissionRepository(session)

    assert repository.count_by_tenant(tenant_id) == 7
    assert repository.count_completed_by_tenant(tenant_id) == 3

    count_statement = session.scalar.call_args_list[0].args[0]
    completed_statement = session.scalar.call_args_list[1].args[0]
    count_sql = str(count_statement.compile(compile_kwargs={"literal_binds": True}))
    completed_sql = str(completed_statement.compile(compile_kwargs={"literal_binds": True}))
    assert tenant_id in count_sql
    assert tenant_id in completed_sql
    assert "completed" in completed_sql


def test_read_for_tenant_does_not_reconcile_review_holds() -> None:
    tenant_id = str(uuid.uuid4())
    mission = Mission(
        id=uuid.uuid4(), tenant_id=tenant_id, objective="Review-held mission", status="running", metadata_json={}
    )
    session = MagicMock()
    session.scalar.return_value = mission
    result = MissionRepository(session).read_for_tenant(mission_id=mission.id, tenant_id=tenant_id)
    assert result is mission
    assert mission.status == "running"
    assert mission.metadata_json == {}
    session.execute.assert_not_called()
    session.add.assert_not_called()
    session.flush.assert_not_called()
    session.commit.assert_not_called()
    statement = session.scalar.call_args.args[0]
    compiled = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert "missions.id" in compiled and tenant_id in compiled
