"""OIDC audit persistence under a real, non-owner PostgreSQL login and forced RLS."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from backend.db.session import assert_connected_database_role
from backend.services.oidc_login_service import OidcLoginService
from tests.integration.auth.oidc_test_support import TEST_REDIRECT_URI, mock_oidc_metadata, pkce_pair
from tests.integration.auth.test_oidc_login_service_real import _settings, _verified_member

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("linked", [False, True])
def test_oidc_audit_uses_verified_member_tenant_under_restricted_login(pg_engine, pg_url, pending, linked) -> None:
    suffix = uuid.uuid4().hex
    role = f"oidc_proof_{suffix}"
    password = uuid.uuid4().hex
    email = f"oidc-{suffix}@example.com"
    subject = f"subject-{suffix}"
    policy = f"oidc_proof_{suffix}"
    with Session(pg_engine) as seed:
        tenant_id, _ = _verified_member(seed, email=email)
        seed.execute(
            text("UPDATE tenant_members SET status=:status, external_subject_id=:subject WHERE tenant_id=:tenant"),
            {
                "status": "pending_verification" if pending else "active",
                "subject": subject if linked else None,
                "tenant": tenant_id,
            },
        )
        seed.commit()
    runtime = create_engine(make_url(pg_url).set(username=role, password=password))
    with pg_engine.begin() as conn:
        original_rls = conn.execute(
            text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid='public.audit_events'::regclass")
        ).one()
        conn.execute(
            text(
                f"CREATE ROLE {role} LOGIN PASSWORD '{password}' "
                "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
            )
        )
        conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
        conn.execute(text(f"GRANT SELECT ON tenants TO {role}"))
        conn.execute(text(f"GRANT SELECT, UPDATE ON tenant_members TO {role}"))
        conn.execute(text(f"GRANT SELECT, INSERT, UPDATE ON oidc_login_intents, customer_auth_sessions TO {role}"))
        conn.execute(text(f"GRANT SELECT, INSERT ON signup_attempt_log, audit_events TO {role}"))
        conn.execute(text("ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY"))
        conn.execute(text("ALTER TABLE audit_events FORCE ROW LEVEL SECURITY"))
        conn.execute(
            text(
                f"CREATE POLICY {policy} ON audit_events TO {role} "
                "USING (tenant_id = current_setting('app.current_tenant_id', true)) "
                "WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true))"
            )
        )
    try:
        with runtime.connect() as conn:
            assert_connected_database_role(conn, role)
        with Session(runtime) as session:
            service = OidcLoginService(session, settings=_settings())
            verifier, challenge = pkce_pair()
            with patch(
                "backend.services.oidc_login_service.OidcDiscoveryClient.get_metadata",
                return_value=mock_oidc_metadata(),
            ):
                started = service.start_login(
                    redirect_uri=TEST_REDIRECT_URI, code_challenge=challenge, client_ip_hash=suffix
                )
            session.commit()
            assert session.execute(text("SELECT current_setting('app.current_tenant_id', true)")).scalar() in (None, "")
            with (
                patch.object(service, "_exchange_code", return_value={"id_token": "fixture-token"}),
                patch.object(
                    service,
                    "_id_token_validator",
                    return_value=SimpleNamespace(
                        validate=lambda *_a, **_k: SimpleNamespace(sub=subject, email=email, email_verified=True)
                    ),
                ),
            ):
                result = service.complete_login(
                    login_intent_id=started.login_intent_id,
                    code="fixture-code",
                    code_verifier=verifier,
                    redirect_uri=TEST_REDIRECT_URI,
                    client_ip_hash=suffix,
                )
            assert result.tenant_id == str(tenant_id)
            assert session.execute(text("SELECT current_setting('app.current_tenant_id')")).scalar() == str(tenant_id)
            session.commit()
        # A new restricted connection has no tenant scope and cannot see the audit.
        with runtime.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM audit_events")).scalar_one() == 0
            conn.execute(text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(tenant_id)})
            assert (
                conn.execute(text("SELECT count(*) FROM audit_events WHERE action='customer_oidc_login'")).scalar_one()
                == 1
            )
            conn.execute(
                text("SELECT set_config('app.current_tenant_id', :tenant, true)"), {"tenant": str(uuid.uuid4())}
            )
            assert conn.execute(text("SELECT count(*) FROM audit_events")).scalar_one() == 0
        with pg_engine.connect() as conn:
            assert (
                conn.execute(
                    text("SELECT count(*) FROM customer_auth_sessions WHERE tenant_id=:tenant"), {"tenant": tenant_id}
                ).scalar_one()
                == 1
            )
    finally:
        runtime.dispose()
        with pg_engine.begin() as conn:
            conn.execute(text(f"DROP POLICY {policy} ON audit_events"))
            if not original_rls.relforcerowsecurity:
                conn.execute(text("ALTER TABLE audit_events NO FORCE ROW LEVEL SECURITY"))
            if not original_rls.relrowsecurity:
                conn.execute(text("ALTER TABLE audit_events DISABLE ROW LEVEL SECURITY"))
            conn.execute(text(f"DROP OWNED BY {role}"))
            conn.execute(text(f"DROP ROLE {role}"))
