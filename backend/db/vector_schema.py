from __future__ import annotations

import logging
import os
from typing import cast

from sqlalchemy import Table, inspect, text
from sqlalchemy.engine import Engine

from backend.db.vector_base import VectorBase
from backend.domain.ephemeral_memory_chunk import EphemeralMemoryChunk

logger = logging.getLogger("ajenda.vector_schema")


def ensure_vector_schema(engine: Engine) -> None:
    """Provision vector isolation atomically in the migration entry point.

    The process marker prevents accidental runtime DDL. PostgreSQL ownership
    is checked independently; the marker itself grants no database privileges.
    """
    if os.getenv("AJENDA_MIGRATION_CONTEXT") != "1":
        raise RuntimeError("Vector provisioning requires migration context")
    with engine.begin() as connection:
        inspector = inspect(connection)
        if not inspector.has_table("ephemeral_memory_chunks"):
            VectorBase.metadata.create_all(
                bind=connection,
                tables=[cast(Table, EphemeralMemoryChunk.__table__)],
            )
        owner_matches = connection.execute(
            text("""
            SELECT c.relowner = r.oid
            FROM pg_catalog.pg_class AS c
            JOIN pg_catalog.pg_roles AS r ON r.rolname = current_user
            WHERE c.oid = pg_catalog.to_regclass('ephemeral_memory_chunks')
              AND c.relkind = 'r'
        """)
        ).scalar_one_or_none()
        if owner_matches is not True:
            raise RuntimeError("Vector provisioning requires the relation owner")
        connection.execute(text("ALTER TABLE ephemeral_memory_chunks ENABLE ROW LEVEL SECURITY"))
        connection.execute(text("ALTER TABLE ephemeral_memory_chunks FORCE ROW LEVEL SECURITY"))
        # Replace the known legacy policies atomically. Unknown policies are
        # not silently deleted: their owner must reconcile them before cutover.
        unexpected = (
            connection.execute(
                text("""
            SELECT polname FROM pg_catalog.pg_policy
            WHERE polrelid = pg_catalog.to_regclass('ephemeral_memory_chunks')
              AND polname NOT IN ('ephemeral_memory_chunk_isolation', 'admin_bypass')
        """)
            )
            .scalars()
            .all()
        )
        if unexpected:
            raise RuntimeError("Unexpected vector RLS policies; reconcile before provisioning")
        connection.execute(text("DROP POLICY IF EXISTS admin_bypass ON ephemeral_memory_chunks"))
        connection.execute(text("DROP POLICY IF EXISTS ephemeral_memory_chunk_isolation ON ephemeral_memory_chunks"))
        connection.execute(
            text("""
            CREATE POLICY ephemeral_memory_chunk_isolation ON ephemeral_memory_chunks
                AS PERMISSIVE FOR ALL TO PUBLIC
                USING (tenant_id = current_setting('app.current_tenant_id', true))
                WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true))
        """)
        )
    logger.info("vector_schema_ready")


def assert_vector_schema_ready(engine: Engine) -> None:
    """Validate the provisioned vector relation without issuing any DDL.

    This checks structural readiness and the exact tenant predicates, not runtime-role privilege isolation.
    The role migration and its real-database qualification own that boundary.
    """
    with engine.connect() as connection:
        # Resolve the same relation the unqualified ORM queries will use.
        ready = connection.execute(
            text("""
            SELECT c.relrowsecurity AND c.relforcerowsecurity AND EXISTS (
                SELECT 1 FROM pg_catalog.pg_policy AS p
                WHERE p.polrelid = c.oid
                  AND p.polname = 'ephemeral_memory_chunk_isolation'
                  AND p.polcmd = '*'
                  AND p.polpermissive
                  AND p.polroles = ARRAY[0::oid]
                  AND pg_catalog.pg_get_expr(p.polqual, p.polrelid) =
                    '((tenant_id)::text = current_setting(''app.current_tenant_id''::text, true))'
                  AND pg_catalog.pg_get_expr(p.polwithcheck, p.polrelid) =
                    '((tenant_id)::text = current_setting(''app.current_tenant_id''::text, true))'
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_policy AS other
                WHERE other.polrelid = c.oid
                  AND other.polname <> 'ephemeral_memory_chunk_isolation'
            )
            FROM pg_catalog.pg_class AS c
            WHERE c.oid = pg_catalog.to_regclass('ephemeral_memory_chunks')
              AND c.relkind = 'r'
        """)
        ).scalar_one_or_none()
        if ready is not True:
            raise RuntimeError("Vector schema missing or tenant isolation not provisioned; run migrations")
        # Check the mapped column shape and SELECT privilege without reading rows.
        connection.execute(EphemeralMemoryChunk.__table__.select().limit(0))
