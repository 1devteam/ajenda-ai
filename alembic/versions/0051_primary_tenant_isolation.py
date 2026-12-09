"""Remove legacy primary database RLS bypass and protect audit records."""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0051_primary_tenant_isolation"
down_revision = "0050_runtime_queue_dispatches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Enforce primary tenant isolation transactionally."""
    conn = op.get_bind()

    # Migration-owner-only access within this transaction.
    # Application roles remain subject to tenant RLS.
    for table in ("execution_tasks", "worker_leases"):
        conn.execute(
            sa.text(f"LOCK TABLE public.{table} IN ACCESS EXCLUSIVE MODE")
        )
        conn.execute(
            sa.text(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
        )

    # Fail rather than accept RLS-filtered integrity measurements.
    conn.execute(sa.text("SET LOCAL row_security = off"))

    for table in ("execution_tasks", "worker_leases"):
        orphan_count = conn.execute(
            sa.text(
                f"""
                SELECT count(*)
                FROM public.{table} AS record
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM public.tenants AS tenant
                    WHERE tenant.id::text = record.tenant_id::text
                )
                """
            )
        ).scalar_one()

        if orphan_count:
            raise RuntimeError(
                f"Tenant isolation migration blocked: "
                f"{table} contains {orphan_count} orphaned records"
            )

    for table in ("execution_tasks", "worker_leases"):
        conn.execute(
            sa.text(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        )

    conn.execute(
        sa.text(
            """
            DO $$
            DECLARE
                protected_table record;
            BEGIN
                FOR protected_table IN
                    SELECT schemaname, tablename
                    FROM pg_catalog.pg_policies
                    WHERE schemaname = 'public'
                      AND policyname = 'admin_bypass'
                LOOP
                    EXECUTE format(
                        'DROP POLICY admin_bypass ON %I.%I',
                        protected_table.schemaname,
                        protected_table.tablename
                    );
                END LOOP;
            END
            $$;
            """
        )
    )

    conn.execute(
        sa.text(
            "REVOKE ALL PRIVILEGES ON ALL TABLES "
            "IN SCHEMA public FROM ajenda_admin"
        )
    )
    conn.execute(
        sa.text(
            "REVOKE ALL PRIVILEGES ON ALL SEQUENCES "
            "IN SCHEMA public FROM ajenda_admin"
        )
    )
    conn.execute(
        sa.text(
            "REVOKE ALL PRIVILEGES ON SCHEMA public "
            "FROM ajenda_admin"
        )
    )

    conn.execute(
        sa.text(
            """
            CREATE POLICY tenant_audit_event_isolation
            ON public.audit_events
            AS PERMISSIVE
            FOR ALL
            TO PUBLIC
            USING (
                tenant_id::text =
                current_setting('app.current_tenant_id', true)
            )
            WITH CHECK (
                tenant_id::text =
                current_setting('app.current_tenant_id', true)
            )
            """
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE public.audit_events "
            "ENABLE ROW LEVEL SECURITY"
        )
    )
    conn.execute(
        sa.text(
            "ALTER TABLE public.audit_events "
            "FORCE ROW LEVEL SECURITY"
        )
    )

    conn.execute(sa.text("SET LOCAL row_security = on"))


def downgrade() -> None:
    """Prevent implicit restoration of insecure database authority."""
    raise RuntimeError(
        "Primary tenant isolation cannot be downgraded automatically. "
        "Use an explicitly reviewed database recovery procedure."
    )
