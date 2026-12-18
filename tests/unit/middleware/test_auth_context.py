from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from backend.auth.jwt_validator import JwtValidationError
from backend.middleware.auth_context import AuthContextMiddleware


def _request(
    path: str = "/runtime/private",
    headers: dict[str, str] | None = None,
    *,
    tenant_id: str | None = None,
    app_state: object | None = None,
) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()],
        "app": SimpleNamespace(state=app_state or SimpleNamespace()),
    }
    request = Request(scope)
    request.state.tenant_id = tenant_id
    request.state.principal = None
    return request


async def _call_next(request: Request) -> Response:
    return JSONResponse(
        {
            "ok": True,
            "principal": getattr(request.state, "principal", None) is not None,
            "tenant_id": getattr(request.state, "tenant_id", None),
        }
    )


class _FakeSessionScope:
    def __init__(self, session: object) -> None:
        self._session = session

    def __enter__(self) -> object:
        return self._session

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class _FakeDatabaseRuntime:
    def __init__(self, session: object) -> None:
        self._session = session

    def session_scope(self) -> _FakeSessionScope:
        return _FakeSessionScope(self._session)

    def tenant_session_context(self, tenant_id: str) -> _FakeSessionScope:
        assert tenant_id == "tenant-a"
        return _FakeSessionScope(self._session)


class _Principal:
    def __init__(self, tenant_id: str) -> None:
        self.tenant_id = tenant_id


def test_private_path_without_auth_returns_401() -> None:
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request()

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 401
    assert b"missing authentication credentials" in response.body


def test_public_path_bypasses_auth() -> None:
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(path="/health")

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 200


def test_api_key_missing_tenant_returns_400() -> None:
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(headers={"X-Api-Key": "kid.secret"})

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 400
    assert b"X-Tenant-Id header required" in response.body


def test_malformed_api_key_returns_401() -> None:
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"X-Api-Key": "malformed"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(database_runtime=_FakeDatabaseRuntime(object())),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 401
    assert b"malformed api key" in response.body


def test_invalid_api_key_returns_401(monkeypatch) -> None:
    class _FakeApiKeyService:
        def __init__(self, session: object) -> None:
            self.session = session

        def authenticate_machine(self, tenant_id: str, key_id: str, plaintext: str):
            return None

    monkeypatch.setattr("backend.middleware.auth_context.ApiKeyService", _FakeApiKeyService)

    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"X-Api-Key": "kid.secret"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(database_runtime=_FakeDatabaseRuntime(object())),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 401
    assert b"invalid or revoked api key" in response.body


def test_valid_api_key_sets_principal(monkeypatch) -> None:
    class _FakeApiKeyService:
        def __init__(self, session: object) -> None:
            self.session = session

        def authenticate_machine(self, tenant_id: str, key_id: str, plaintext: str):
            return _Principal("tenant-a")

    monkeypatch.setattr("backend.middleware.auth_context.ApiKeyService", _FakeApiKeyService)

    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"X-Api-Key": "kid.secret"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(database_runtime=_FakeDatabaseRuntime(object())),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 200
    assert request.state.principal is not None


def test_cross_tenant_api_key_returns_403(monkeypatch) -> None:
    class _FakeApiKeyService:
        def __init__(self, session: object) -> None:
            self.session = session

        def authenticate_machine(self, tenant_id: str, key_id: str, plaintext: str):
            return _Principal("tenant-b")

    monkeypatch.setattr("backend.middleware.auth_context.ApiKeyService", _FakeApiKeyService)

    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"X-Api-Key": "kid.secret"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(database_runtime=_FakeDatabaseRuntime(object())),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 403


def test_invalid_bearer_returns_401(monkeypatch) -> None:
    class _FakeOidcAuthenticator:
        def __init__(self, **kwargs) -> None:
            pass

        def validate_bearer_token(self, token: str):
            raise JwtValidationError("bad token")

    monkeypatch.setattr("backend.middleware.auth_context.OidcAuthenticator", _FakeOidcAuthenticator)

    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"Authorization": "Bearer bad-token"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(
            settings=SimpleNamespace(
                oidc_jwks_uri="https://example.test/jwks",
                oidc_issuer="https://example.test/issuer",
                oidc_audience="ajenda-api",
            )
        ),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 401
    assert b"invalid bearer token" in response.body


def test_valid_bearer_sets_principal(monkeypatch) -> None:
    class _FakeOidcAuthenticator:
        def __init__(self, **kwargs) -> None:
            pass

        def validate_bearer_token(self, token: str):
            return SimpleNamespace(principal=_Principal("tenant-a"))

    monkeypatch.setattr("backend.middleware.auth_context.OidcAuthenticator", _FakeOidcAuthenticator)

    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"Authorization": "Bearer good-token"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(
            settings=SimpleNamespace(
                oidc_jwks_uri="https://example.test/jwks",
                oidc_issuer="https://example.test/issuer",
                oidc_audience="ajenda-api",
            )
        ),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 200
    assert request.state.principal is not None


def test_api_key_value_error_returns_401(monkeypatch) -> None:
    class _FakeApiKeyService:
        def __init__(self, session: object) -> None:
            self.session = session

        def authenticate_machine(self, tenant_id: str, key_id: str, plaintext: str):
            raise ValueError("bad key")

    monkeypatch.setattr("backend.middleware.auth_context.ApiKeyService", _FakeApiKeyService)

    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"X-Api-Key": "kid.secret"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(database_runtime=_FakeDatabaseRuntime(object())),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 401
    assert b"invalid or revoked api key" in response.body


