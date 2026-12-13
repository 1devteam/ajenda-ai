from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import DatabaseProcess, Settings
from backend.db.tenant_session import bind_tenant_session


def assert_connected_database_role(connection: Connection, expected_role: str, *, migration: bool = False) -> None:
    """Check effective PostgreSQL authority, not merely the configured URL.

    Role memberships are forbidden even with NOINHERIT because SET ROLE can
    otherwise provide an alternate authority. Migration ownership is allowed
    only on the trusted migration path. Exact object ACLs and tenant policies
    remain the responsibility of the database provisioning/migration contract.
    """
    role_ok = connection.execute(
        text("""
        SELECT session_user = :expected_role AND current_user = :expected_role
            AND r.rolcanlogin AND NOT r.rolsuper AND NOT r.rolbypassrls
            AND NOT r.rolcreaterole AND NOT r.rolcreatedb AND NOT r.rolreplication
            AND NOT r.rolinherit
            AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member = r.oid)
        FROM pg_catalog.pg_roles r WHERE r.rolname = current_user
    """),
        {"expected_role": expected_role},
    ).scalar_one_or_none()
    if role_ok is not True:
        raise RuntimeError(f"Connected database role violates the {expected_role} authority contract")
    if migration:
        return
    persistent_ddl_denied = connection.execute(
        text("""
        SELECT NOT pg_catalog.has_database_privilege(current_database(), 'CREATE')
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_database d
                WHERE d.datname = current_database() AND d.datdba = r.oid
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_namespace n
                WHERE left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
                  AND (n.nspowner = r.oid OR pg_catalog.has_schema_privilege(n.oid, 'CREATE'))
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relowner = r.oid AND left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                WHERE p.proowner = r.oid AND left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
            )
            AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid = t.typnamespace
                WHERE t.typowner = r.oid AND left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'
            )
        FROM pg_catalog.pg_roles r WHERE r.rolname = current_user
    """)
    ).scalar_one_or_none()
    if persistent_ddl_denied is not True:
        raise RuntimeError(f"Connected database role {expected_role} owns objects or permits persistent DDL")


def assert_primary_schema_revision(connection: Connection) -> None:
    """Require exactly the migration head shipped with the application."""
    migration_dir = Path(__file__).resolve().parents[2] / "alembic"
    expected = ScriptDirectory(str(migration_dir)).get_heads()
    actual = connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
    if len(expected) != 1 or list(actual) != expected:
        raise RuntimeError("Primary database schema revision does not match the application migration head")


def validate_database_authority(engine: Engine, expected_role: str, *, primary: bool, migration: bool = False) -> None:
    """Verify the existing engine before it is handed to any runtime consumer."""
    try:
        with engine.connect() as connection:
            assert_connected_database_role(connection, expected_role, migration=migration)
            if primary and not migration:
                assert_primary_schema_revision(connection)
    except BaseException:
        engine.dispose()
        raise


class DatabaseRuntime:
    def __init__(self, settings: Settings, *, process: DatabaseProcess | None = None) -> None:
        expected_role = settings.required_database_role(process, settings.database_url)
        if process == "migrator":
            raise ValueError("DatabaseRuntime is reserved for application processes")
        engine_kwargs: dict[str, object] = {
            "future": True,
            "pool_pre_ping": True,
            "pool_size": settings.db_pool_size,
            "max_overflow": settings.db_max_overflow,
            "pool_timeout": settings.db_pool_timeout,
            "pool_recycle": settings.db_pool_recycle,
        }
        idle_timeout_ms = settings.db_idle_in_transaction_session_timeout_ms
        if idle_timeout_ms > 0:
            engine_kwargs["connect_args"] = {
                "options": f"-c idle_in_transaction_session_timeout={idle_timeout_ms}",
            }
        self._engine = create_engine(settings.database_url, **engine_kwargs)
        if expected_role is not None:
            validate_database_authority(self._engine, expected_role, primary=True)
        self._session_factory: sessionmaker[Session] = sessionmaker(
            bind=self._engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        )

    @property
    def session_factory(self) -> sessionmaker[Session]:
        return self._session_factory

    def session_scope(self) -> Generator[Session, None, None]:
        """Yield a transactional session without tenant context."""
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @contextmanager
    def session_context(self) -> Generator[Session, None, None]:
        yield from self.session_scope()

    def tenant_session_scope(self, tenant_id: str) -> Generator[Session, None, None]:
        """Yield a transactional session with tenant RLS context activated."""
        session = self._session_factory()
        try:
            bind_tenant_session(session, tenant_id)
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @contextmanager
    def tenant_session_context(self, tenant_id: str) -> Generator[Session, None, None]:
        yield from self.tenant_session_scope(tenant_id)

    def ping(self) -> bool:
        try:
            with self._engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    def dispose(self) -> None:
        if self._engine is not None:
            self._engine.dispose()
