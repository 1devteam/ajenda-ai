from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


def test_business_profile_migrations_are_in_shipped_lineage() -> None:
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)
    lineage = {revision.revision for revision in script.walk_revisions()}
    assert {"0022_add_business_profiles", "0048_profile_reversion"} <= lineage


def test_business_profile_migration_contains_profile_and_suggestion_contracts() -> None:
    migration = Path("alembic/versions/0022_add_business_profiles.py").read_text(encoding="utf-8")

    assert "business_profiles" in migration
    assert "business_profile_suggestions" in migration
    assert "approved_facts" in migration
    assert "suggested_fact" in migration
    assert "source_context" in migration
    assert "resolution" in migration
    assert "postgresql.JSONB" in migration
    assert "ck_business_profiles_status" in migration
    assert "ck_business_profile_suggestions_status" in migration
    assert "uq_business_profiles_active_tenant" in migration
    assert "ix_business_profile_suggestions_tenant_status" in migration
    assert "ENABLE ROW LEVEL SECURITY" in migration
    assert "FORCE ROW LEVEL SECURITY" in migration
    assert "tenant_business_profile_isolation" in migration
    assert "tenant_business_profile_suggestion_isolation" in migration
    assert "admin_bypass" in migration
    assert "def downgrade" in migration


def test_business_profile_reversion_migration_preserves_legacy_statuses_and_downgrade() -> None:
    migration = Path("alembic/versions/0048_business_profile_reversion_states.py").read_text(encoding="utf-8")

    assert "review_rolled_back" in migration
    assert "application_reverted" in migration
    assert "UPDATE business_profile_suggestions SET status = 'approved'" in migration
    assert 'down_revision = "0047_knowledge_apply"' in migration
