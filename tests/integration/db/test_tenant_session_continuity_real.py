"""Real PostgreSQL transaction-local setting and pool reuse contract."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from backend.db.tenant_session import activate_tenant_session, bind_tenant_session

pytestmark = pytest.mark.integration


def test_bound_tenant_context_survives_transactions_without_pool_leak(pg_url: str) -> None:
    engine = create_engine(pg_url, pool_size=1, max_overflow=0)
    tenant_a, tenant_b = str(uuid.uuid4()), str(uuid.uuid4())
    setting = text("SELECT nullif(current_setting('app.current_tenant_id', true), '')")
    try:
        with Session(engine) as session:
            bind_tenant_session(session, tenant_a)
            assert session.scalar(setting) == tenant_a
            session.commit()
            assert session.scalar(setting) == tenant_a
            session.rollback()
            assert session.scalar(setting) == tenant_a
            with session.begin_nested() as nested:
                assert session.scalar(setting) == tenant_a
                nested.rollback()
            assert session.scalar(setting) == tenant_a
            with pytest.raises(ValueError, match="cannot change"):
                activate_tenant_session(session, tenant_b)
            session.commit()
        with Session(engine) as session:
            assert session.scalar(setting) is None
            activate_tenant_session(session, tenant_b)
            assert session.scalar(setting) == tenant_b
            session.commit()
            assert session.scalar(setting) is None
        with Session(engine) as session:
            bind_tenant_session(session, tenant_b)
            assert session.scalar(setting) == tenant_b
    finally:
        engine.dispose()
