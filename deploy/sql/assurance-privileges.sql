-- Assurance observes canonical state and persists its own findings.
-- Execute as the authorized migration owner after schema migration.
-- Any failed assertion rolls back the complete privilege transaction.

BEGIN;

REVOKE ALL PRIVILEGES ON ALL TABLES
    IN SCHEMA public FROM ajenda_assurance;

REVOKE ALL PRIVILEGES ON ALL SEQUENCES
    IN SCHEMA public FROM ajenda_assurance;

-- Table-level revocation does not remove individual column grants.
DO $$
DECLARE
    existing_grant record;
BEGIN
    FOR existing_grant IN
        SELECT DISTINCT table_name, column_name
        FROM information_schema.column_privileges
        WHERE table_schema = 'public'
          AND grantee = 'ajenda_assurance'
    LOOP
        EXECUTE format(
            'REVOKE ALL PRIVILEGES (%I) ON TABLE public.%I FROM ajenda_assurance',
            existing_grant.column_name,
            existing_grant.table_name
        );
    END LOOP;
END
$$;

GRANT USAGE ON SCHEMA public TO ajenda_assurance;

GRANT SELECT (id, status, deleted_at, created_at)
    ON public.tenants TO ajenda_assurance;

GRANT SELECT ON TABLE
    public.alembic_version,
    public.missions,
    public.execution_tasks,
    public.worker_leases,
    public.lineage_records,
    public.evidence_records,
    public.audit_events
TO ajenda_assurance;

GRANT SELECT, INSERT
    ON public.assurance_snapshots
    TO ajenda_assurance;

GRANT SELECT, INSERT, UPDATE
    ON public.assurance_metric_state
    TO ajenda_assurance;

-- Remove direct future-object grants from the migration owner.
ALTER DEFAULT PRIVILEGES FOR ROLE ajenda_migrator
    REVOKE ALL ON TABLES FROM ajenda_assurance;

ALTER DEFAULT PRIVILEGES FOR ROLE ajenda_migrator
    REVOKE ALL ON SEQUENCES FROM ajenda_assurance;

ALTER DEFAULT PRIVILEGES FOR ROLE ajenda_migrator
    IN SCHEMA public
    REVOKE ALL ON TABLES FROM ajenda_assurance;

ALTER DEFAULT PRIVILEGES FOR ROLE ajenda_migrator
    IN SCHEMA public
    REVOKE ALL ON SEQUENCES FROM ajenda_assurance;

DO $$
DECLARE
    relation record;
    attribute record;
    routine record;
    privilege_name text;
    expected_select boolean;
    expected_insert boolean;
    expected_update boolean;
