-- Assurance is an independent observer, not a runtime authority.
-- Execute as the authorized migration owner after schema migration.

BEGIN;

REVOKE ALL PRIVILEGES ON ALL TABLES
    IN SCHEMA public FROM ajenda_assurance;

REVOKE ALL PRIVILEGES ON ALL SEQUENCES
    IN SCHEMA public FROM ajenda_assurance;

-- Remove stale column-level grants independently of table grants.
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

-- Reject inherited, PUBLIC, ownership or residual column privileges
-- that could permit unauthorized application-state mutations.
DO $$
DECLARE
    relation record;
BEGIN
    FOR relation IN
        SELECT c.oid, c.relname
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n
            ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relkind IN ('r', 'p')
    LOOP
        IF relation.relname NOT IN (
            'assurance_snapshots',
            'assurance_metric_state'
        ) AND (
            has_any_column_privilege(
                'ajenda_assurance', relation.oid, 'INSERT'
            )
            OR has_any_column_privilege(
                'ajenda_assurance', relation.oid, 'UPDATE'
            )
        ) THEN
            RAISE EXCEPTION
                'Unauthorized Assurance write permission: %',
                relation.relname;
        END IF;

        IF has_table_privilege(
            'ajenda_assurance', relation.oid, 'DELETE'
        ) OR has_table_privilege(
            'ajenda_assurance', relation.oid, 'TRUNCATE'
        ) OR has_table_privilege(
            'ajenda_assurance', relation.oid, 'TRIGGER'
        ) THEN
            RAISE EXCEPTION
                'Unauthorized Assurance table authority: %',
                relation.relname;
        END IF;

        IF relation.relname NOT IN (
            'tenants',
            'alembic_version',
            'missions',
            'execution_tasks',
            'worker_leases',
            'lineage_records',
            'evidence_records',
            'audit_events',
            'assurance_snapshots',
            'assurance_metric_state'
        ) AND has_any_column_privilege(
            'ajenda_assurance', relation.oid, 'SELECT'
        ) THEN
            RAISE EXCEPTION
                'Unauthorized Assurance read permission: %',
                relation.relname;
        END IF;
    END LOOP;

    IF has_any_column_privilege(
        'ajenda_assurance',
        'public.assurance_snapshots',
        'UPDATE'
    ) THEN
        RAISE EXCEPTION 'Assurance snapshots must remain append-only';
    END IF;

    IF has_table_privilege(
        'ajenda_assurance', 'public.tenants', 'SELECT'
    ) THEN
        RAISE EXCEPTION 'Assurance tenant access must be column-scoped';
    END IF;
END
$$;

COMMIT;
