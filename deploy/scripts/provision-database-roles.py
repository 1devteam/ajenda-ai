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
            raise RuntimeError("Provisioning requires explicitly authorized PostgreSQL administration credentials")

        for role in PROCESS_ROLES:
            password = os.environ.get(f"{role.upper()}_PASSWORD")

            if not password:
                raise RuntimeError(f"Missing password for {role}")

            cursor.execute(
                "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s",
                (role,),
            )

            if cursor.fetchone() is None:
                cursor.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))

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


def provision_ownership(conn: psycopg.Connection) -> None:
    """Assign application schema ownership to the migrator."""

    with conn.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        database = cursor.fetchone()[0]

        cursor.execute(sql.SQL("ALTER DATABASE {} OWNER TO ajenda_migrator").format(sql.Identifier(database)))

        cursor.execute("ALTER SCHEMA public OWNER TO ajenda_migrator")

        cursor.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")

        cursor.execute(
            """
            SELECT c.relname, c.relkind
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n
                ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind IN ('r', 'p', 'S', 'v', 'm', 'f')
              AND NOT EXISTS (
                  SELECT 1
                  FROM pg_catalog.pg_depend d
                  WHERE d.classid = 'pg_class'::regclass
                    AND d.objid = c.oid
                    AND d.deptype = 'e'
              )
            ORDER BY
                CASE WHEN c.relkind IN ('r', 'p') THEN 0 ELSE 1 END,
                c.relname
            """
        )

        relations = cursor.fetchall()

        object_types = {
            "r": "TABLE",
            "p": "TABLE",
            "S": "SEQUENCE",
            "v": "VIEW",
            "m": "MATERIALIZED VIEW",
            "f": "FOREIGN TABLE",
        }

        for name, kind in relations:
            cursor.execute(
                sql.SQL("ALTER {} {} OWNER TO ajenda_migrator").format(
                    sql.SQL(object_types[kind]),
                    sql.Identifier("public", name),
                )
            )

        for role in PROCESS_ROLES:
            cursor.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(database),
                    sql.Identifier(role),
                )
            )

            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))

        for role in PROCESS_ROLES:
            if role == "ajenda_migrator":
                continue

            cursor.execute(
                sql.SQL("REVOKE CREATE ON DATABASE {} FROM {}").format(
                    sql.Identifier(database),
                    sql.Identifier(role),
                )
            )

            cursor.execute(sql.SQL("REVOKE CREATE ON SCHEMA public FROM {}").format(sql.Identifier(role)))


def main() -> None:
    """Run provisioning inside a single database transaction."""

    database_url = os.environ.get("AJENDA_PROVISIONING_DATABASE_URL")

    if not database_url:
        raise RuntimeError("AJENDA_PROVISIONING_DATABASE_URL is required")

    database_url = database_url.replace(
        "postgresql+psycopg://",
        "postgresql://",
        1,
    )

    with psycopg.connect(database_url) as conn:
        provision_roles(conn)
        provision_ownership(conn)

    print("Restricted database identities provisioned")


if __name__ == "__main__":
    main()
