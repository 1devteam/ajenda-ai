from __future__ import annotations

from unittest.mock import MagicMock, call

import pytest

from backend.services import operations_service
from backend.services.operations_service import OperationsService
from backend.services.runtime_maintainer import RecoverySummary


@pytest.fixture
def recovery_dependencies(monkeypatch: pytest.MonkeyPatch):
    """Exercise the real operations owner with separately scoped session doubles."""
    control_session = MagicMock()
    queue = MagicMock()
    factory = MagicMock()
    roster_session = factory.return_value.__enter__.return_value
    sessions: list[tuple[str, MagicMock]] = []
    events = []
    maintainer = MagicMock()
    roster = MagicMock()
    roster.return_value.list_tenant_ids.return_value = ["tenant-a", "tenant-b"]
    monkeypatch.setattr(operations_service, "TenantRepository", roster)

    def open_session(session_factory, tenant_id):
        assert session_factory is factory
        if tenant_id in ("tenant-a", "tenant-b"):
            factory.return_value.__exit__.assert_called_once()
        session = MagicMock()
        session.__enter__.return_value = session
        sessions.append((tenant_id, session))
        return session

    def audit_repository(session):
        assert sessions[-1] == ("admin-home-tenant", session)
        repository = MagicMock()
        repository.append.side_effect = events.append
        return repository

    service = OperationsService(control_session, queue, session_factory=factory)
    monkeypatch.setattr(operations_service, "open_tenant_session", open_session)
    monkeypatch.setattr(operations_service, "AuditEventRepository", audit_repository)
    monkeypatch.setattr(operations_service, "RuntimeMaintainer", maintainer)
    return service, roster_session, queue, sessions, events, maintainer, roster


def test_manual_global_recovery_records_human_trigger_identity(recovery_dependencies) -> None:
    service, control, queue, sessions, events, maintainer, roster = recovery_dependencies
    maintainer.return_value.recover_expired_leases.side_effect = [
        RecoverySummary(3, 2, 1, mismatched_state_count=4, dispatch_published_count=2),
        RecoverySummary(1, 1, 0, mismatched_state_count=1, dispatch_published_count=3),
    ]

    summary = service.trigger_recovery(actor="user:admin-1", actor_tenant_id="admin-home-tenant")

    assert summary == RecoverySummary(4, 3, 1, mismatched_state_count=5, dispatch_published_count=5)
    assert [tenant for tenant, _ in sessions] == ["admin-home-tenant", "tenant-a", "tenant-b", "admin-home-tenant"]
    assert len({id(session) for _, session in sessions}) == 4
    assert maintainer.call_args_list == [
        call(sessions[1][1], queue, tenant_id="tenant-a"),
        call(sessions[2][1], queue, tenant_id="tenant-b"),
    ]
    roster.assert_called_once_with(control)
    assert [event.action for event in events] == ["global_recovery_requested", "global_recovery_completed"]
    assert all(event.actor == "user:admin-1" and event.tenant_id == "admin-home-tenant" for event in events)
    assert events[0].payload_json["trigger_source"] == "manual_api"
    assert events[1].payload_json["mismatched_state_count"] == 5
    assert events[1].payload_json["completed_tenant_count"] == 2
    for _, session in sessions:
        session.commit.assert_called_once_with()
        session.__exit__.assert_called_once()
    control.commit.assert_not_called()


def test_manual_recovery_failure_records_committed_partial_work(recovery_dependencies) -> None:
    service, _, _, sessions, events, maintainer, _ = recovery_dependencies
    maintainer.return_value.recover_expired_leases.side_effect = [
        RecoverySummary(2, 1, 1),
        RuntimeError("tenant recovery failed"),
    ]

    with pytest.raises(RuntimeError, match="tenant recovery failed"):
        service.trigger_recovery(actor="user:admin-1", actor_tenant_id="admin-home-tenant")

    assert [event.action for event in events] == ["global_recovery_requested", "global_recovery_failed"]
    assert events[1].payload_json["completed_tenant_count"] == 1
    assert events[1].payload_json["expired_lease_count"] == 2
    assert events[1].payload_json["error_type"] == "RuntimeError"
    assert [tenant for tenant, _ in sessions] == ["admin-home-tenant", "tenant-a", "tenant-b", "admin-home-tenant"]
    sessions[1][1].commit.assert_called_once_with()
    sessions[2][1].commit.assert_not_called()
    sessions[2][1].__exit__.assert_called_once()
    sessions[3][1].commit.assert_called_once_with()


def test_manual_recovery_refuses_unscoped_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    maintainer = MagicMock()
    monkeypatch.setattr(operations_service, "RuntimeMaintainer", maintainer)
    service = OperationsService(MagicMock(), MagicMock())

    with pytest.raises(RuntimeError, match="database session factory"):
        service.trigger_recovery(actor="user:admin-1", actor_tenant_id="admin-home-tenant")

    maintainer.assert_not_called()