BEGIN
    -- Inspect all accessible application relations, including views.
    FOR relation IN
        SELECT c.oid, c.relname, n.nspname
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n
            ON n.oid = c.relnamespace
        WHERE n.nspname NOT IN (
            'pg_catalog',
            'information_schema'
        )
          AND left(n.nspname, 3) <> 'pg_'
          AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
    LOOP
        expected_insert :=
            relation.nspname = 'public'
            AND relation.relname IN (
                'assurance_snapshots',
                'assurance_metric_state'
            );

        expected_update :=
            relation.nspname = 'public'
            AND relation.relname = 'assurance_metric_state';

        FOREACH privilege_name IN ARRAY ARRAY[
            'DELETE',
            'TRUNCATE',
            'TRIGGER',
            'REFERENCES'
        ]
        LOOP
            IF has_table_privilege(
                'ajenda_assurance',
                relation.oid,
                privilege_name
            ) THEN
                RAISE EXCEPTION
                    'Forbidden Assurance privilege: %.% %',
                    relation.nspname,
                    relation.relname,
                    privilege_name;
            END IF;
        END LOOP;

        FOREACH privilege_name IN ARRAY ARRAY[
            'SELECT',
            'INSERT',
            'UPDATE',
            'DELETE',
            'TRUNCATE',
            'TRIGGER',
            'REFERENCES'
        ]
        LOOP
            IF has_table_privilege(
                'ajenda_assurance',
                relation.oid,
                privilege_name || ' WITH GRANT OPTION'
            ) THEN
                RAISE EXCEPTION
                    'Assurance cannot delegate privileges: %.%',
                    relation.nspname,
                    relation.relname;
            END IF;
        END LOOP;

        FOR attribute IN
            SELECT attnum, attname
            FROM pg_catalog.pg_attribute
            WHERE attrelid = relation.oid
              AND attnum > 0
              AND NOT attisdropped
        LOOP
            expected_select :=
                relation.nspname = 'public'
                AND (
                    relation.relname IN (
                        'alembic_version',
                        'missions',
                        'execution_tasks',
                        'worker_leases',
                        'lineage_records',
                        'evidence_records',
                        'audit_events',
                        'assurance_snapshots',
                        'assurance_metric_state'
                    )
                    OR (
                        relation.relname = 'tenants'
                        AND attribute.attname IN (
                            'id',
                            'status',
                            'deleted_at',
                            'created_at'
                        )
                    )
                );

            IF has_column_privilege(
                'ajenda_assurance',
                relation.oid,
                attribute.attnum,
                'SELECT'
            ) IS DISTINCT FROM expected_select THEN
                RAISE EXCEPTION
                    'Incorrect Assurance SELECT: %.%.%',
                    relation.nspname,
                    relation.relname,
                    attribute.attname;
            END IF;

            IF has_column_privilege(
                'ajenda_assurance',
                relation.oid,
                attribute.attnum,
                'INSERT'
            ) IS DISTINCT FROM expected_insert THEN
                RAISE EXCEPTION
                    'Incorrect Assurance INSERT: %.%.%',
                    relation.nspname,
                    relation.relname,
                    attribute.attname;
            END IF;

            IF has_column_privilege(
                'ajenda_assurance',
                relation.oid,
                attribute.attnum,
                'UPDATE'
            ) IS DISTINCT FROM expected_update THEN
                RAISE EXCEPTION
                    'Incorrect Assurance UPDATE: %.%.%',
                    relation.nspname,
                    relation.relname,
                    attribute.attname;
            END IF;

            IF has_column_privilege(
                'ajenda_assurance',
                relation.oid,
                attribute.attnum,
                'REFERENCES'
            ) THEN
                RAISE EXCEPTION
                    'Forbidden Assurance REFERENCES: %.%.%',
                    relation.nspname,
                    relation.relname,
                    attribute.attname;
            END IF;

            FOREACH privilege_name IN ARRAY ARRAY[
                'SELECT',
                'INSERT',
                'UPDATE',
                'REFERENCES'
            ]
            LOOP
                IF has_column_privilege(
                    'ajenda_assurance',
                    relation.oid,
                    attribute.attnum,
                    privilege_name || ' WITH GRANT OPTION'
                ) THEN
                    RAISE EXCEPTION
                        'Forbidden column grant delegation: %.%.%',
                        relation.nspname,
                        relation.relname,
                        attribute.attname;
                END IF;
            END LOOP;
        END LOOP;
    END LOOP;

    -- Assurance must not control application sequences.
    FOR relation IN
        SELECT c.oid, c.relname, n.nspname
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n
            ON n.oid = c.relnamespace
        WHERE c.relkind = 'S'
          AND left(n.nspname, 3) <> 'pg_'
          AND n.nspname <> 'information_schema'
    LOOP
        FOREACH privilege_name IN ARRAY ARRAY[
            'USAGE', 'SELECT', 'UPDATE'
        ]
        LOOP
            IF has_sequence_privilege(
                'ajenda_assurance',
                relation.oid,
                privilege_name
            ) THEN
                RAISE EXCEPTION
                    'Unexpected Assurance sequence access: %.%',
                    relation.nspname,
                    relation.relname;
            END IF;
        END LOOP;
    END LOOP;

    -- Do not silently revoke shared function permissions.
    -- Reject unqualified application security-definer exposure.
    FOR routine IN
        SELECT p.oid, p.proname, n.nspname
        FROM pg_catalog.pg_proc p
        JOIN pg_catalog.pg_namespace n
            ON n.oid = p.pronamespace
        WHERE p.prosecdef
          AND left(n.nspname, 3) <> 'pg_'
          AND n.nspname <> 'information_schema'
    LOOP
        IF has_schema_privilege(
            'ajenda_assurance',
            routine.nspname,
            'USAGE'
        ) AND has_function_privilege(
            'ajenda_assurance',
            routine.oid,
            'EXECUTE'
        ) THEN
            RAISE EXCEPTION
                'Unqualified Assurance security-definer access: %.%',
                routine.nspname,
                routine.proname;
        END IF;
    END LOOP;

    -- Reject explicit future relation privileges from default ACLs.
    IF EXISTS (
        SELECT 1
        FROM pg_catalog.pg_default_acl d
        CROSS JOIN LATERAL aclexplode(d.defaclacl) a
        WHERE d.defaclobjtype IN ('r', 'S')
          AND (
              d.defaclnamespace = 0
              OR d.defaclnamespace = (
                  SELECT oid
                  FROM pg_catalog.pg_namespace
                  WHERE nspname = 'public'
              )
          )
          AND a.grantee IN (
              0,
              (
                  SELECT oid
                  FROM pg_catalog.pg_roles
                  WHERE rolname = 'ajenda_assurance'
              )
          )
    ) THEN
        RAISE EXCEPTION
            'Unsafe future-object default ACL for Assurance';
    END IF;
END
$$;

COMMIT;
