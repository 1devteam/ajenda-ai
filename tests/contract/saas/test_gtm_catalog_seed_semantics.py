from __future__ import annotations

import pytest
from alembic.config import Config
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from alembic import command as alembic_command
from backend.api.routes.capability import _capability_to_read
from backend.api.routes.capability_adapter import _adapter_to_read
from backend.domain.capability import Capability
from backend.domain.capability_adapter import CapabilityAdapter
from backend.repositories.capability_adapter_repository import CapabilityAdapterRepository
from backend.repositories.capability_repository import CapabilityRepository

GTM_CAPABILITY_NAME = "gtm_outbound_email"
GTM_ADAPTER_NAME = "gtm_outbound_email_adapter"
GTM_VERSION = "1.0.0"


def _seed_policy_names(session: Session) -> set[str]:
    return set(
        session.execute(
            text(
                """
                SELECT policyname
                FROM pg_policies
                WHERE schemaname = current_schema()
                  AND tablename IN ('capabilities', 'capability_adapters')
                  AND policyname IN (
                      'seed_global_gtm_capabilities_policy',
                      'seed_global_gtm_capability_adapters_policy'
                  )
                """
            )
        ).scalars()
    )


def _assert_seed_rows_have_runtime_contract_shapes(session: Session) -> None:
    capability = session.execute(
        select(Capability).where(
            Capability.tenant_id.is_(None),
            Capability.name == GTM_CAPABILITY_NAME,
            Capability.version == GTM_VERSION,
        )
    ).scalar_one()
    adapter = session.execute(
        select(CapabilityAdapter).where(
            CapabilityAdapter.tenant_id.is_(None),
            CapabilityAdapter.name == GTM_ADAPTER_NAME,
            CapabilityAdapter.version == GTM_VERSION,
        )
    ).scalar_one()

    visible_capabilities = CapabilityRepository(session).list_visible_for_tenant(tenant_id="tenant_alpha")
    visible_adapters = CapabilityAdapterRepository(session).list_visible_for_tenant(tenant_id="tenant_alpha")

    assert capability in visible_capabilities
    assert adapter in visible_adapters
    assert isinstance(capability.evidence_expectations, list)
    assert all(isinstance(item, str) for item in capability.evidence_expectations)
    assert isinstance(adapter.evidence_expectations, list)
    assert all(isinstance(item, str) for item in adapter.evidence_expectations)

    capability_read = _capability_to_read(capability)
    adapter_read = _adapter_to_read(adapter)

    assert capability_read.scope == "global"
    assert capability_read.evidence_expectations == ["approval_decision", "send_outcome"]
    assert adapter_read.scope == "global"
    assert adapter_read.evidence_expectations == ["approval_decision", "delivery_outcome"]


def _assert_seed_rows_absent(session: Session) -> None:
    capability_count = session.scalar(
        select(func.count())
        .select_from(Capability)
        .where(
            Capability.tenant_id.is_(None),
            Capability.name == GTM_CAPABILITY_NAME,
            Capability.version == GTM_VERSION,
        )
    )
    adapter_count = session.scalar(
        select(func.count())
        .select_from(CapabilityAdapter)
        .where(
            CapabilityAdapter.tenant_id.is_(None),
            CapabilityAdapter.name == GTM_ADAPTER_NAME,
            CapabilityAdapter.version == GTM_VERSION,
        )
    )

    assert capability_count == 0
    assert adapter_count == 0


@pytest.mark.integration
def test_gtm_catalog_seed_round_trip_preserves_api_shapes_and_cleans_up_policies(
    isolated_migration_db: tuple[Config, Engine],
) -> None:
    config, engine = isolated_migration_db
    # Test the original reversible history, not a downgrade of current security.
    alembic_command.upgrade(config, "0050_runtime_queue_dispatches")
    with Session(engine) as session:
        _assert_seed_rows_have_runtime_contract_shapes(session)
        assert _seed_policy_names(session) == set()

    alembic_command.downgrade(config, "0020_expand_lifecycle_checks")
    with Session(engine) as session:
        _assert_seed_rows_absent(session)
        assert _seed_policy_names(session) == set()

    alembic_command.upgrade(config, "0050_runtime_queue_dispatches")
    with Session(engine) as session:
        _assert_seed_rows_have_runtime_contract_shapes(session)
        assert _seed_policy_names(session) == set()
