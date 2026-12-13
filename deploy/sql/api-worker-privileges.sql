-- H052: full primary relation inventory, API/worker ACL test candidate.
-- Run only as authorized migration owner on an database migrated through Stripe receipt isolation (0052).
-- Not deployment-authorized until connected qualification passes.
-- Apply H052-vector-privileges.sql separately to the configured vector database.

BEGIN;

-- Runtime roles do not own sequences in this UUID/string-keyed inventory.
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public
FROM PUBLIC, ajenda_admin, ajenda_api, ajenda_worker;

ALTER DEFAULT PRIVILEGES FOR ROLE ajenda_migrator
    REVOKE ALL ON TABLES FROM ajenda_api, ajenda_worker;
ALTER DEFAULT PRIVILEGES FOR ROLE ajenda_migrator IN SCHEMA public
    REVOKE ALL ON TABLES FROM ajenda_api, ajenda_worker;
ALTER DEFAULT PRIVILEGES FOR ROLE ajenda_migrator
    REVOKE ALL ON SEQUENCES FROM ajenda_api, ajenda_worker;
ALTER DEFAULT PRIVILEGES FOR ROLE ajenda_migrator IN SCHEMA public
    REVOKE ALL ON SEQUENCES FROM ajenda_api, ajenda_worker;

REVOKE ALL PRIVILEGES ON TABLE
    public.customer_auth_sessions,
    public.oidc_login_intents,
    public.signup_attempt_log,
    public.tenant_members,
    public.audit_events,
    public.alembic_version,
    public.http_idempotency_receipts,
    public.assurance_snapshots,
    public.assurance_metric_state,
    public.email_send_idempotency_receipts,
    public.capabilities,
    public.capability_adapters,
    public.mission_plans,
    public.runtime_queue_dispatches,
    public.missions,
    public.execution_tasks,
    public.worker_leases,
    public.evidence_records,
    public.lineage_records,
    public.governance_events,
    public.execution_branches,
    public.workforce_fleets,
    public.user_workforce_agents,
    public.knowledge_qualification_records,
    public.knowledge_artifact_records,
    public.knowledge_change_proposals,
    public.mission_composition_proposals,
    public.outcome_reviews,
    public.retrieval_contracts,
    public.tenants,
    public.tenant_plans,
    public.tenant_usage,
    public.api_key_records,
    public.business_profiles,
    public.business_profile_suggestions,
    public.tenant_onboarding_states,
    public.member_onboarding_preferences,
    public.tenant_internal_records,
    public.provider_runtime_credentials,
    public.webhook_endpoints,
    public.webhook_deliveries,
    public.stripe_webhook_events
FROM PUBLIC, ajenda_admin, ajenda_api, ajenda_worker;

-- Remove residual column-level grants independently.
DO $$
DECLARE
    relation record;
    attribute record;
BEGIN
    FOR relation IN
        SELECT c.oid, c.relname
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n
            ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname IN (
              'customer_auth_sessions',
              'oidc_login_intents',
              'signup_attempt_log',
              'tenant_members',
              'audit_events',
              'alembic_version',
              'http_idempotency_receipts',
              'assurance_snapshots',
              'assurance_metric_state',
              'email_send_idempotency_receipts',
              'capabilities',
              'capability_adapters',
              'mission_plans',
              'runtime_queue_dispatches',
              'missions',
              'execution_tasks',
              'worker_leases',
              'evidence_records',
              'lineage_records',
              'governance_events',
              'execution_branches',
              'workforce_fleets',
              'user_workforce_agents',
              'knowledge_qualification_records',
              'knowledge_artifact_records',
              'knowledge_change_proposals',
              'mission_composition_proposals',
              'outcome_reviews',
              'retrieval_contracts',
              'tenants',
              'tenant_plans',
              'tenant_usage',
              'api_key_records',
              'business_profiles',
              'business_profile_suggestions',
              'tenant_onboarding_states',
              'member_onboarding_preferences',
              'tenant_internal_records',
              'provider_runtime_credentials',
              'webhook_endpoints',
              'webhook_deliveries',
              'stripe_webhook_events'
          )
    LOOP
        FOR attribute IN
            SELECT attname
            FROM pg_catalog.pg_attribute
            WHERE attrelid = relation.oid
              AND attnum > 0
              AND NOT attisdropped
        LOOP
            EXECUTE format(
                'REVOKE ALL PRIVILEGES (%I) ON TABLE public.%I
                 FROM PUBLIC, ajenda_admin, ajenda_api, ajenda_worker',
                attribute.attname,
                relation.relname
            );
        END LOOP;
    END LOOP;
