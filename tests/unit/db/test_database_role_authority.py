"""Process identity checks extend the existing database runtime boundary."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from backend.app.config import DatabaseProcess, Settings
from backend.db.session import (
    DatabaseRuntime,
    assert_connected_database_role,
    assert_primary_schema_revision,
    validate_database_authority,
)
from backend.db.vector_session import VectorDatabaseRuntime


def _settings(**values: object) -> Settings:
    return Settings.model_construct(env="test", require_process_database_roles=True, **values)


@pytest.mark.parametrize("process", ["api", "worker", "assurance", "migrator"])
def test_process_role_comes_from_trusted_entrypoint(process: DatabaseProcess) -> None:
    settings = _settings()
    role = f"ajenda_{process}"
    assert settings.required_database_role(process, f"postgresql+psycopg://{role}:password@db/ajenda") == role
    with pytest.raises(ValueError, match="Database URL must use") as denied:
        settings.required_database_role(process, "postgresql+psycopg://legacy:do-not-log-this@db/ajenda")
    assert "do-not-log-this" not in str(denied.value)


@pytest.mark.parametrize("env", ["production", "staging"])
def test_deployed_environment_cannot_disable_role_check(env: str) -> None:
    settings = Settings.model_construct(env=env, require_process_database_roles=False)
    with pytest.raises(ValueError, match="trusted database process"):
        settings.required_database_role(None, settings.database_url)
    with pytest.raises(ValueError, match="ajenda_worker"):
        settings.required_database_role("worker", "postgresql://ajenda:legacy@db/ajenda")


def test_local_legacy_fixtures_are_not_claimed_to_be_role_enforced() -> None:
    settings = Settings.model_construct(env="test", require_process_database_roles=False)
    assert settings.required_database_role(None, settings.database_url) is None


@pytest.mark.parametrize("bad_url", ["not-a-url", "sqlite:///tmp/test.db", "postgresql://ajenda_api@db/ajenda"])
def test_bad_or_other_process_url_fails_closed(bad_url: str) -> None:
    with pytest.raises(ValueError):
        _settings().required_database_role("worker", bad_url)


def _result(value: object) -> MagicMock:
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    return result


def test_connected_role_checks_session_identity_privilege_flags_and_membership() -> None:
    connection = MagicMock()
    connection.execute.side_effect = [_result(True), _result(True)]
    assert_connected_database_role(connection, "ajenda_api")
    role, ddl = connection.execute.call_args_list
    sql = str(role.args[0])
    assert role.args[1] == {"expected_role": "ajenda_api"}
    for requirement in (
        "session_user",
        "current_user",
        "rolsuper",
        "rolbypassrls",
        "rolcreaterole",
        "rolcreatedb",
        "rolreplication",
        "rolinherit",
        "pg_auth_members",
    ):
        assert requirement in sql
    for requirement in (
        "has_database_privilege",
        "has_schema_privilege",
        "pg_database",
        "pg_class",
        "pg_proc",
        "pg_type",
    ):
        assert requirement in str(ddl.args[0])


@pytest.mark.parametrize("value", [None, False])
def test_wrong_or_elevated_connection_is_rejected(value: bool | None) -> None:
    connection = MagicMock()
    connection.execute.return_value = _result(value)
    with pytest.raises(RuntimeError, match="authority contract"):
        assert_connected_database_role(connection, "ajenda_worker")
    connection.execute.assert_called_once()


def test_runtime_cannot_own_persistent_objects() -> None:
    connection = MagicMock()
    connection.execute.side_effect = [_result(True), _result(False)]
    with pytest.raises(RuntimeError, match="persistent DDL"):
        assert_connected_database_role(connection, "ajenda_assurance")


def test_migration_role_may_own_schema_but_may_not_have_elevated_role_attributes() -> None:
    connection = MagicMock()
    connection.execute.return_value = _result(True)
    assert_connected_database_role(connection, "ajenda_migrator", migration=True)
    connection.execute.assert_called_once()
    connection.execute.return_value = _result(False)
    with pytest.raises(RuntimeError, match="authority contract"):
        assert_connected_database_role(connection, "ajenda_migrator", migration=True)


@pytest.mark.parametrize("actual", [[], ["old"], ["head", "other"]])
def test_stale_or_ambiguous_database_revision_fails_closed(actual: list[str]) -> None:
    connection = MagicMock()
    connection.execute.return_value.scalars.return_value.all.return_value = actual
    with patch("backend.db.session.ScriptDirectory") as scripts:
        scripts.return_value.get_heads.return_value = ["head"]
        with pytest.raises(RuntimeError, match="schema revision"):
            assert_primary_schema_revision(connection)


def test_current_revision_is_accepted() -> None:
    connection = MagicMock()
    connection.execute.return_value.scalars.return_value.all.return_value = ["head"]
    with patch("backend.db.session.ScriptDirectory") as scripts:
        scripts.return_value.get_heads.return_value = ["head"]
        assert_primary_schema_revision(connection)


def test_multiple_application_heads_fail_closed() -> None:
    connection = MagicMock()
    connection.execute.return_value.scalars.return_value.all.return_value = ["a", "b"]
    with patch("backend.db.session.ScriptDirectory") as scripts:
        scripts.return_value.get_heads.return_value = ["a", "b"]
        with pytest.raises(RuntimeError, match="schema revision"):
            assert_primary_schema_revision(connection)


def test_wrong_url_rejected_before_engine_creation() -> None:
    with patch("backend.db.session.create_engine") as create:
        with pytest.raises(ValueError, match="ajenda_api"):
            DatabaseRuntime(_settings(database_url="postgresql://ajenda:legacy@db/ajenda"), process="api")
    create.assert_not_called()


def test_primary_and_vector_verify_existing_pool_before_session_creation() -> None:
    settings = _settings(database_url="postgresql://ajenda_worker:secret@db/ajenda")
    with (
        patch("backend.db.session.create_engine") as create,
        patch("backend.db.session.validate_database_authority") as verify,
    ):
        DatabaseRuntime(settings, process="worker")
        verify.assert_called_once_with(create.return_value, "ajenda_worker", primary=True)
    with (
        patch("backend.db.vector_session.create_engine") as create,
        patch("backend.db.vector_session.validate_database_authority") as verify,
    ):
        VectorDatabaseRuntime(settings, process="worker")
        verify.assert_called_once_with(create.return_value, "ajenda_worker", primary=False, migration=False)


def test_rejected_engine_is_disposed() -> None:
    engine = MagicMock()
    with patch("backend.db.session.assert_connected_database_role", side_effect=RuntimeError("denied")):
        with pytest.raises(RuntimeError, match="denied"):
            validate_database_authority(engine, "ajenda_api", primary=True)
    engine.dispose.assert_called_once()
