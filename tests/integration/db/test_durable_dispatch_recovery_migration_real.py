"""Real PostgreSQL evidence for historical queue and forward-only security migrations."""

from __future__ import annotations

import pytest
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from alembic import command
from backend.db.session import assert_primary_schema_revision

pytestmark = pytest.mark.integration


def test_outbox_schema_migration_and_rollback(isolated_migration_db: tuple[Config, Engine]) -> None:
    config, engine = isolated_migration_db
    command.upgrade(config, "0050_runtime_queue_dispatches")
    assert inspect(engine).has_table("runtime_queue_dispatches")
    with engine.connect() as connection:
        settings = connection.execute(
            text(
                "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid='runtime_queue_dispatches'::regclass"
            )
        ).one()
        policies = set(
            connection.execute(
                text(
                    "SELECT policyname FROM pg_policies "
                    "WHERE schemaname=current_schema() AND tablename='runtime_queue_dispatches'"
                )
            ).scalars()
        )
        columns = {column["name"] for column in inspect(connection).get_columns("runtime_queue_dispatches")}
        assert (
            connection.scalar(
                text(
                    "SELECT has_table_privilege('ajenda_admin', "
                    "'runtime_queue_dispatches', 'SELECT,INSERT,UPDATE,DELETE')"
                )
            )
            is True
        )
    assert settings == (True, True)
    assert policies == {"tenant_runtime_queue_dispatch_isolation", "admin_bypass"}
    assert {
        "tenant_id",
        "task_id",
        "mission_id",
        "payload_json",
        "status",
        "attempt_count",
        "next_attempt_at",
    } <= columns

    command.downgrade(config, "0049_continuous_assurance")
    assert not inspect(engine).has_table("runtime_queue_dispatches")
    command.upgrade(config, "0050_runtime_queue_dispatches")
    assert inspect(engine).has_table("runtime_queue_dispatches")


def _security_snapshot(engine: Engine) -> tuple[tuple[object, ...], ...]:
    """Compare persisted revision, policies, RLS flags and ACLs across refused downgrade."""
    queries = (
        "SELECT version_num FROM public.alembic_version ORDER BY version_num",
        "SELECT schemaname, tablename, policyname, permissive, roles::text, cmd, qual, with_check "
        "FROM pg_policies WHERE schemaname='public' ORDER BY tablename, policyname",
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, c.relacl::text "
        "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
        "WHERE n.nspname='public' AND c.relkind IN ('r','p','S') ORDER BY c.relname",
        "SELECT nspacl::text FROM pg_namespace WHERE nspname='public'",
    )
    with engine.connect() as conn:
        return tuple(tuple(tuple(row) for row in conn.execute(text(query))) for query in queries)


def test_reversible_history_and_forward_only_security(isolated_migration_db: tuple[Config, Engine]) -> None:
    config, engine = isolated_migration_db
    # Exercise the original reversible history on a fresh disposable database.
    command.upgrade(config, "0050_runtime_queue_dispatches")
    command.downgrade(config, "base")
    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_heads() == ()
    command.upgrade(config, "0051_primary_tenant_isolation")
    before = _security_snapshot(engine)
    with pytest.raises(RuntimeError, match="Primary tenant isolation cannot be downgraded automatically"):
        command.downgrade(config, "0050_runtime_queue_dispatches")
    assert _security_snapshot(engine) == before

    command.upgrade(config, "0052_stripe_receipt_isolation")
    before = _security_snapshot(engine)
    with pytest.raises(RuntimeError, match="Stripe receipt isolation cannot be downgraded automatically"):
        command.downgrade(config, "0051_primary_tenant_isolation")
    assert _security_snapshot(engine) == before
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert_primary_schema_revision(connection)
        assert (
            connection.scalar(
                text("SELECT count(*) FROM pg_policies WHERE schemaname='public' AND policyname='admin_bypass'")
            )
            == 0
        )
    before = _security_snapshot(engine)
    command.upgrade(config, "head")
    assert _security_snapshot(engine) == before