def test_cross_tenant_bearer_returns_403(monkeypatch) -> None:
    class _FakeOidcAuthenticator:
        def __init__(self, **kwargs) -> None:
            pass

        def validate_bearer_token(self, token: str):
            return SimpleNamespace(principal=_Principal("tenant-b"))

    monkeypatch.setattr("backend.middleware.auth_context.OidcAuthenticator", _FakeOidcAuthenticator)

    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"Authorization": "Bearer good-token"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(
            settings=SimpleNamespace(
                oidc_jwks_uri="https://example.test/jwks",
                oidc_issuer="https://example.test/issuer",
                oidc_audience="ajenda-api",
            )
        ),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 403
    assert b"CROSS_TENANT_REJECTED" in response.body


def test_valid_bearer_without_request_tenant_skips_cross_tenant_check(monkeypatch) -> None:
    class _FakeOidcAuthenticator:
        def __init__(self, **kwargs) -> None:
            pass

        def validate_bearer_token(self, token: str):
            return SimpleNamespace(principal=_Principal("tenant-a"))

    monkeypatch.setattr("backend.middleware.auth_context.OidcAuthenticator", _FakeOidcAuthenticator)

    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"Authorization": "Bearer good-token"},
        tenant_id=None,
        app_state=SimpleNamespace(
            settings=SimpleNamespace(
                oidc_jwks_uri="https://example.test/jwks",
                oidc_issuer="https://example.test/issuer",
                oidc_audience="ajenda-api",
            )
        ),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 200
    assert request.state.principal is not None


def test_check_cross_tenant_skips_when_principal_tenant_missing() -> None:
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(tenant_id="tenant-a")

    response = middleware._check_cross_tenant(request, principal_tenant_id=None)

    assert response is None


def test_dispatch_unexpected_error_returns_500(monkeypatch) -> None:
    class _ExplodingOidcAuthenticator:
        def __init__(self, **kwargs) -> None:
            pass

        def validate_bearer_token(self, token: str):
            raise RuntimeError("boom")

    monkeypatch.setattr("backend.middleware.auth_context.OidcAuthenticator", _ExplodingOidcAuthenticator)

    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"Authorization": "Bearer trigger-500"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(
            settings=SimpleNamespace(
                oidc_jwks_uri="https://example.test/jwks",
                oidc_issuer="https://example.test/issuer",
                oidc_audience="ajenda-api",
            )
        ),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 500
    assert b"internal authentication error" in response.body


def test_stripe_webhook_path_bypasses_auth() -> None:
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(path="/v1/billing/webhook/stripe", tenant_id=None)

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 200
    assert request.state.principal is None


def test_billing_checkout_still_requires_auth() -> None:
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        path="/v1/billing/checkout",
        tenant_id=str(uuid.uuid4()),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 401
    assert b"missing authentication credentials" in response.body


def test_recovery_path_no_longer_bypasses_auth() -> None:
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(path="/v1/operations/recovery", tenant_id="tenant-a")

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 401
    assert b"missing authentication credentials" in response.body


def test_bearer_auth_reuses_app_state_oidc_authenticator() -> None:
    class _ReusableOidcAuthenticator:
        def __init__(self) -> None:
            self.calls = 0

        def validate_bearer_token(self, token: str):
            self.calls += 1
            return SimpleNamespace(principal=_Principal("tenant-a"))

    reusable = _ReusableOidcAuthenticator()
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    request = _request(
        headers={"Authorization": "Bearer good-token"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(oidc_authenticator=reusable),
    )

    response = asyncio.run(middleware.dispatch(request, _call_next))

    assert response.status_code == 200
    assert reusable.calls == 1


def test_api_key_uses_only_scoped_session_before_authentication(monkeypatch) -> None:
    from contextlib import contextmanager

    calls = []
    session = object()
    request = _request(headers={"X-Api-Key": "kid.secret"}, tenant_id="tenant-a")

    class Runtime:
        @contextmanager
        def tenant_session_context(self, tenant_id):
            assert tenant_id == "tenant-a"
            assert request.state.principal is None
            calls.append("scope")
            yield session
            assert request.state.principal is None
            calls.append("commit")

    class Service:
        def __init__(self, session):
            assert session is scoped_session
            assert calls == ["scope"]

        def authenticate_machine(self, **kwargs):
            assert kwargs == {"tenant_id": "tenant-a", "key_id": "kid", "plaintext": "secret"}
            assert request.state.principal is None
            calls.append("authenticate")
            return _Principal("tenant-a")

    scoped_session = session
    request.app.state.database_runtime = Runtime()
    monkeypatch.setattr("backend.middleware.auth_context.ApiKeyService", Service)
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    response = asyncio.run(middleware.dispatch(request, _call_next))
    assert response.status_code == 200
    assert calls == ["scope", "authenticate", "commit"]
    assert request.state.principal.tenant_id == "tenant-a"


def test_api_key_scope_failure_does_not_authenticate_or_fallback(monkeypatch) -> None:
    from contextlib import contextmanager

    calls = []

    class Runtime:
        @contextmanager
        def tenant_session_context(self, tenant_id):
            calls.append("scope")
            raise RuntimeError("tenant scope unavailable")
            yield  # pragma: no cover

        def session_scope(self):
            calls.append("fallback")
            raise AssertionError("unscoped fallback must not be used")

    def forbidden_service(**kwargs):
        calls.append("lookup")
        raise AssertionError("credential lookup must not run")

    monkeypatch.setattr("backend.middleware.auth_context.ApiKeyService", forbidden_service)
    request = _request(
        headers={"X-Api-Key": "kid.secret"},
        tenant_id="tenant-a",
        app_state=SimpleNamespace(database_runtime=Runtime()),
    )
    middleware = AuthContextMiddleware(app=lambda scope, receive, send: None)
    response = asyncio.run(middleware.dispatch(request, _call_next))
    assert response.status_code == 500
    assert request.state.principal is None
    assert calls == ["scope"]
