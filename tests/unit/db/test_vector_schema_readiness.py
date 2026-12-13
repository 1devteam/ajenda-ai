"""Read-only startup checks for the existing vector data plane."""

from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import OperationalError

from backend.db.vector_schema import assert_vector_schema_ready, ensure_vector_schema


def test_ready_schema_only_uses_selects() -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one_or_none.return_value = True
    assert_vector_schema_ready(engine)
    statements = [str(call.args[0]).strip() for call in connection.execute.call_args_list]
    assert len(statements) == 2
    assert all(statement.upper().startswith("SELECT") for statement in statements)
    assert "relforcerowsecurity" in statements[0]
    assert "ephemeral_memory_chunk_isolation" in statements[0]
    assert "NOT EXISTS" in statements[0]
    assert "polroles = ARRAY[0::oid]" in statements[0]
    assert "pg_get_expr(p.polqual, p.polrelid)" in statements[0]
    assert "pg_get_expr(p.polwithcheck, p.polrelid)" in statements[0]
    assert "embedding_json" in statements[1]
    assert "LIMIT" in statements[1]
    engine.begin.assert_not_called()
    connection.commit.assert_not_called()


@pytest.mark.parametrize("ready", [None, False])
def test_unprovisioned_or_unprotected_schema_fails_closed(ready: bool | None) -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one_or_none.return_value = ready
    with pytest.raises(RuntimeError, match="run migrations"):
        assert_vector_schema_ready(engine)
    assert connection.execute.call_count == 1


def test_unavailable_database_is_not_repaired_at_startup() -> None:
    engine = MagicMock()
    engine.connect.side_effect = OperationalError("SELECT", {}, OSError("unavailable"))
    with pytest.raises(OperationalError):
        assert_vector_schema_ready(engine)
    engine.begin.assert_not_called()


def test_missing_column_or_select_privilege_fails_closed() -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    result = MagicMock()
    result.scalar_one_or_none.return_value = True
    connection.execute.side_effect = [result, OperationalError("SELECT", {}, OSError("denied"))]
    with pytest.raises(OperationalError):
        assert_vector_schema_ready(engine)
    engine.begin.assert_not_called()


def test_provisioning_replaces_known_bypass_and_tenant_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AJENDA_MIGRATION_CONTEXT", "1")
    engine = MagicMock()
    connection = engine.begin.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one_or_none.return_value = True
    connection.execute.return_value.scalars.return_value.all.return_value = []
    with patch("backend.db.vector_schema.inspect") as inspector:
        inspector.return_value.has_table.return_value = True
        ensure_vector_schema(engine)
    statements = [str(call.args[0]).strip() for call in connection.execute.call_args_list]
    assert any("DROP POLICY IF EXISTS admin_bypass" in sql for sql in statements)
    assert any("DROP POLICY IF EXISTS ephemeral_memory_chunk_isolation" in sql for sql in statements)
    assert any("CREATE POLICY ephemeral_memory_chunk_isolation" in sql for sql in statements)
    assert not any("CREATE ROLE" in sql or "CREATE POLICY admin_bypass" in sql for sql in statements)


def test_provisioning_rejects_unknown_policies_without_dropping_them(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AJENDA_MIGRATION_CONTEXT", "1")
    engine = MagicMock()
    connection = engine.begin.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one_or_none.return_value = True
    connection.execute.return_value.scalars.return_value.all.return_value = ["unknown_policy"]
    with patch("backend.db.vector_schema.inspect") as inspector:
        inspector.return_value.has_table.return_value = True
        with pytest.raises(RuntimeError, match="Unexpected vector RLS policies"):
            ensure_vector_schema(engine)
    statements = [str(call.args[0]).strip() for call in connection.execute.call_args_list]
    assert not any("DROP POLICY" in sql or "CREATE POLICY" in sql for sql in statements)


def test_provisioning_rejects_runtime_context(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AJENDA_MIGRATION_CONTEXT", raising=False)
    engine = MagicMock()
    with pytest.raises(RuntimeError, match="migration context"):
        ensure_vector_schema(engine)
    engine.begin.assert_not_called()


def test_provisioning_rejects_non_owner_before_policy_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AJENDA_MIGRATION_CONTEXT", "1")
    engine = MagicMock()
    connection = engine.begin.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one_or_none.return_value = False
    with patch("backend.db.vector_schema.inspect") as inspector:
        inspector.return_value.has_table.return_value = True
        with pytest.raises(RuntimeError, match="relation owner"):
            ensure_vector_schema(engine)
    assert connection.execute.call_count == 1


def test_new_vector_table_is_created_in_same_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AJENDA_MIGRATION_CONTEXT", "1")
    engine = MagicMock()
    connection = engine.begin.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one_or_none.return_value = True
    connection.execute.return_value.scalars.return_value.all.return_value = []
    with (
        patch("backend.db.vector_schema.inspect") as inspector,
        patch("backend.db.vector_schema.VectorBase.metadata.create_all") as create,
    ):
        inspector.return_value.has_table.return_value = False
        ensure_vector_schema(engine)
    inspector.assert_called_once_with(connection)
    assert create.call_args.kwargs["bind"] is connection
    engine.begin.assert_called_once()
