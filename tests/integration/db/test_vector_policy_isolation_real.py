"""Qualify vector provisioning and RLS using an isolated PostgreSQL schema."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError

from backend.db.vector_schema import assert_vector_schema_ready, ensure_vector_schema
from backend.domain.ephemeral_memory_chunk import EphemeralMemoryChunk

pytestmark = pytest.mark.integration


def test_vector_provisioning_replaces_legacy_bypass_and_denies_cross_tenant_access(
    pg_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise the real policy, not merely its catalog name or mocked SQL."""
    monkeypatch.setenv("AJENDA_MIGRATION_CONTEXT", "1")
    suffix = uuid.uuid4().hex
    schema = f"vector_proof_{suffix}"
    role = f"vector_probe_{suffix}"
    admin = create_engine(pg_url)
    vector = create_engine(pg_url, connect_args={"options": f"-c search_path={schema}"})
    table = EphemeralMemoryChunk.__table__
    try:
        with admin.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
        ensure_vector_schema(vector)
        # Reproduce an existing vector deployment with the legacy permissive
        # bypass and an incorrect canonical policy. Both must be reconciled.
        with vector.begin() as conn:
            conn.execute(text("CREATE POLICY admin_bypass ON ephemeral_memory_chunks USING (true)"))
            conn.execute(
                text(
                    "ALTER POLICY ephemeral_memory_chunk_isolation ON ephemeral_memory_chunks "
                    "USING (true) WITH CHECK (true)"
                )
            )
        with pytest.raises(RuntimeError, match="tenant isolation not provisioned"):
            assert_vector_schema_ready(vector)
        # A canonical policy with the wrong expression must fail even when
        # no additional bypass policy exists.
        with vector.begin() as conn:
            conn.execute(text("DROP POLICY admin_bypass ON ephemeral_memory_chunks"))
        with pytest.raises(RuntimeError, match="tenant isolation not provisioned"):
            assert_vector_schema_ready(vector)
        ensure_vector_schema(vector)
        ensure_vector_schema(vector)  # repeat provisioning safely
        assert_vector_schema_ready(vector)
        with vector.connect() as conn:
            tx = conn.begin()
            try:
                # A temporary role and all seeded rows are rolled back. SET
                # ROLE tests effective permissions, not login configuration.
                conn.execute(text(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT"))
                conn.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
                conn.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ephemeral_memory_chunks TO {role}"))
                conn.execute(
                    table.insert(),
                    [
                        {"id": "row-a", "tenant_id": "tenant-a", "content": "A"},
                        {"id": "row-b", "tenant_id": "tenant-b", "content": "B"},
                    ],
                )
                conn.execute(text(f"SET LOCAL ROLE {role}"))
                assert conn.execute(select(table.c.id)).scalars().all() == []
                conn.execute(text("SELECT set_config('app.current_tenant_id', 'tenant-a', true)"))
                assert conn.execute(select(table.c.id)).scalars().all() == ["row-a"]
                assert conn.execute(table.update().where(table.c.id == "row-b").values(content="denied")).rowcount == 0
                assert conn.execute(table.delete().where(table.c.id == "row-b")).rowcount == 0
                with pytest.raises(DBAPIError) as rejected:
                    with conn.begin_nested():
                        conn.execute(table.insert().values(id="wrong", tenant_id="tenant-b", content="denied"))
                assert getattr(rejected.value.orig, "sqlstate", None) == "42501"
                conn.execute(table.insert().values(id="allowed", tenant_id="tenant-a", content="allowed"))
                conn.execute(text("SELECT set_config('app.current_tenant_id', 'tenant-b', true)"))
                assert conn.execute(select(table.c.id)).scalars().all() == ["row-b"]
            finally:
                tx.rollback()
    finally:
        vector.dispose()
        try:
            with admin.begin() as conn:
                conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        finally:
            admin.dispose()
