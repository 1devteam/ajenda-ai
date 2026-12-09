"""Transaction-bound table-owner authority for database migrations."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from sqlalchemy.engine import Connection

_ALLOWED_TABLES = frozenset(
    {
        "api_key_records",
        "missions",
        "mission_plans",
        "provider_runtime_credentials",
        "knowledge_change_proposals",
        "business_profile_suggestions",
        "execution_tasks",
        "worker_leases",
    }
)


@contextmanager
def migration_owner_access(
    connection: Connection,
    *tables: str,
) -> Iterator[None]:
    """Temporarily relax FORCE RLS for explicitly permitted tables.

    The caller must own the migration transaction. On failure,
    the caller must roll back that transaction.
    """

    if not connection.in_transaction():
        raise RuntimeError("Migration authority requires an active transaction")

    if not tables or not set(tables).issubset(_ALLOWED_TABLES):
        raise ValueError("Unexpected migration authority table")

    original_setting = connection.execute(sa.text("SHOW row_security")).scalar_one()

    original_states: dict[str, bool] = {}

    for table in sorted(set(tables)):
        connection.execute(sa.text(f"LOCK TABLE public.{table} IN ACCESS EXCLUSIVE MODE"))

        state = connection.execute(
            sa.text(
                """
                SELECT
                    c.relrowsecurity,
                    c.relforcerowsecurity,
                    c.relowner = r.oid OR r.rolsuper
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n
                    ON n.oid = c.relnamespace
                JOIN pg_catalog.pg_roles r
                    ON r.rolname = current_user
                WHERE n.nspname = 'public'
                  AND c.relname = :table
                  AND c.relkind IN ('r', 'p')
                """
            ),
            {"table": table},
        ).one()

        enabled, forced, authorized = state

        if not authorized:
            raise RuntimeError(f"Migration process lacks ownership of {table}")

        original_states[table] = forced

        if enabled and forced:
            connection.execute(sa.text(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY"))

    connection.execute(sa.text("SET LOCAL row_security = off"))

    # Exceptions propagate to Alembic, which owns the rollback.
    yield

    for table, forced in original_states.items():
        clause = "FORCE" if forced else "NO FORCE"

        connection.execute(sa.text(f"ALTER TABLE public.{table} {clause} ROW LEVEL SECURITY"))

    connection.execute(
        sa.text("SELECT set_config('row_security', :value, true)"),
        {"value": original_setting},
    )
