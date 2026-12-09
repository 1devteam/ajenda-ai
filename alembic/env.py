from __future__ import annotations

import os
from logging.config import fileConfig

from sqlalchemy import create_engine, engine_from_config, pool

from alembic import context
from backend.app.config import Settings
from backend.db.base import Base
from backend.db.session import assert_connected_database_role
from backend.domain import (  # noqa: F401
    AssuranceSnapshot,
    AuditEvent,
    BusinessProfile,
    BusinessProfileSuggestion,
    Capability,
    CapabilityAdapter,
    EvidenceRecord,
    ExecutionBranch,
    ExecutionTask,
    GovernanceEvent,
    KnowledgeArtifactRecord,
    KnowledgeQualificationRecord,
    LineageRecord,
    MemberOnboardingPreference,
    Mission,
    OutcomeReview,
    ProviderRuntimeCredential,
    RetrievalContract,
    RuntimeQueueDispatch,
    TenantOnboardingState,
    UserWorkforceAgent,
    WorkerLease,
    WorkforceFleet,
)
from backend.domain.email_send_idempotency import EmailSendIdempotencyReceipt  # noqa: F401
from backend.domain.http_idempotency import HttpIdempotencyReceipt  # noqa: F401
from backend.domain.webhook_delivery import WebhookDelivery  # noqa: F401
from backend.domain.webhook_endpoint import WebhookEndpoint  # noqa: F401

config = context.config

database_url = os.getenv("AJENDA_DATABASE_URL") or config.get_main_option("sqlalchemy.url")
if not database_url:
    raise RuntimeError("AJENDA_DATABASE_URL or sqlalchemy.url must be set for Alembic migrations")

expected_role = Settings().required_database_role("migrator", database_url)

pg_options = os.getenv("AJENDA_PG_OPTIONS")
if pg_options is None and "%" not in database_url:
    config.set_main_option("sqlalchemy.url", database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    if expected_role is not None:
        raise RuntimeError("Restricted migration requires connected role verification")
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    if pg_options is not None or "%" in database_url:
        connect_args = {"options": pg_options} if pg_options else {}
        connectable = create_engine(database_url, poolclass=pool.NullPool, connect_args=connect_args)
    else:
        connectable = engine_from_config(
            config.get_section(config.config_ini_section, {}),
            prefix="sqlalchemy.",
            poolclass=pool.NullPool,
        )

    with connectable.connect() as connection:
        if expected_role is not None:
            # Verification opens an implicit SQLAlchemy transaction. End it
            # before Alembic takes ownership of the migration transaction.
            assert_connected_database_role(connection, expected_role, migration=True)
            connection.rollback()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


# Alembic may run in-process (e.g. integration fixtures). The migration
# marker must not leak into subsequent application work in that process.
previous_migration_context = os.environ.get("AJENDA_MIGRATION_CONTEXT")
os.environ["AJENDA_MIGRATION_CONTEXT"] = "1"
try:
    if context.is_offline_mode():
        run_migrations_offline()
    else:
        run_migrations_online()
finally:
    if previous_migration_context is None:
        os.environ.pop("AJENDA_MIGRATION_CONTEXT", None)
    else:
        os.environ["AJENDA_MIGRATION_CONTEXT"] = previous_migration_context