END
$$;

GRANT SELECT, INSERT
    ON public.customer_auth_sessions
    TO ajenda_api;

GRANT UPDATE (revoked_at)
    ON public.customer_auth_sessions
    TO ajenda_api;

GRANT SELECT, INSERT
    ON public.oidc_login_intents
    TO ajenda_api;

GRANT UPDATE (consumed_at)
    ON public.oidc_login_intents
    TO ajenda_api;

GRANT SELECT, INSERT
    ON public.signup_attempt_log
    TO ajenda_api;

GRANT SELECT, INSERT
    ON public.tenant_members
    TO ajenda_api;

GRANT UPDATE (
    external_subject_id,
    status,
    verified_at,
    verification_token_hash,
    verification_expires_at,
    verification_delivery_status,
    updated_at
)
ON public.tenant_members TO ajenda_api;

GRANT SELECT, INSERT
    ON public.audit_events
    TO ajenda_api, ajenda_worker;

GRANT SELECT
    ON public.alembic_version
    TO ajenda_api, ajenda_worker;

-- Existing API IdempotencyMiddleware owns HTTP claim/replay receipts.
-- The repository removes expired receipts and releases abandoned claims.
-- Only the existing claim, renewal and completion fields may be updated.
GRANT SELECT, INSERT, DELETE
    ON public.http_idempotency_receipts
    TO ajenda_api;

GRANT UPDATE (
    request_fingerprint,
    owner_token,
    status,
    claim_expires_at,
    response_ciphertext,
    expires_at,
    updated_at
)
ON public.http_idempotency_receipts TO ajenda_api;

-- Existing observability routes consume Assurance-owned read models.
-- Do not alter Assurance's own persistence privileges here.
GRANT SELECT ON TABLE
    public.assurance_snapshots,
    public.assurance_metric_state
TO ajenda_api;

-- Worker tool.invoke uses tenant-bound sessions for SMTP and web.open_write.
-- Existing RLS is owned by migrations 0044 and 0051; no policy change here.
-- Generic release and pre-send SMTP release require DELETE; the repository
-- retains authority over the durable send fence and claim transitions.
GRANT SELECT, INSERT, DELETE
    ON public.email_send_idempotency_receipts
    TO ajenda_worker;

GRANT UPDATE (status, result_payload, error_detail, updated_at)
    ON public.email_send_idempotency_receipts
    TO ajenda_worker;

-- Existing API registry routes, mission bridge and vertical template provisioning.
-- Worker execution validation reads declarations; tenant/global RLS remains migration-owned.
GRANT SELECT, INSERT ON public.capabilities TO ajenda_api;
GRANT SELECT ON public.capabilities TO ajenda_worker;
GRANT UPDATE (
    description,
    supported_task_types,
    input_schema_hints,
    output_schema_hints,
    required_permissions,
    required_tools,
    risk_level,
    approval_requirements,
    evidence_expectations,
    execution_constraints,
    enabled,
    updated_at
) ON public.capabilities TO ajenda_api;

GRANT SELECT, INSERT ON public.capability_adapters TO ajenda_api;
GRANT SELECT ON public.capability_adapters TO ajenda_worker;
GRANT UPDATE (
    capability_id,
    capability_name,
    capability_version,
    supported_task_types,
    input_contract,
    output_contract,
    required_permissions,
    required_tools,
    execution_mode,
    risk_level,
    approval_requirements,
    evidence_expectations,
    timeout_retry_hints,
    idempotency_expectations,
    side_effect_classification,
    enabled,
    updated_at
) ON public.capability_adapters TO ajenda_api;

-- Mission planning routes and composition own durable plan creation and replacement.
GRANT SELECT, INSERT ON public.mission_plans TO ajenda_api;
GRANT UPDATE (status, metadata_json, updated_at)
    ON public.mission_plans TO ajenda_api;

-- Canonical execution admission creates dispatches in API and worker sessions.
-- After-commit publication, retry, recovery and cancellation preserve the row identity.
GRANT SELECT, INSERT ON public.runtime_queue_dispatches TO ajenda_api, ajenda_worker;
GRANT UPDATE (
    payload_json,
    status,
    attempt_count,
    next_attempt_at,
    last_error,
    published_at,
    cancelled_at,
    updated_at
) ON public.runtime_queue_dispatches TO ajenda_api, ajenda_worker;

