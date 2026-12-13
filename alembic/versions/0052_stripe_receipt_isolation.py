"""Protect tenant finance reads while preserving pre-tenant Stripe ingress."""

from __future__ import annotations

from alembic import op

revision = "0052_stripe_receipt_isolation"
down_revision = "0051_primary_tenant_isolation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Separate global receipt ingestion from tenant-bound worker reads.

    Use exact effective-role predicates so migration-only CI databases do not
    need production login roles. Runtime role identity and membership are
    independently enforced by the existing restricted startup contract.
    """
    op.execute("LOCK TABLE public.stripe_webhook_events IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        CREATE POLICY stripe_api_receipt_read ON public.stripe_webhook_events
        FOR SELECT TO PUBLIC USING (current_user = 'ajenda_api')
    """)
    op.execute("""
        CREATE POLICY stripe_api_receipt_insert ON public.stripe_webhook_events
        FOR INSERT TO PUBLIC WITH CHECK (current_user = 'ajenda_api')
    """)
    op.execute("""
        CREATE POLICY stripe_api_receipt_update ON public.stripe_webhook_events
        FOR UPDATE TO PUBLIC USING (current_user = 'ajenda_api')
        WITH CHECK (current_user = 'ajenda_api')
    """)
    op.execute("""
        CREATE POLICY stripe_worker_settled_receipt_read ON public.stripe_webhook_events
        FOR SELECT TO PUBLIC USING (
            current_user = 'ajenda_worker'
            AND tenant_id::text = current_setting('app.current_tenant_id', true)
            AND outcome = 'applied'
            AND event_type IN ('invoice.paid', 'invoice.payment_succeeded')
        )
    """)
    op.execute("ALTER TABLE public.stripe_webhook_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.stripe_webhook_events FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    """Require an explicit recovery plan rather than restoring broad reads."""
    raise RuntimeError("Stripe receipt isolation cannot be downgraded automatically")
