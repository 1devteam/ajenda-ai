"""Real PostgreSQL evidence for the isolated 0050 durable queue migration."""

from __future__ import annotations

import pytest
from alembic.config import Config
from sqlalchemy import inspect, text

from alembic import command

pytestmark = pytest.mark.integration


def test_outbox_schema_migration_and_rollback(pg_engine, pg_url: str) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", pg_url)
    assert inspect(pg_engine).has_table("runtime_queue_dispatches")
    try:
        with pg_engine.connect() as connection:
            settings = connection.execute(
                text(
                    "SELECT relrowsecurity, relforcerowsecurity "
                    "FROM pg_class WHERE oid='runtime_queue_dispatches'::regclass"
                )
            ).one()
            policies = set(
                connection.execute(
                    text(
                        "SELECT policyname FROM pg_policies WHERE "
                        "schemaname=current_schema() AND tablename='runtime_queue_dispatches'"
                    )
                ).scalars()
            )
            columns = {column["name"] for column in inspect(connection).get_columns("runtime_queue_dispatches")}
        assert settings == (True, True)
        with pg_engine.connect() as connection:
            assert (
                connection.scalar(
                    text(
                        "SELECT has_table_privilege('ajenda_admin', "
                        "'runtime_queue_dispatches', 'SELECT,INSERT,UPDATE,DELETE')"
                    )
                )
                is True
            )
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
        assert inspect(pg_engine).has_table("runtime_queue_dispatches") is False
    finally:
        command.upgrade(config, "head")
    assert inspect(pg_engine).has_table("runtime_queue_dispatches") is True