-- Mission intake and vertical templates create and edit mission intent in the API.
-- Runtime lifecycle, review-hold reconciliation and rollup update shared state.
GRANT SELECT, INSERT ON public.missions TO ajenda_api;
GRANT SELECT ON public.missions TO ajenda_worker;
GRANT UPDATE (status, metadata_json, updated_at)
    ON public.missions TO ajenda_api, ajenda_worker;
GRANT UPDATE (objective, compliance_category, jurisdiction)
    ON public.missions TO ajenda_api;

-- API materializes tasks; both runtimes execute admission/recovery transitions.
-- Manual API recovery invokes the same RuntimeMaintainer as the worker.
GRANT SELECT, INSERT ON public.execution_tasks TO ajenda_api;
GRANT SELECT ON public.execution_tasks TO ajenda_worker;
GRANT UPDATE (status, metadata_json, requires_human_review, retry_count, updated_at)
    ON public.execution_tasks TO ajenda_api, ajenda_worker;

-- Worker creates and heartbeats leases. Authorized API recovery expires leases.
GRANT SELECT ON public.worker_leases TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.worker_leases TO ajenda_worker;
GRANT UPDATE (status, updated_at)
    ON public.worker_leases TO ajenda_api, ajenda_worker;
GRANT UPDATE (heartbeat_at) ON public.worker_leases TO ajenda_worker;

-- EvidenceRepository; API EvidenceUpdate; WorkerRuntimeService artifact reference enrichment.
GRANT SELECT ON public.evidence_records TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.evidence_records TO ajenda_api, ajenda_worker;
GRANT UPDATE (collection_status, summary, structured_payload, artifact_references, provenance_metadata, trust_signal, confidence, updated_at) ON public.evidence_records TO ajenda_api;
GRANT UPDATE (artifact_references, updated_at) ON public.evidence_records TO ajenda_worker;

-- LineageRecordRepository; WorkerRuntimeService; WorkforceProvisioner; BranchManager.
GRANT SELECT ON public.lineage_records TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.lineage_records TO ajenda_api, ajenda_worker;

-- GovernanceEventRepository; shared ExecutionCoordinator.
GRANT SELECT ON public.governance_events TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.governance_events TO ajenda_api, ajenda_worker;

-- BranchManager; API branch routes; runtime.transitions.
GRANT SELECT ON public.execution_branches TO ajenda_api;
GRANT INSERT ON public.execution_branches TO ajenda_api;
GRANT UPDATE (status) ON public.execution_branches TO ajenda_api;

-- WorkforceProvisioner; FleetManager; runtime.transitions.
GRANT SELECT ON public.workforce_fleets TO ajenda_api;
GRANT INSERT ON public.workforce_fleets TO ajenda_api;
GRANT UPDATE (status, updated_at) ON public.workforce_fleets TO ajenda_api;

-- WorkforceProvisioner; WorkforceCoordinator; runtime.transitions.
GRANT SELECT ON public.user_workforce_agents TO ajenda_api;
GRANT INSERT ON public.user_workforce_agents TO ajenda_api;
GRANT UPDATE (status, updated_at) ON public.user_workforce_agents TO ajenda_api;

-- KnowledgeRepository append-only ledger; worker knowledge actions; API knowledge consumers.
GRANT SELECT ON public.knowledge_qualification_records TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.knowledge_qualification_records TO ajenda_worker;

-- KnowledgeRepository append-only ledger; worker knowledge actions; API knowledge consumers.
GRANT SELECT ON public.knowledge_artifact_records TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.knowledge_artifact_records TO ajenda_worker;

-- KnowledgeChangeProposalRepository; API mission deliverable application.
GRANT SELECT ON public.knowledge_change_proposals TO ajenda_api;
GRANT INSERT ON public.knowledge_change_proposals TO ajenda_api;
GRANT UPDATE (status, superseded_by_proposal_id, rollback_of_proposal_id, provenance, updated_at) ON public.knowledge_change_proposals TO ajenda_api;

