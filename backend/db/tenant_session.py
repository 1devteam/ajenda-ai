"""Transaction-local PostgreSQL tenant context for existing database sessions."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, SessionTransaction

_TENANT_SETTING = text("SELECT set_config('app.current_tenant_id', :tenant_id, true)")
_BOUND_TENANT = "ajenda_bound_tenant_id"


def bind_tenant_session(session: Session, tenant_id: str) -> None:
    """Bind a fresh session to one trusted tenant for its entire lifetime.

    The caller owns authentication and tenant selection. Each new database
    transaction applies SET LOCAL before ORM work, including after commits or
    rollbacks. A session must never be rebound to another tenant: its identity
    map can contain objects from the original scope.
    """
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("tenant_id is required")
    bound = session.info.get(_BOUND_TENANT)
    if bound is not None:
        if bound != tenant_id:
            raise ValueError("cannot change the tenant of a bound session")
        return
    if session.in_transaction() or session.identity_map or session.new or session.dirty or session.deleted:
        raise ValueError("tenant binding requires a fresh session")

    def apply_context(_session: Session, transaction: SessionTransaction, connection: Connection) -> None:
        if not transaction.nested:
            connection.execute(_TENANT_SETTING, {"tenant_id": tenant_id})

    event.listen(session, "after_begin", apply_context)
    session.info[_BOUND_TENANT] = tenant_id
    # Preserve eager activation: do not hand a caller a session whose initial
    # tenant setting failed. The listener handles subsequent transactions.
    session.connection()


def activate_tenant_session(session: Session, tenant_id: str) -> None:
    """Set tenant context for one transaction, not the lifetime of a session.

    Explicit control-plane callers may select a tenant for each transaction.
    A lifetime-bound session may only activate its original tenant.
    """
    if isinstance(session, Session):
        bound = session.info.get(_BOUND_TENANT)
        if bound is not None and bound != tenant_id:
            raise ValueError("cannot change the tenant of a bound session")
    session.execute(_TENANT_SETTING, {"tenant_id": tenant_id})


def open_tenant_session(factory: Callable[[], Session], tenant_id: str) -> Session:
    """Acquire a fresh tenant-bound session; close it if binding fails."""
    session = factory()
    try:
        bind_tenant_session(session, tenant_id)
    except BaseException:
        session.close()
        raise
    return session
