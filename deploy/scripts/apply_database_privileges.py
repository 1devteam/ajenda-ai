"""Apply the shipped ACL contracts from the existing migration entry point."""

from __future__ import annotations

import argparse
from contextlib import suppress
from pathlib import Path

from sqlalchemy import create_engine

from backend.app.config import Settings, get_settings
from backend.db.session import assert_connected_database_role, assert_primary_schema_revision
from backend.db.vector_schema import assert_vector_schema_ready

SQL_DIRECTORY = Path(__file__).resolve().parents[1] / "sql"


def privilege_plan(settings: Settings) -> tuple[tuple[str, Path], ...]:
    """Resolve the configured targets; legacy local fixtures remain unchanged."""
    primary_url = settings.database_url
    if settings.required_database_role("migrator", primary_url) is None:
        return ()

    plan = [(primary_url, SQL_DIRECTORY / "api-worker-privileges.sql")]
    vector_url = settings.resolved_vector_database_url
    if vector_url is not None:
        settings.required_database_role("migrator", vector_url)
        plan.append((vector_url, SQL_DIRECTORY / "vector-privileges.sql"))
    plan.append((primary_url, SQL_DIRECTORY / "assurance-privileges.sql"))
    return tuple(plan)


def read_contracts(settings: Settings) -> tuple[tuple[str, Path, str], ...]:
    """Check every required packaged SQL file before migration or ACL execution."""
    contracts = []
    for url, path in privilege_plan(settings):
        statement = path.read_text(encoding="utf-8")
        if not statement.strip():
            raise RuntimeError(f"Empty privilege contract: {path.name}")
        contracts.append((url, path, statement))
    return tuple(contracts)


def apply_contract(url: str, path: Path, statement: str) -> None:
    """Run a self-transactional SQL contract under the connected migrator."""
    engine = create_engine(url)
    try:
        if path.name == "vector-privileges.sql":
            assert_vector_schema_ready(engine)
        with engine.connect() as connection:
            assert_connected_database_role(connection, "ajenda_migrator", migration=True)
            if path.name != "vector-privileges.sql":
                assert_primary_schema_revision(connection)
            connection.rollback()
            # The qualified SQL files own BEGIN/COMMIT. Do not wrap them in
            # a second implicit transaction or split their DO blocks.
            connection = connection.execution_options(isolation_level="AUTOCOMMIT")
            try:
                connection.exec_driver_sql(statement, execution_options={"no_parameters": True})
            except BaseException:
                # An explicit BEGIN inside the script can be left aborted.
                # Roll it back before releasing this connection to its pool.
                with suppress(Exception):
                    connection.exec_driver_sql("ROLLBACK")
                raise
        print(f"Applied database privilege contract: {path.name}", flush=True)
    finally:
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true")
    arguments = parser.parse_args()
    contracts = read_contracts(get_settings())
    if arguments.preflight:
        return
    for url, path, statement in contracts:
        apply_contract(url, path, statement)


if __name__ == "__main__":
    main()
