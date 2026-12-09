from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import Select

from backend.repositories.runtime_queue_dispatch_repository import RuntimeQueueDispatchRepository
from backend.services.branch_manager import BranchManager
from backend.services.runtime_maintainer import RuntimeMaintainer
from backend.services.runtime_queue_dispatcher import DispatchPublishSummary
from backend.services.workforce_provisioner import WorkforceProvisioner


class _MissionLookup:
    def __init__(self, result: object | None) -> None:
        self._result = result

    def get_for_tenant(self, *, mission_id: uuid.UUID, tenant_id: str) -> object | None:
        return self._result


class _BranchLookup:
    def __init__(self, result: object | None) -> None:
        self._result = result

    def get(self, branch_id: uuid.UUID) -> object | None:
        return self._result


def test_branch_creation_rejects_mission_not_owned_by_tenant() -> None:
    manager = object.__new__(BranchManager)
    manager._missions = _MissionLookup(None)
    manager._branches = _BranchLookup(None)

    with pytest.raises(ValueError, match="mission not found for tenant"):
        manager.create_branch(
            tenant_id="tenant-a",
            mission_id=uuid.uuid4(),
            parent_branch_id=None,
            reason="test",
        )


def test_branch_creation_rejects_parent_from_other_tenant() -> None:
    mission_id = uuid.uuid4()
    manager = object.__new__(BranchManager)
    manager._missions = _MissionLookup(SimpleNamespace(id=mission_id, tenant_id="tenant-a"))
    manager._branches = _BranchLookup(SimpleNamespace(id=uuid.uuid4(), tenant_id="tenant-b", mission_id=mission_id))

    with pytest.raises(ValueError, match="parent branch not found for tenant mission"):
        manager.create_branch(
            tenant_id="tenant-a",
            mission_id=mission_id,
            parent_branch_id=uuid.uuid4(),
            reason="test",
        )


def test_branch_creation_rejects_parent_from_different_mission() -> None:
    mission_id = uuid.uuid4()
    manager = object.__new__(BranchManager)
    manager._missions = _MissionLookup(SimpleNamespace(id=mission_id, tenant_id="tenant-a"))
    manager._branches = _BranchLookup(SimpleNamespace(id=uuid.uuid4(), tenant_id="tenant-a", mission_id=uuid.uuid4()))

    with pytest.raises(ValueError, match="parent branch not found for tenant mission"):
        manager.create_branch(
            tenant_id="tenant-a",
            mission_id=mission_id,
            parent_branch_id=uuid.uuid4(),
            reason="test",
        )


def test_workforce_provisioner_rejects_mission_not_owned_by_tenant() -> None:
    provisioner = object.__new__(WorkforceProvisioner)
    provisioner._missions = _MissionLookup(None)

    with pytest.raises(ValueError, match="mission not found for tenant"):
        provisioner.provision_fleet(
            tenant_id="tenant-a",
            mission_id=uuid.uuid4(),
            fleet_name="test fleet",
            agent_specs=[],
        )


def test_maintenance_dispatch_candidates_are_explicitly_tenant_filtered() -> None:
    session = MagicMock()
    repository = RuntimeQueueDispatchRepository(session)
    now = datetime.now(UTC)
    repository.list_due_pending(now=now, tenant_id="tenant-a")
    repository.list_cancelled_for_cleanup(now=now, tenant_id="tenant-a")

    assert session.scalars.call_count == 2
    for invocation in session.scalars.call_args_list:
        compiled = invocation.args[0].compile(dialect=postgresql.dialect())
        assert "runtime_queue_dispatches.tenant_id = " in str(compiled)
        assert compiled.params["tenant_id_1"] == "tenant-a"
        assert "FOR UPDATE SKIP LOCKED" in str(compiled)


def test_scoped_maintainer_filters_lease_and_task_identity_and_checks_empty_tenant_queue() -> None:
    session = MagicMock()
    session.execute.return_value.all.return_value = []
    session.scalars.return_value.all.return_value = []
    queue = MagicMock()
    queue.list_processing.return_value = []
    maintainer = RuntimeMaintainer(session, queue, tenant_id="tenant-a")
    maintainer._dispatches = MagicMock()
    maintainer._dispatches.publish_due.return_value = DispatchPublishSummary()

    summary = maintainer.recover_expired_leases()

    assert summary.expired_lease_count == 0
    selects = [c.args[0] for c in session.execute.call_args_list if isinstance(c.args[0], Select)]
    assert len(selects) == 1
    compiled = selects[0].compile()
    sql = str(compiled)
    assert "worker_leases.tenant_id = execution_tasks.tenant_id" in sql
    assert "worker_leases.tenant_id = :" in sql
    assert "execution_tasks.tenant_id = :" in sql
    assert [value for value in compiled.params.values() if value == "tenant-a"] == ["tenant-a", "tenant-a"]
    queue.list_processing.assert_called_once_with(tenant_id="tenant-a")
    assert session.scalars.call_count == 1
    deliverable_query = session.scalars.call_args.args[0].compile()
    assert "execution_tasks.tenant_id = :" in str(deliverable_query)
    assert deliverable_query.params["tenant_id_1"] == "tenant-a"
