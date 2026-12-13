from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


def test_api_key_migrations_are_in_shipped_lineage() -> None:
    config = Config("alembic.ini")
    script = ScriptDirectory.from_config(config)
    lineage = {revision.revision for revision in script.walk_revisions()}
    assert {"0002_add_api_key_records"} <= lineage


def test_api_key_record_migration_matches_orm_security_fields() -> None:
    migration = Path("alembic/versions/0002_add_api_key_records.py").read_text(encoding="utf-8")
    model = Path("backend/domain/api_key_record.py").read_text(encoding="utf-8")

    assert "hashed_secret" in migration
    assert "String(length=256)" in migration
    assert "hashed_secret: Mapped[str] = mapped_column(String(256), nullable=False)" in model
    assert "updated_at" in migration
    assert "updated_at: Mapped[datetime | None]" in model
    assert "revoked_at" in migration
