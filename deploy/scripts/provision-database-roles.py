"""Provision Ajenda's restricted PostgreSQL process identities."""

from __future__ import annotations

import os

import psycopg
from psycopg import sql

PROCESS_ROLES = (
    "ajenda_api",
    "ajenda_worker",
    "ajenda_assurance",
    "ajenda_migrator",
)


def provision_roles(conn: psycopg.Connection) -> None:
    """Create restricted process roles without inherited authority."""

    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT rolsuper
            FROM pg_catalog.pg_roles
            WHERE rolname = current_user
            """
        )
        authority = cursor.fetchone()

        if authority is None or authority[0] is not True:
            raise RuntimeError(
                "Provisioning requires explicitly authorized "
                "PostgreSQL administration credentials"
            )

        for role in PROCESS_ROLES:
            password = os.environ.get(f"{role.upper()}_PASSWORD")

            if not password:
                raise RuntimeError(
                    f"Missing password for {role}"
                )

            cursor.execute(
                "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s",
                (role,),
            )

            if cursor.fetchone() is None:
                cursor.execute(
                    sql.SQL("CREATE ROLE {}").format(
                        sql.Identifier(role)
                    )
                )

            cursor.execute(
                sql.SQL(
                    """
                    ALTER ROLE {}
                    LOGIN
                    NOSUPERUSER
                    NOCREATEDB
                    NOCREATEROLE
                    NOREPLICATION
                    NOBYPASSRLS
                    NOINHERIT
                    PASSWORD {}
                    """
                ).format(
                    sql.Identifier(role),
                    sql.Literal(password),
                )
            )

            cursor.execute(
                """
                SELECT parent.rolname
                FROM pg_catalog.pg_auth_members membership
                JOIN pg_catalog.pg_roles parent
                    ON parent.oid = membership.roleid
                JOIN pg_catalog.pg_roles member
                    ON member.oid = membership.member
                WHERE member.rolname = %s
                """,
                (role,),
            )

            for (parent_role,) in cursor.fetchall():
                cursor.execute(
                    sql.SQL("REVOKE {} FROM {}").format(
                        sql.Identifier(parent_role),
                        sql.Identifier(role),
                    )
                )

        # Historical migrations reference this role. Retain its
        # existence without allowing it to authenticate.
        cursor.execute(
            """
            SELECT 1 FROM pg_catalog.pg_roles
            WHERE rolname = 'ajenda_admin'
            """
        )

        if cursor.fetchone() is None:
            cursor.execute("CREATE ROLE ajenda_admin")

        cursor.execute(
            """
            ALTER ROLE ajenda_admin
            NOLOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOREPLICATION
            NOBYPASSRLS
            NOINHERIT
            """
        )


def main() -> None:
    """Run provisioning inside a single database transaction."""

    database_url = os.environ.get(
        "AJENDA_PROVISIONING_DATABASE_URL"
    )

    if not database_url:
        raise RuntimeError(
            "AJENDA_PROVISIONING_DATABASE_URL is required"
        )

    database_url = database_url.replace(
        "postgresql+psycopg://",
        "postgresql://",
        1,
    )

    with psycopg.connect(database_url) as conn:
        provision_roles(conn)

    print("Restricted database identities provisioned")


if __name__ == "__main__":
    main()
