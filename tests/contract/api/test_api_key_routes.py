"""Route-level tests for the /api-keys endpoints.

These tests use dependency overrides to avoid needing a real DB or OIDC stack.
The middleware stack is wired identically to production.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.routes.api_keys import router
from backend.app.dependencies.db import get_request_tenant_id, get_tenant_db_session
from backend.auth.principal import MachinePrincipal, PrincipalType
from backend.domain.tenant import Tenant
from backend.middleware.auth_context import AuthContextMiddleware
from backend.middleware.request_context import RequestContextMiddleware
from backend.middleware.tenant_context import TenantContextMiddleware

TENANT_A = str(uuid.uuid4())


def _build_app_with_overrides() -> tuple[FastAPI, TestClient]:
    """Build a minimal app with dependency overrides for DB and tenant context."""
    app = FastAPI()
    # Innermost → outermost registration (Starlette reverses at runtime):
    # RequestContext → Auth → Tenant
    # Execution order: Tenant → Auth → RequestContext → route
    settings_mock = MagicMock()
    app.state.settings = settings_mock
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(AuthContextMiddleware)
    app.add_middleware(TenantContextMiddleware)
    app.include_router(router)

    # Override DB and tenant dependencies so no real Postgres or OIDC is needed
    def override_get_tenant_db_session():
        yield MagicMock()

    def override_get_request_tenant_id() -> uuid.UUID:
        return uuid.UUID(TENANT_A)

    app.dependency_overrides[get_tenant_db_session] = override_get_tenant_db_session
    app.dependency_overrides[get_request_tenant_id] = override_get_request_tenant_id

    return app, TestClient(app, raise_server_exceptions=False)


def test_api_key_routes_missing_tenant_header_returns_400() -> None:
    """POST /api-keys without X-Tenant-Id must return 400."""
    _, client = _build_app_with_overrides()
    resp = client.post("/api-keys", json={"scopes": []})
    assert resp.status_code == 400


def test_api_key_routes_missing_auth_returns_401() -> None:
    """POST /api-keys without auth credentials must return 401."""
    _, client = _build_app_with_overrides()
    resp = client.post(
        "/api-keys",
        headers={"X-Tenant-Id": TENANT_A},
        json={"scopes": []},
    )
    assert resp.status_code == 401


@pytest.mark.parametrize(
    ("path", "permission", "body"),
    [
        ("/api-keys", "api_keys:create", {"scopes": []}),
        ("/api-keys/key-1/revoke", "api_keys:revoke", None),
    ],
)
@pytest.mark.parametrize("allowed", [False, True])
def test_api_key_route_authority(path: str, permission: str, body: dict[str, list[str]] | None, allowed: bool) -> None:
    """Exercise real RBAC and HTTP mapping; mock only credential lookup and storage."""
    app, client = _build_app_with_overrides()
    session = MagicMock()

    def override_session():
        yield session

    app.dependency_overrides[get_tenant_db_session] = override_session
    # Keep the real tenant lifecycle middleware active. Only its SQL lookup
    # is mocked; lifecycle decisions must use a real, explicitly active row.
    tenant = Tenant(
        id=uuid.UUID(TENANT_A),
        name="Synthetic tenant",
        slug="synthetic-tenant",
        status="active",
        plan="free",
        deleted_at=None,
    )
    tenant_lookup = MagicMock()
    tenant_lookup.get.return_value = tenant
    runtime = MagicMock()
    runtime.session_factory.return_value = tenant_lookup
    auth_session = MagicMock()
    runtime.tenant_session_context.return_value.__enter__.return_value = auth_session
    app.state.database_runtime = runtime
    principal = MachinePrincipal(
        subject_id="machine-1",
        tenant_id=TENANT_A,
        principal_type=PrincipalType.MACHINE,
        roles=("tenant_operator",) if allowed else ("signup_bootstrap",),
        key_id="machine-1",
    )
    record = SimpleNamespace(key_id="key-1", tenant_id=TENANT_A, scopes_json=[])
    with (
        patch("backend.middleware.auth_context.ApiKeyService") as authentication,
        patch(
            "backend.api.routes._authorization.get_settings",
            return_value=SimpleNamespace(authz_policy_mode="rbac"),
        ),
        patch("backend.api.routes.api_keys.ApiKeyService") as lifecycle,
        patch("backend.api.routes.api_keys.QuotaEnforcementService") as quota,
    ):
        authentication.return_value.authenticate_machine.return_value = principal
        lifecycle.return_value.create_key.return_value = ("synthetic-secret", record)
        response = client.post(path, headers={"X-Tenant-Id": TENANT_A, "X-Api-Key": "machine-1.synthetic"}, json=body)
        tenant_lookup.get.assert_called_once_with(Tenant, uuid.UUID(TENANT_A))
        tenant_lookup.close.assert_called_once_with()
        runtime.tenant_session_context.assert_called_once_with(TENANT_A)
        authentication.assert_called_once_with(session=auth_session)
        authentication.return_value.authenticate_machine.assert_called_once_with(
            tenant_id=TENANT_A, key_id="machine-1", plaintext="synthetic"
        )
        if not allowed:
            assert response.status_code == 403
            assert response.json() == {"detail": f"missing permission: {permission}"}
            lifecycle.assert_not_called()
            quota.assert_not_called()
            session.add.assert_called_once()
            event = session.add.call_args.args[0]
            assert event.category == "authz"
            assert event.action == "denied"
            assert event.payload_json == {"permission": permission, "policy_source": "rbac"}
        elif permission == "api_keys:create":
            assert response.status_code == 200
            assert response.json() == {
                "key_id": "key-1",
                "tenant_id": TENANT_A,
                "scopes": [],
                "plaintext_key": "key-1.synthetic-secret",
            }
            quota.return_value.reserve_api_key_capacity.assert_called_once_with(uuid.UUID(TENANT_A))
            lifecycle.return_value.create_key.assert_called_once_with(tenant_id=TENANT_A, scopes=())
            lifecycle.return_value.revoke_key.assert_not_called()
        else:
            assert response.status_code == 200
            assert response.json() == {"key_id": "key-1", "status": "revoked"}
            lifecycle.return_value.revoke_key.assert_called_once_with(key_id="key-1")
            lifecycle.return_value.create_key.assert_not_called()
            quota.assert_not_called()
