"""Migration-owned ACL ordering, target selection and fail-closed behavior."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, call

import pytest

from backend.app.config import Settings
from deploy.scripts import apply_database_privileges as acl

PRIMARY = "postgresql+psycopg://ajenda_migrator@primary/ajenda"
VECTOR = "postgresql+psycopg://ajenda_migrator@vector/memory"


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "AJENDA_ENV": "test",
        "AJENDA_REQUIRE_PROCESS_DATABASE_ROLES": True,
        "AJENDA_DATABASE_URL": PRIMARY,
        "AJENDA_VECTOR_DB_ENABLED": True,
        "AJENDA_VECTOR_DATABASE_URL": "",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_colocated_vector_target() -> None:
    assert [(url, path.name) for url, path in acl.privilege_plan(settings())] == [
        (PRIMARY, "api-worker-privileges.sql"),
        (PRIMARY, "vector-privileges.sql"),
        (PRIMARY, "assurance-privileges.sql"),
    ]


def test_independent_vector_target() -> None:
    assert [url for url, _ in acl.privilege_plan(settings(AJENDA_VECTOR_DATABASE_URL=VECTOR))] == [
        PRIMARY,
        VECTOR,
        PRIMARY,
    ]


def test_disabled_vector_and_legacy_fixture() -> None:
    assert [path.name for _, path in acl.privilege_plan(settings(AJENDA_VECTOR_DB_ENABLED=False))] == [
        "api-worker-privileges.sql",
        "assurance-privileges.sql",
    ]
    assert acl.privilege_plan(settings(AJENDA_REQUIRE_PROCESS_DATABASE_ROLES=False)) == ()


@pytest.mark.parametrize("key", ["AJENDA_DATABASE_URL", "AJENDA_VECTOR_DATABASE_URL"])
def test_wrong_migrator_role_rejected(key: str) -> None:
    with pytest.raises(ValueError, match="ajenda_migrator"):
        acl.privilege_plan(settings(**{key: "postgresql+psycopg://ajenda_api@db/ajenda"}))


def test_preflight_rejects_missing_or_empty_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(acl, "SQL_DIRECTORY", tmp_path)
    with pytest.raises(FileNotFoundError):
        acl.read_contracts(settings())
    (tmp_path / "api-worker-privileges.sql").write_text(" ", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Empty privilege contract"):
        acl.read_contracts(settings())


@pytest.mark.parametrize("name", ["api-worker-privileges.sql", "vector-privileges.sql", "assurance-privileges.sql"])
def test_contract_uses_verified_connection_and_its_own_transaction(
    name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = MagicMock()
    engine = events.engine
    connection = engine.connect.return_value.__enter__.return_value
    connection.execution_options.return_value = connection
    monkeypatch.setattr(acl, "create_engine", lambda url: engine)
    monkeypatch.setattr(acl, "assert_connected_database_role", events.role)
    monkeypatch.setattr(acl, "assert_primary_schema_revision", events.primary)
    monkeypatch.setattr(acl, "assert_vector_schema_ready", events.vector)
    statement = "BEGIN; SELECT 1; COMMIT;"
    acl.apply_contract(PRIMARY, Path(name), statement)
    events.role.assert_called_once_with(connection, "ajenda_migrator", migration=True)
    if name == "vector-privileges.sql":
        events.vector.assert_called_once_with(engine)
        events.primary.assert_not_called()
    else:
        events.primary.assert_called_once_with(connection)
        events.vector.assert_not_called()
    connection.rollback.assert_called_once_with()
    connection.execution_options.assert_called_once_with(isolation_level="AUTOCOMMIT")
    connection.exec_driver_sql.assert_called_once_with(statement, execution_options={"no_parameters": True})
    engine.dispose.assert_called_once_with()
    assert events.mock_calls.index(call.role(connection, "ajenda_migrator", migration=True)) < next(
        i for i, event in enumerate(events.mock_calls) if event[0].endswith("exec_driver_sql")
    )


def test_sql_failure_rolls_back_and_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execution_options.return_value = connection
    connection.exec_driver_sql.side_effect = [RuntimeError("SQL failed"), None]
    monkeypatch.setattr(acl, "create_engine", lambda url: engine)
    monkeypatch.setattr(acl, "assert_connected_database_role", lambda *args, **kwargs: None)
    monkeypatch.setattr(acl, "assert_primary_schema_revision", lambda *args: None)
    with pytest.raises(RuntimeError, match="SQL failed"):
        acl.apply_contract(PRIMARY, Path("api-worker-privileges.sql"), "BEGIN; broken; COMMIT;")
    assert connection.exec_driver_sql.call_args_list[-1] == call("ROLLBACK")
    engine.dispose.assert_called_once_with()


@pytest.mark.parametrize("failure", ["", "preflight", "alembic", "vector", "apply"])
def test_existing_shell_entrypoint_stops_on_failure(
    failure: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Substitute only commands to observe the actual shell's sequencing.
    log = tmp_path / "calls"
    monkeypatch.setenv("ACL_PROOF_LOG", str(log))
    monkeypatch.setenv("ACL_PROOF_FAILURE", failure)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    python = tmp_path / "python"
    python.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        "  *--preflight*) stage=preflight;;\n"
        "  -) stage=vector; cat >/dev/null;;\n"
        "  *) stage=apply;;\n"
        "esac\n"
        'echo "$stage" >> "$ACL_PROOF_LOG"\n'
        'test "$ACL_PROOF_FAILURE" != "$stage"\n',
        encoding="utf-8",
    )
    alembic = tmp_path / "alembic"
    alembic.write_text(
        '#!/bin/sh\necho alembic >> "$ACL_PROOF_LOG"\ntest "$ACL_PROOF_FAILURE" != alembic\n',
        encoding="utf-8",
    )
    python.chmod(0o700)
    alembic.chmod(0o700)
    result = subprocess.run(["bash", "deploy/scripts/run-migrations.sh"], check=False)
    order = ["preflight", "alembic", "vector", "apply"]
    assert log.read_text(encoding="utf-8").splitlines() == (order[: order.index(failure) + 1] if failure else order)
    assert (result.returncode != 0) == bool(failure)


def test_staging_and_production_cannot_disable_acl_plan() -> None:
    for env in ("staging", "production"):
        assert len(acl.privilege_plan(settings(AJENDA_ENV=env, AJENDA_REQUIRE_PROCESS_DATABASE_ROLES=False))) == 3


def test_connected_role_failure_prevents_sql(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    role_guard = MagicMock(side_effect=RuntimeError("Connected role rejected"))
    monkeypatch.setattr(acl, "create_engine", lambda url: engine)
    monkeypatch.setattr(acl, "assert_connected_database_role", role_guard)
    with pytest.raises(RuntimeError, match="Connected role rejected"):
        acl.apply_contract(PRIMARY, Path("api-worker-privileges.sql"), "BEGIN; COMMIT;")
    connection.exec_driver_sql.assert_not_called()
    engine.dispose.assert_called_once_with()
