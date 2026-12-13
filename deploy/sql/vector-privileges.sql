-- H052: vector database ACL test candidate.
-- Apply as migration owner after ensure_vector_schema on the actual vector DB.
-- If colocated, apply to the same isolated database as the primary ACL.
BEGIN;
REVOKE ALL PRIVILEGES ON TABLE public.ephemeral_memory_chunks
FROM PUBLIC, ajenda_admin, ajenda_api, ajenda_worker, ajenda_assurance;
DO $$
DECLARE attribute record;
BEGIN
    FOR attribute IN SELECT attname FROM pg_catalog.pg_attribute
        WHERE attrelid = 'public.ephemeral_memory_chunks'::regclass
          AND attnum > 0 AND NOT attisdropped
    LOOP
        EXECUTE format('REVOKE ALL PRIVILEGES (%I) ON TABLE public.ephemeral_memory_chunks FROM PUBLIC, ajenda_admin, ajenda_api, ajenda_worker, ajenda_assurance', attribute.attname);
    END LOOP;
END
$$;
-- Both configured runtime processes perform SELECT during vector startup.
GRANT SELECT ON public.ephemeral_memory_chunks TO ajenda_api, ajenda_worker;
-- Existing durable memory store upsert path; no DELETE demonstrated.
GRANT INSERT ON public.ephemeral_memory_chunks TO ajenda_worker;
GRANT UPDATE (mission_id, content, search_text, embedding_json, source, metadata_json, expires_at, updated_at)
ON public.ephemeral_memory_chunks TO ajenda_worker;
COMMIT;
