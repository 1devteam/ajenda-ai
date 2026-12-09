from __future__ import annotations

import logging
from typing import cast

from sqlalchemy import Table, inspect, text
from sqlalchemy.engine import Engine

from backend.db.vector_base import VectorBase
from backend.domain.ephemeral_memory_chunk import EphemeralMemoryChunk

logger = logging.getLogger("ajenda.vector_schema")


def ensure_vector_schema(engine: Engine) -> None:
    """Create vector-plane tables and tenant RLS policies if missing."""
    inspector = inspect(engine)
    if not inspector.has_table("ephemeral_memory_chunks"):
        VectorBase.metadata.create_all(
            bind=engine,
            tables=[cast(Table, EphemeralMemoryChunk.__table__)],
        )

    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE ephemeral_memory_chunks ENABLE ROW LEVEL SECURITY"))
        connection.execute(text("ALTER TABLE ephemeral_memory_chunks FORCE ROW LEVEL SECURITY"))
        # Replace the known legacy policies atomically. Unknown policies are
        # not silently deleted: their owner must reconcile them before cutover.
        unexpected = connection.execute(text("""
            SELECT polname FROM pg_catalog.pg_policy
            WHERE polrelid = pg_catalog.to_regclass('ephemeral_memory_chunks')
              AND polname NOT IN ('ephemeral_memory_chunk_isolation', 'admin_bypass')
        """)).scalars().all()
        if unexpected:
            raise RuntimeError("Unexpected vector RLS policies; reconcile before provisioning")
        connection.execute(text("DROP POLICY IF EXISTS admin_bypass ON ephemeral_memory_chunks"))
        connection.execute(text("DROP POLICY IF EXISTS ephemeral_memory_chunk_isolation ON ephemeral_memory_chunks"))
        connection.execute(text("""
            CREATE POLICY ephemeral_memory_chunk_isolation ON ephemeral_memory_chunks
                AS PERMISSIVE FOR ALL TO PUBLIC
                USING (tenant_id = current_setting('app.current_tenant_id', true))
                WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true))
        """))
    logger.info("vector_schema_ready")


def assert_vector_schema_ready(engine: Engine) -> None:
    """Validate the provisioned vector relation without issuing any DDL.

    This checks structural readiness, not runtime-role privilege isolation.
    The role migration and its real-database qualification own that boundary.
    """
    with engine.connect() as connection:
        # Resolve the same relation the unqualified ORM queries will use.
        ready = connection.execute(text("""
            SELECT c.relrowsecurity AND c.relforcerowsecurity AND EXISTS (
                SELECT 1 FROM pg_catalog.pg_policy AS p
                WHERE p.polrelid = c.oid
                  AND p.polname = 'ephemeral_memory_chunk_isolation'
                  AND p.polcmd = '*'
                  AND p.polpermissive
                  AND p.polroles = ARRAY[0::oid]
                  AND p.polqual IS NOT NULL AND p.polwithcheck IS NOT NULL
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_policy AS other
                WHERE other.polrelid = c.oid
                  AND other.polname <> 'ephemeral_memory_chunk_isolation'
            )
            FROM pg_catalog.pg_class AS c
            WHERE c.oid = pg_catalog.to_regclass('ephemeral_memory_chunks')
              AND c.relkind = 'r'
        """)).scalar_one_or_none()
        if ready is not True:
            raise RuntimeError("Vector schema missing or tenant isolation not provisioned; run migrations")
        # Check the mapped column shape and SELECT privilege without reading rows.
        connection.execute(EphemeralMemoryChunk.__table__.select().limit(0))