-- MissionCompositionProposalRepository.upsert/mark_superseded; API proposal store.
GRANT SELECT ON public.mission_composition_proposals TO ajenda_api;
GRANT INSERT ON public.mission_composition_proposals TO ajenda_api;
GRANT UPDATE (actor_id, interpretation_thread_id, instruction, normalized_instruction, interpreter_version, components_active, record_json, ready_to_start, failure_reason, restatement_requirement, recognized_clauses, unmatched_clauses, unresolved_fields, canonical_outcomes, send_policy_json, coverage_score, repeated_failure_count, superseded_proposal_id, superseding_proposal_id, status, updated_at) ON public.mission_composition_proposals TO ajenda_api;

-- API OutcomeReviewUpdate; WorkerRuntimeService creates draft review.
GRANT SELECT ON public.outcome_reviews TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.outcome_reviews TO ajenda_api, ajenda_worker;
GRANT UPDATE (materialization_reference, task_graph_reference, reviewed_success_criteria, evidence_references, review_status, review_decision, reviewer_source, review_summary, structured_findings, confidence, trust_signal, unresolved_gaps, recommended_next_actions, human_approval_required, human_approval_status, updated_at) ON public.outcome_reviews TO ajenda_api;

-- API RetrievalContractUpdate; worker retrieval actions.
GRANT SELECT ON public.retrieval_contracts TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.retrieval_contracts TO ajenda_api, ajenda_worker;
GRANT UPDATE (retrieval_request, retrieval_reason, retrieval_strategy, strategy_metadata, retrieval_filters, governance_constraints, memory_references, returned_memory_references, confidence, trust_signal, provenance_metadata, retrieval_status, superseded_by_retrieval_id, revocation_metadata, updated_at) ON public.retrieval_contracts TO ajenda_api;

-- TenantRepository; API lifecycle/billing/quota locks; worker tenant scheduler.
GRANT SELECT ON public.tenants TO ajenda_api;
GRANT INSERT ON public.tenants TO ajenda_api;
GRANT UPDATE (status, plan, stripe_customer_id, deleted_at, updated_at) ON public.tenants TO ajenda_api;
-- Worker scheduler and plan lookup; column set includes full ORM reads.
GRANT SELECT ON public.tenants TO ajenda_worker;

-- TenantRepository plan lookup; worker feature flags and webhook dispatch.
GRANT SELECT ON public.tenant_plans TO ajenda_api, ajenda_worker;

-- TenantRepository.increment_usage; QuotaEnforcement. Worker metering is a qualification assumption.
GRANT SELECT ON public.tenant_usage TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.tenant_usage TO ajenda_api, ajenda_worker;
GRANT UPDATE (missions_created, tasks_created, api_calls_count, agents_provisioned, updated_at) ON public.tenant_usage TO ajenda_api, ajenda_worker;

-- ApiKeyRepository; API key issue/revoke/bootstrap promotion.
GRANT SELECT ON public.api_key_records TO ajenda_api;
GRANT INSERT ON public.api_key_records TO ajenda_api;
GRANT UPDATE (revoked, revoked_at, updated_at) ON public.api_key_records TO ajenda_api;

-- BusinessProfileRepository; API profile review; worker retrieval and business context.
GRANT SELECT ON public.business_profiles TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.business_profiles TO ajenda_api;
GRANT UPDATE (status, approved_facts, provenance, updated_at) ON public.business_profiles TO ajenda_api;

-- BusinessProfileRepository; API suggestion review and rollback.
GRANT SELECT ON public.business_profile_suggestions TO ajenda_api;
GRANT INSERT ON public.business_profile_suggestions TO ajenda_api;
GRANT UPDATE (status, resolution, resolved_at) ON public.business_profile_suggestions TO ajenda_api;

-- TenantOnboardingRepository; OnboardingService completion.
GRANT SELECT ON public.tenant_onboarding_states TO ajenda_api;
GRANT INSERT ON public.tenant_onboarding_states TO ajenda_api;
GRANT UPDATE (completed_at, completed_by_member_id, updated_at) ON public.tenant_onboarding_states TO ajenda_api;

-- TenantOnboardingRepository.set_suppressed.
GRANT SELECT ON public.member_onboarding_preferences TO ajenda_api;
GRANT INSERT ON public.member_onboarding_preferences TO ajenda_api;
GRANT UPDATE (suppress_setup_prompt, suppressed_at, updated_at) ON public.member_onboarding_preferences TO ajenda_api;

-- TenantInternalRecordRepository.write_record; API profile sync and worker record tools.
GRANT SELECT ON public.tenant_internal_records TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.tenant_internal_records TO ajenda_api, ajenda_worker;
GRANT UPDATE (data_json, search_text, deleted, updated_at) ON public.tenant_internal_records TO ajenda_api, ajenda_worker;

