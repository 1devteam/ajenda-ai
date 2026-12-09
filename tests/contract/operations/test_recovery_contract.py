from __future__ import annotations

import uuid
from unittest.mock import MagicMock

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend.api.routes.operations import router
from backend.app.dependencies.db import get_db_session
from backend.app.dependencies.services import get_queue_adapter
from backend.auth.principal import Principal, PrincipalType
from backend.services.runtime_maintainer import RecoverySummary


class _RecoveryOpsService:
    def trigger_recovery(self, *, actor: str, actor_tenant_id: str) -> RecoverySummary:
        assert actor == "test-admin"
        assert actor_tenant_id
        return RecoverySummary(
            expired_lease_count=2,
            requeued_task_count=1,
            dead_lettered_count=3,
        )


def test_recovery_route_returns_full_summary_payload_for_platform_admin(monkeypatch) -> None:
    app = FastAPI()
    app.state.database_runtime = MagicMock()
    tenant_id = uuid.uuid4()

    @app.middleware("http")
    async def _inject_principal(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.principal = Principal(
            subject_id="test-admin",
            tenant_id=str(tenant_id),
            principal_type=PrincipalType.USER,
            roles=("admin",),
        )
        return await call_next(request)

    app.include_router(router, prefix="/v1")

    def _db_dep():
        yield MagicMock()

    def _queue_dep():
        return MagicMock()

    app.dependency_overrides[get_db_session] = _db_dep
    app.dependency_overrides[get_queue_adapter] = _queue_dep

    monkeypatch.setattr(
        "backend.api.routes.operations.OperationsService",
        lambda *_args, **_kwargs: _RecoveryOpsService(),
    )

    bind = MagicMock()
    monkeypatch.setattr("backend.api.routes.operations.bind_tenant_session", bind)
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post("/v1/operations/recovery")

    assert response.status_code == 200
    assert bind.call_args.args[1] == str(tenant_id)
    assert response.json() == {
        "expired_lease_count": 2,
        "requeued_task_count": 1,
        "dead_lettered_count": 3,
    }
