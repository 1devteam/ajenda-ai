from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from backend.api.routes import operations
from backend.auth.permissions import Permission
from backend.services.runtime_maintainer import RecoverySummary


def test_global_recovery_requires_platform_permission_and_propagates_actor(monkeypatch) -> None:
    permission_seen: list[Permission] = []
    trigger_args: dict[str, str] = {}
    factory = object()
    db = MagicMock()
    bind = MagicMock()
    monkeypatch.setattr(operations, "bind_tenant_session", bind)

    def _require_platform_permission(*, request, db, permission) -> None:
        bind.assert_called_once_with(db, "admin-home-tenant")
        permission_seen.append(permission)

    class _OperationsService:
        def __init__(self, db: object, queue: object, *, session_factory: object) -> None:
            assert permission_seen == [Permission.PLATFORM_OPERATE]
            assert session_factory is factory

        def trigger_recovery(self, *, actor: str, actor_tenant_id: str) -> RecoverySummary:
            trigger_args["actor"] = actor
            trigger_args["actor_tenant_id"] = actor_tenant_id
            return RecoverySummary(
                expired_lease_count=2,
                requeued_task_count=1,
                dead_lettered_count=1,
            )

    monkeypatch.setattr(operations, "require_platform_permission", _require_platform_permission)
    monkeypatch.setattr(operations, "OperationsService", _OperationsService)

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(database_runtime=SimpleNamespace(session_factory=factory))),
        state=SimpleNamespace(
            principal=SimpleNamespace(
                subject_id="user:admin-1",
                tenant_id="admin-home-tenant",
            )
        ),
    )

    result = operations.trigger_recovery(request=request, db=db, queue=object())

    db.commit.assert_called_once_with()
    assert permission_seen == [Permission.PLATFORM_OPERATE]
    assert trigger_args == {
        "actor": "user:admin-1",
        "actor_tenant_id": "admin-home-tenant",
    }
    assert result == {
        "expired_lease_count": 2,
        "requeued_task_count": 1,
        "dead_lettered_count": 1,
    }


def test_platform_denial_commits_actor_scoped_audit_without_recovery(monkeypatch) -> None:
    db = MagicMock()
    binder = MagicMock()
    service = MagicMock()
    monkeypatch.setattr(operations, "bind_tenant_session", binder)
    monkeypatch.setattr(operations, "OperationsService", service)

    def deny(**kwargs):
        binder.assert_called_once_with(db, "actor-tenant")
        raise HTTPException(status_code=403, detail="denied")

    monkeypatch.setattr(operations, "require_platform_permission", deny)
    request = SimpleNamespace(
        state=SimpleNamespace(principal=SimpleNamespace(subject_id="viewer", tenant_id="actor-tenant"))
    )
    with pytest.raises(HTTPException) as exc:
        operations.trigger_recovery(request=request, db=db, queue=MagicMock())
    assert exc.value.status_code == 403
    db.commit.assert_called_once_with()
    service.assert_not_called()