-- ProviderRuntimeCredentialRepository; API management; worker runtime authority reads.
GRANT SELECT ON public.provider_runtime_credentials TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.provider_runtime_credentials TO ajenda_api;
GRANT UPDATE (provider, integration, credential_type, enabled, revoked, deleted, allowed_actions, allowed_side_effect_classes, trusted_destination_hosts, secret_ciphertext, updated_at) ON public.provider_runtime_credentials TO ajenda_api;

-- WebhookRepository; API registration/deletion; shared dispatch failure-disable path.
GRANT SELECT ON public.webhook_endpoints TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.webhook_endpoints TO ajenda_api;
GRANT UPDATE (is_active, updated_at) ON public.webhook_endpoints TO ajenda_api, ajenda_worker;
GRANT DELETE ON public.webhook_endpoints TO ajenda_api;

-- WebhookDispatchService._deliver; API replay and worker webhook actions.
GRANT SELECT ON public.webhook_deliveries TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.webhook_deliveries TO ajenda_api, ajenda_worker;
GRANT UPDATE (status, http_status_code, response_body, error_message, delivered_at) ON public.webhook_deliveries TO ajenda_api, ajenda_worker;

-- Stripe ingress remains API-owned. Worker reads require the migration-owned
-- role-specific receipt policies; never grant worker access on the old schema.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_class
        WHERE oid = 'public.stripe_webhook_events'::regclass
          AND relrowsecurity AND relforcerowsecurity
    ) OR (SELECT array_agg(policyname::text ORDER BY policyname::text)
          FROM pg_catalog.pg_policies
          WHERE schemaname = 'public' AND tablename = 'stripe_webhook_events')
          IS DISTINCT FROM ARRAY[
              'stripe_api_receipt_insert', 'stripe_api_receipt_read',
              'stripe_api_receipt_update', 'stripe_worker_settled_receipt_read'
          ]::text[] THEN
        RAISE EXCEPTION 'Stripe worker SELECT requires the qualified 0052 receipt policies';
    END IF;
END
$$;
GRANT SELECT ON public.stripe_webhook_events TO ajenda_api, ajenda_worker;
GRANT INSERT ON public.stripe_webhook_events TO ajenda_api;
GRANT UPDATE (outcome, tenant_id, detail, processed_at) ON public.stripe_webhook_events TO ajenda_api;

-- Verify sensitive authentication data and HTTP receipts are API-only.
DO $$
DECLARE
    relation_name text;
    role_name text;
    privilege_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY[
        'ajenda_worker',
        'ajenda_assurance'
    ]
    LOOP
        FOREACH relation_name IN ARRAY ARRAY[
            'customer_auth_sessions',
            'oidc_login_intents',
            'signup_attempt_log',
            'tenant_members',
            'http_idempotency_receipts'
        ]
        LOOP
            FOREACH privilege_name IN ARRAY ARRAY[
                'SELECT', 'INSERT', 'UPDATE', 'REFERENCES'
            ]
            LOOP
                IF has_any_column_privilege(
                    role_name,
                    'public.' || relation_name,
                    privilege_name
                ) THEN
                    RAISE EXCEPTION
                        'Forbidden authentication access: % % %',
                        role_name,
                        relation_name,
                        privilege_name;
                END IF;
            END LOOP;

            FOREACH privilege_name IN ARRAY ARRAY[
                'DELETE', 'TRUNCATE', 'TRIGGER'
            ]
            LOOP
                IF has_table_privilege(
                    role_name,
                    'public.' || relation_name,
                    privilege_name
                ) THEN
                    RAISE EXCEPTION
                        'Forbidden authentication authority: % % %',
                        role_name,
                        relation_name,
                        privilege_name;
                END IF;
            END LOOP;
        END LOOP;
    END LOOP;

    FOREACH role_name IN ARRAY ARRAY[
        'ajenda_api',
        'ajenda_worker'
    ]
    LOOP
        IF has_any_column_privilege(
            role_name,
            'public.audit_events',
            'UPDATE'
        ) OR has_table_privilege(
            role_name,
            'public.audit_events',
            'DELETE'
        ) OR has_table_privilege(
            role_name,
            'public.audit_events',
            'TRUNCATE'
        ) THEN
            RAISE EXCEPTION
                'Audit records must remain append-only: %',
                role_name;
        END IF;
    END LOOP;
END
$$;

COMMIT;
