"""Exercise actual login identity and catalog privileges on isolated PostgreSQL."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.db.session import assert_connected_database_role

pytestmark = pytest.mark.integration


def test_connected_role_guard_rejects_elevation_membership_and_ddl(pg_url: str) -> None:
    suffix = uuid.uuid4().hex
    role = f"role_proof_{suffix}"
    schema = f"role_schema_{suffix}"
    # Test-only, random credentials and identifiers contain only ASCII hex.
    password = uuid.uuid4().hex
    admin = create_engine(pg_url)
    runtime = create_engine(make_url(pg_url).set(username=role, password=password))
    try:
        with admin.begin() as connection:
            connection.execute(
                text(
                    f"CREATE ROLE {role} LOGIN PASSWORD '{password}' "
                    "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
                )
            )
            connection.execute(text(f"CREATE SCHEMA {schema}"))
        with runtime.connect() as connection:
            assert_connected_database_role(connection, role)
            with pytest.raises(RuntimeError, match="authority contract"):
                assert_connected_database_role(connection, "wrong_role")
        with admin.begin() as connection:
            connection.execute(text(f"ALTER ROLE {role} BYPASSRLS"))
        with runtime.connect() as connection, pytest.raises(RuntimeError, match="authority contract"):
            assert_connected_database_role(connection, role)
        with admin.begin() as connection:
            connection.execute(text(f"ALTER ROLE {role} NOBYPASSRLS"))
            connection.execute(text(f"GRANT pg_read_all_data TO {role}"))
        with runtime.connect() as connection, pytest.raises(RuntimeError, match="authority contract"):
            assert_connected_database_role(connection, role)
        with admin.begin() as connection:
            connection.execute(text(f"REVOKE pg_read_all_data FROM {role}"))
            connection.execute(text(f"GRANT CREATE ON SCHEMA {schema} TO {role}"))
        with runtime.connect() as connection, pytest.raises(RuntimeError, match="persistent DDL"):
            assert_connected_database_role(connection, role)
        with admin.begin() as connection:
            connection.execute(text(f"REVOKE CREATE ON SCHEMA {schema} FROM {role}"))
        with runtime.connect() as connection:
            assert_connected_database_role(connection, role)
    finally:
        runtime.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            connection.execute(text(f"DROP ROLE IF EXISTS {role}"))
        admin.dispose()
