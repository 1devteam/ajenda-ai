"""Unified business job catalog for mission composition.

Jobs own canonical outcome IDs, typed dependencies, candidate actions, and completion
semantics. Natural-language aliases belong to the interpreter vocabulary only.
Jobs do not execute tools.
"""

from __future__ import annotations

from backend.services.mission_composition.contracts import (
    JOB_CATALOG_VERSION,
    BusinessJob,
    JobDependency,
    MissionIntent,
)

SALES_GTM_JOBS: tuple[BusinessJob, ...] = (
    BusinessJob(
        job_key="research.discover_prospects",
        display_name="Discover prospects",
        vertical_role="vertical.research",
        supported_outcomes=("research_prospects",),
        required_inputs=("target_industry_or_query",),
        produced_outputs=("prospect_candidates",),
        candidate_actions=("web.research", "web.search", "web.page_read", "sales.research", "crm.research"),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="optional",
        evidence_requirements=("action_result_evidence",),
        seed_brain_missions=("M3", "M10"),
    ),
    BusinessJob(
        job_key="research.verify_public_candidates",
        display_name="Verify public company identities",
        vertical_role="vertical.research",
        # Public identity verification is a separate outcome from contact discovery.
        # Resolver adds it only to public-source research; CRM source remains trusted
        # to its own records rather than acquiring an artificial web prerequisite.
        supported_outcomes=(),
        required_inputs=("prospect_candidates",),
        produced_outputs=("verified_prospect_candidates",),
        candidate_actions=("research.verify_public_candidates",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
        dependencies=(
            JobDependency(
                job_key="research.discover_prospects",
                kind="conditional",
                required_when_missing=("prospect_candidates",),
                satisfied_by=("explicit_company", "crm_record", "prior_artifact"),
            ),
        ),
        depends_on_jobs=(),
    ),
    BusinessJob(
        job_key="research.observe_sources",
        display_name="Observe contacts from sources",
        vertical_role="vertical.research",
        supported_outcomes=("observe_contacts",),
        required_inputs=("prospect_candidates",),
        # The verified company set is the terminal research artifact. Contact
        # observations remain an additional output for missions that request
        # them explicitly.
        produced_outputs=("verified_prospect_candidates", "observed_contacts"),
        candidate_actions=("research.observe_contacts",),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
        dependencies=(
            JobDependency(
                job_key="research.discover_prospects",
                kind="conditional",
                required_when_missing=("prospect_candidates",),
                satisfied_by=("explicit_company", "crm_record", "prior_artifact"),
            ),
        ),
        depends_on_jobs=(),
    ),
    BusinessJob(
        job_key="research.observe_web_page",
        display_name="Observe a web page",
        vertical_role="vertical.research",
        supported_outcomes=("observe_web_page",),
        required_inputs=("target_url", "observation_requirements"),
        produced_outputs=("web_page_observation",),
        candidate_actions=("web.browser_session",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="none",
        # Keep the job contract aligned with every typed field persisted by
        # ``web_page_observation``. These are proof requirements, not runtime
        # authority or an instruction to fabricate values.
        evidence_requirements=(
            "browser_step_trace",
            "source_url",
            "final_url",
            "extracted_observations",
            "observation_timestamp",
            "blocked_requests",
            "observation_satisfied",
        ),
    ),
    BusinessJob(
        job_key="research.verify_public_identity",
        display_name="Verify public company identity",
        vertical_role="vertical.research",
        supported_outcomes=("verify_public_identity",),
        required_inputs=("target_url", "expected_company", "industry", "location"),
        produced_outputs=("public_identity_observation",),
        candidate_actions=("research.verify_public_identity",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("identity_evidence", "source_url", "identity_status"),
    ),
    BusinessJob(
        job_key="research.synthesize_report",
        display_name="Synthesize research report",
        vertical_role="vertical.research",
        supported_outcomes=("synthesize_research_report",),
        required_inputs=("prospect_candidates",),
        produced_outputs=("research_report",),
        candidate_actions=("research.synthesize_report",),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
        dependencies=(JobDependency(job_key="research.discover_prospects", kind="hard"),),
        depends_on_jobs=("research.discover_prospects",),
    ),
    BusinessJob(
        job_key="operations.verify_runtime_controls",
        display_name="Verify runtime controls",
        vertical_role="vertical.operations",
        supported_outcomes=("verify_runtime_controls",),
        required_inputs=(),
        produced_outputs=("runtime_control_verification_package",),
        candidate_actions=("runtime.verify_controls",),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
    ),
    BusinessJob(
        job_key="analysis.evaluate_goal_progress",
        display_name="Evaluate goal progress",
        vertical_role="vertical.operations",
        supported_outcomes=("evaluate_goal_progress",),
        required_inputs=("goal",),
        produced_outputs=("goal_progress_evaluation",),
        candidate_actions=("analysis.evaluate_goal_progress",),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
    ),
    BusinessJob(
        job_key="intelligence.retrieve_knowledge",
        display_name="Retrieve current knowledge",
        vertical_role="vertical.research",
        # Optional decision support is planner/know-how selectable, not a
        # deterministic requirement of the observe_contacts outcome.
        supported_outcomes=(),
        # knowledge.retrieve_current builds a semantic query from MissionIntent;
        # it does not consume the concrete observed_contacts runtime artifact.
        required_inputs=(),
        produced_outputs=("retrieved_knowledge",),
        candidate_actions=("knowledge.retrieve_current",),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
        dependencies=(
            JobDependency(
                job_key="research.observe_sources",
                kind="hard",
            ),
        ),
        depends_on_jobs=(),
    ),
    BusinessJob(
        job_key="intelligence.retrieve_business_profile",
        display_name="Read approved business profile",
        vertical_role="vertical.research",
        supported_outcomes=("read_business_profile",),
        required_inputs=("profile_query",),
        produced_outputs=("business_profile_facts",),
        candidate_actions=("retrieval.hybrid_search",),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
    ),
    BusinessJob(
        job_key="business.review_income",
        display_name="Review income opportunities",
        vertical_role="vertical.research",
        supported_outcomes=("review_business_income",),
        required_inputs=("business_profile_facts",),
        produced_outputs=("business_review_report",),
        candidate_actions=("decision.recommend_next_action",),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
        dependencies=(JobDependency(job_key="intelligence.retrieve_business_profile", kind="hard"),),
        depends_on_jobs=("intelligence.retrieve_business_profile",),
    ),
    BusinessJob(
        job_key="intelligence.advise_next",
        display_name="Recommend next action",
        vertical_role="vertical.research",
        # The governed RevOps know-how owns this as optional decision support.
        supported_outcomes=(),
        required_inputs=("observed_contacts",),
        produced_outputs=("recommendation",),
        candidate_actions=("decision.recommend_next_action",),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
        dependencies=(
            JobDependency(
                job_key="research.observe_sources",
                kind="hard",
            ),
            JobDependency(
                job_key="intelligence.retrieve_knowledge",
                kind="optional",
            ),
        ),
        depends_on_jobs=(),
    ),
    BusinessJob(
        job_key="sales.research_context",
        display_name="Research against business context",
        vertical_role="vertical.sales",
        supported_outcomes=(),
        required_inputs=("prospect_candidates",),
        produced_outputs=("researched_prospects",),
        candidate_actions=("sales.research", "crm.research"),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="optional",
        evidence_requirements=("action_result_evidence",),
        # Only expand when prospect candidates are not already available.
        dependencies=(
            JobDependency(
                job_key="research.discover_prospects",
                kind="conditional",
                required_when_missing=("prospect_candidates", "recipient_context"),
                satisfied_by=("explicit_recipient", "crm_record", "prior_artifact"),
            ),
        ),
        depends_on_jobs=(),
        seed_brain_missions=("M10",),
    ),
    BusinessJob(
        job_key="sales.qualify_prospects",
        display_name="Qualify prospects",
        vertical_role="vertical.sales",
        supported_outcomes=("qualify_prospects",),
        required_inputs=("prospect_candidates", "observed_contacts"),
        produced_outputs=("qualified_prospects",),
        candidate_actions=("sales.qualify", "sales.score_lead"),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
        dependencies=(
            JobDependency(
                job_key="research.discover_prospects",
                kind="conditional",
                required_when_missing=("prospect_candidates",),
                satisfied_by=("explicit_company", "crm_record", "prior_artifact"),
            ),
            JobDependency(
                job_key="research.observe_sources",
                kind="conditional",
                required_when_missing=("observed_contacts",),
                satisfied_by=("explicit_email", "crm_record"),
            ),
        ),
        depends_on_jobs=(),
        seed_brain_missions=("M4", "M5"),
    ),
    BusinessJob(
        job_key="gtm.enrich_contacts",
        display_name="Enrich selected prospects",
        vertical_role="vertical.sales",
        supported_outcomes=("enrich_contacts",),
        required_inputs=("qualified_prospects", "prospect_candidates"),
        produced_outputs=("enriched_prospects",),
        candidate_actions=("gtm.lead_enrich",),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence",),
        dependencies=(
            JobDependency(
                job_key="sales.qualify_prospects",
                kind="conditional",
                required_when_missing=("qualified_prospects",),
                satisfied_by=("prospect_candidates", "explicit_company"),
            ),
        ),
        depends_on_jobs=(),
        seed_brain_missions=("M6",),
    ),
    BusinessJob(
        job_key="email.prepare_outreach",
        display_name="Prepare outreach drafts",
        vertical_role="vertical.email",
        supported_outcomes=("prepare_outreach",),
        required_inputs=("recipient_context",),
        produced_outputs=("introduction_drafts",),
        candidate_actions=("gtm.email_draft", "sales.draft_followup"),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="none",
        approval_policy="review_before_external",
        evidence_requirements=("action_result_evidence", "draft_artifact"),
        # Expand discovery/enrich only when recipient context is missing.
        dependencies=(
            JobDependency(
                job_key="gtm.enrich_contacts",
                kind="conditional",
                required_when_missing=("recipient_context", "enriched_prospects"),
                satisfied_by=("explicit_recipient", "explicit_email", "crm_record"),
            ),
            JobDependency(
                job_key="sales.qualify_prospects",
                kind="conditional",
                required_when_missing=("recipient_context", "qualified_prospects"),
                satisfied_by=("explicit_recipient", "explicit_email", "crm_record"),
            ),
            JobDependency(
                job_key="research.discover_prospects",
                kind="conditional",
                required_when_missing=("recipient_context", "prospect_candidates"),
                satisfied_by=("explicit_recipient", "explicit_email", "crm_record", "explicit_company"),
            ),
        ),
        depends_on_jobs=(),
        seed_brain_missions=("M7", "M8"),
    ),
    BusinessJob(
        job_key="email.deliver_outreach",
        display_name="Deliver outreach",
        vertical_role="vertical.email",
        supported_outcomes=("send_outreach",),
        required_inputs=("introduction_drafts",),
        produced_outputs=("sent_messages",),
        candidate_actions=("gtm.email_send",),
        risk_level="high",
        maturity="runtime_bound",
        credential_policy="required",
        approval_policy="always_review",
        evidence_requirements=("action_result_evidence",),
        dependencies=(
            JobDependency(
                job_key="email.prepare_outreach",
                kind="hard",
            ),
        ),
        depends_on_jobs=("email.prepare_outreach",),
        seed_brain_missions=("M11",),
    ),
    BusinessJob(
        job_key="email.read_messages",
        display_name="Read Gmail messages",
        vertical_role="vertical.email",
        supported_outcomes=("read_email",),
        required_inputs=("email_query",),
        produced_outputs=("email_messages",),
        candidate_actions=("gtm.email_check",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="required",
        evidence_requirements=("action_result_evidence",),
    ),
    BusinessJob(
        job_key="crm.read_records",
        display_name="Read HubSpot CRM records",
        vertical_role="vertical.sales",
        supported_outcomes=("read_crm",),
        required_inputs=("crm_query",),
        produced_outputs=("crm_records",),
        candidate_actions=("sales.research",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="required",
        evidence_requirements=("action_result_evidence",),
    ),
    BusinessJob(
        job_key="crm.query_salesforce",
        display_name="Query Salesforce records",
        vertical_role="vertical.sales",
        supported_outcomes=("query_salesforce",),
        required_inputs=("soql_query",),
        produced_outputs=("salesforce_records",),
        candidate_actions=("salesforce.soql_read",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="required",
        evidence_requirements=("action_result_evidence",),
    ),
    BusinessJob(
        job_key="crm.internal_persistence",
        display_name="Persist prospects to Ajenda internal CRM",
        vertical_role="vertical.sales",
        supported_outcomes=("persist_internal_crm",),
        required_inputs=("qualified_prospects", "observed_contacts"),
        produced_outputs=("internal_crm_records",),
        candidate_actions=("record.write",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("action_result_evidence", "readback_evidence"),
        dependencies=(
            JobDependency(job_key="research.discover_prospects", kind="hard"),
            JobDependency(job_key="research.observe_sources", kind="hard"),
            JobDependency(job_key="sales.qualify_prospects", kind="hard"),
        ),
        depends_on_jobs=("research.discover_prospects", "research.observe_sources", "sales.qualify_prospects"),
    ),
    BusinessJob(
        job_key="crm.pipeline_maintenance",
        display_name="Pipeline maintenance",
        vertical_role="vertical.sales",
        supported_outcomes=("update_crm",),
        required_inputs=("qualified_prospects",),
        produced_outputs=("pipeline_records",),
        # CRM-update outcomes require the connector-bound upsert. A local aggregate
        # record cannot truthfully represent per-prospect CRM persistence.
        candidate_actions=("gtm.crm_upsert",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="required",
        evidence_requirements=("action_result_evidence",),
        dependencies=(
            JobDependency(
                job_key="research.discover_prospects",
                kind="conditional",
                required_when_missing=("qualified_prospects",),
                # Industry/location market labels are not concrete CRM records.
                # Only an explicit company name or existing CRM id satisfies without discovery.
                satisfied_by=("named_company", "crm_record"),
            ),
            JobDependency(
                job_key="sales.qualify_prospects",
                kind="conditional",
                required_when_missing=("qualified_prospects",),
                satisfied_by=("named_company", "crm_record", "prospect_candidates", "observed_contacts"),
            ),
            JobDependency(
                job_key="research.observe_sources",
                kind="conditional",
                required_when_missing=("observed_contacts",),
                satisfied_by=("explicit_email", "crm_record"),
            ),
        ),
        depends_on_jobs=(),
        seed_brain_missions=("M9",),
    ),
    BusinessJob(
        job_key="ops.calendar_briefing",
        display_name="Calendar briefing",
        vertical_role="vertical.planning",
        supported_outcomes=("read_calendar",),
        required_inputs=(),
        produced_outputs=("calendar_events",),
        # Google is the real path; local calendar.read is proof-only and not preferred.
        candidate_actions=("google_calendar.events_read",),
        risk_level="low",
        maturity="runtime_bound",
        credential_policy="required",
        evidence_requirements=("action_result_evidence",),
    ),
    BusinessJob(
        job_key="ops.linkedin_profile_read",
        display_name="Read LinkedIn profile",
        vertical_role="vertical.ops",
        supported_outcomes=("read_linkedin",),
        required_inputs=(),
        produced_outputs=("linkedin_profile",),
        candidate_actions=("linkedin.profile_read",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="required",
        evidence_requirements=("action_result_evidence",),
    ),
    BusinessJob(
        job_key="ops.github_repo_read",
        display_name="Read GitHub repository",
        vertical_role="vertical.ops",
        supported_outcomes=("read_github",),
        required_inputs=("github_owner_repo",),
        produced_outputs=("github_repo_metadata",),
        candidate_actions=("github.repo_read",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="required",
        evidence_requirements=("action_result_evidence",),
    ),
    BusinessJob(
        job_key="ops.google_contacts_read",
        display_name="Read Google Contacts",
        vertical_role="vertical.ops",
        supported_outcomes=("read_contacts",),
        required_inputs=(),
        produced_outputs=("contact_records",),
        # Runtime path is provider.external_read against People API (see connector_capabilities).
        candidate_actions=("provider.external_read",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="required",
        evidence_requirements=("action_result_evidence",),
    ),
    # Publish is fully job-bound with external-publish side effects (not stranded).
    BusinessJob(
        job_key="gtm.publish_content",
        display_name="Publish social content",
        vertical_role="vertical.gtm",
        supported_outcomes=("publish_content",),
        required_inputs=("publish_payload",),
        produced_outputs=("published_content",),
        candidate_actions=("gtm.social_publish",),
        risk_level="high",
        maturity="runtime_bound",
        credential_policy="required",
        approval_policy="always_review",
        evidence_requirements=("action_result_evidence",),
        # "Post the results" expands research; standalone post copy does not.
        dependencies=(
            JobDependency(
                job_key="research.discover_prospects",
                kind="conditional",
                required_when_missing=("publish_payload", "standalone_publish_content"),
                satisfied_by=("standalone_publish_content",),
            ),
        ),
        depends_on_jobs=(),
    ),
)

ACCOUNTING_JOBS: tuple[BusinessJob, ...] = (
    BusinessJob(
        job_key="accounting.read_revenue",
        display_name="Read revenue information",
        vertical_role="vertical.finance",
        supported_outcomes=("read_revenue",),
        required_inputs=(),
        produced_outputs=("revenue_records",),
        candidate_actions=("vertical.finance.sync_revenue",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="optional",
        evidence_requirements=("action_result_evidence",),
    ),
    BusinessJob(
        job_key="accounting.prepare_reconciliation",
        display_name="Prepare reconciliation",
        vertical_role="vertical.finance",
        supported_outcomes=("prepare_reconciliation",),
        required_inputs=("revenue_records",),
        produced_outputs=("reconciliation_package",),
        candidate_actions=("vertical.finance.prepare_reconciliation",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="optional",
        evidence_requirements=("document_artifact",),
        dependencies=(JobDependency(job_key="accounting.read_revenue", kind="hard"),),
        depends_on_jobs=("accounting.read_revenue",),
    ),
    BusinessJob(
        job_key="accounting.prepare_invoice_drafts",
        display_name="Prepare invoice drafts",
        vertical_role="vertical.finance",
        supported_outcomes=("prepare_invoice_drafts",),
        required_inputs=("revenue_records",),
        produced_outputs=("invoice_drafts",),
        candidate_actions=("vertical.finance.prepare_invoice_drafts",),
        risk_level="medium",
        maturity="runtime_bound",
        credential_policy="none",
        evidence_requirements=("document_artifact",),
        dependencies=(JobDependency(job_key="accounting.read_revenue", kind="hard"),),
        depends_on_jobs=("accounting.read_revenue",),
    ),
)

BUSINESS_JOB_CATALOG: tuple[BusinessJob, ...] = SALES_GTM_JOBS + ACCOUNTING_JOBS
BUSINESS_JOBS_BY_KEY: dict[str, BusinessJob] = {job.job_key: job for job in BUSINESS_JOB_CATALOG}


def get_business_job(job_key: str) -> BusinessJob:
    try:
        return BUSINESS_JOBS_BY_KEY[job_key]
    except KeyError as exc:
        raise ValueError(f"unknown business job_key: {job_key}") from exc


def list_business_jobs(*, maturity: str | None = None) -> tuple[BusinessJob, ...]:
    if maturity is None:
        return BUSINESS_JOB_CATALOG
    return tuple(job for job in BUSINESS_JOB_CATALOG if job.maturity == maturity)


def job_catalog_version() -> str:
    return JOB_CATALOG_VERSION


def report_uses_internal_crm(intent: MissionIntent | None) -> bool:
    """Recognize the exclusive internal-record report lane from typed meaning."""
    return bool(
        intent is not None
        and "internal_crm_source" in intent.context_requirements
        and "read_crm" in intent.requested_outcomes
        and "research_prospects" not in intent.requested_outcomes
    )


def report_uses_mail_requests(intent: MissionIntent | None) -> bool:
    return bool(
        intent
        and "mail_request_summary" in intent.context_requirements
        and "read_email" in intent.requested_outcomes
        and set(intent.requested_outcomes) <= {"read_email", "synthesize_research_report"}
    )


def report_uses_calendar_conflicts(intent: MissionIntent | None) -> bool:
    return bool(
        intent
        and "calendar_conflict_summary" in intent.context_requirements
        and set(intent.requested_outcomes) == {"read_calendar", "synthesize_research_report"}
    )


def report_uses_joint_commitments(intent: MissionIntent | None) -> bool:
    return bool(
        intent
        and "joint_commitment_summary" in intent.context_requirements
        and set(intent.requested_outcomes) == {"read_email", "read_calendar", "synthesize_research_report"}
    )


def draft_uses_existing_prospects(intent: MissionIntent | None) -> bool:
    return bool(
        intent
        and "existing_prospect_followup" in intent.context_requirements
        and set(intent.requested_outcomes) == {"read_crm", "prepare_outreach"}
        and intent.send_policy.mode == "forbid"
    )


def crm_uses_observed_contact_destination(intent: MissionIntent | None) -> bool:
    """Honor the interpreted explicit contacts destination, not arbitrary CRM saves."""
    return bool(
        intent
        and "crm_contact_destination" in intent.context_requirements
        and {"research_prospects", "observe_contacts", "update_crm"} <= set(intent.requested_outcomes)
        and not ({"internal_crm_source", "hubspot_source"} & set(intent.context_requirements))
    )


def job_for_intent(job: BusinessJob, intent: MissionIntent | None) -> BusinessJob:
    """Specialize existing report input/dependency contract, not runtime authority."""
    if job.job_key == "crm.read_records" and draft_uses_existing_prospects(intent):
        return job.model_copy(
            update={
                "display_name": "Read stored active CRM prospect contacts",
                "candidate_actions": ("record.search",),
                "credential_policy": "none",
            }
        )
    if job.job_key == "email.prepare_outreach" and draft_uses_existing_prospects(intent):
        return job.model_copy(
            update={
                "display_name": "Draft follow-ups for existing stored prospects",
                "required_inputs": ("crm_records",),
                "candidate_actions": ("sales.draft_followup",),
                "dependencies": (JobDependency(job_key="crm.read_records", kind="hard"),),
                "depends_on_jobs": ("crm.read_records",),
            }
        )
    if (
        job.job_key == "email.prepare_outreach"
        and intent is not None
        and "inbox_draft_scope" in intent.context_requirements
    ):
        # Preserve requested drafting as a catalog gap. The existing pitch-email
        # handler and prospect artifact are not a Gmail reply contract.
        return job.model_copy(
            update={
                "display_name": "Prepare inbox-based draft (delivery contract unavailable)",
                "maturity": "catalog_only",
                "required_inputs": ("email_messages",),
                "candidate_actions": (),
                "dependencies": (JobDependency(job_key="email.read_messages", kind="hard"),),
                "depends_on_jobs": ("email.read_messages",),
            }
        )
    if job.job_key == "crm.pipeline_maintenance" and crm_uses_observed_contact_destination(intent):
        assert intent is not None
        jobs: tuple[str, ...] = ("research.verify_public_candidates", "research.observe_sources")
        artifacts: tuple[str, ...] = ("verified_prospect_candidates", "observed_contacts")
        if "qualify_prospects" in intent.requested_outcomes:
            jobs += ("sales.qualify_prospects",)
            artifacts += ("qualified_prospects",)
        return job.model_copy(
            update={
                "required_inputs": artifacts,
                "dependencies": tuple(JobDependency(job_key=key, kind="hard") for key in jobs),
                "depends_on_jobs": jobs,
            }
        )
    if (
        job.job_key == "crm.pipeline_maintenance"
        and intent is not None
        and "research_prospects" in intent.requested_outcomes
        and not ({"internal_crm_source", "hubspot_source"} & set(intent.context_requirements))
    ):
        qualified = "qualify_prospects" in intent.requested_outcomes
        producer = "sales.qualify_prospects" if qualified else "research.verify_public_candidates"
        return job.model_copy(
            update={
                "required_inputs": ("qualified_prospects" if qualified else "verified_prospect_candidates",),
                "dependencies": (JobDependency(job_key=producer, kind="hard"),),
                "depends_on_jobs": (producer,),
            }
        )
    if job.job_key == "research.synthesize_report" and report_uses_joint_commitments(intent):
        return job.model_copy(
            update={
                "display_name": "Reconcile email and calendar commitment evidence",
                "required_inputs": ("email_messages", "calendar_events"),
                "dependencies": (
                    JobDependency(job_key="email.read_messages", kind="hard"),
                    JobDependency(job_key="ops.calendar_briefing", kind="hard"),
                ),
                "depends_on_jobs": ("email.read_messages", "ops.calendar_briefing"),
            }
        )
    if job.job_key == "research.synthesize_report" and report_uses_calendar_conflicts(intent):
        return job.model_copy(
            update={
                "display_name": "Summarize scheduling conflicts",
                "required_inputs": ("calendar_events",),
                "dependencies": (JobDependency(job_key="ops.calendar_briefing", kind="hard"),),
                "depends_on_jobs": ("ops.calendar_briefing",),
            }
        )
    if job.job_key == "research.synthesize_report" and report_uses_mail_requests(intent):
        return job.model_copy(
            update={
                "display_name": "Summarize outstanding email requests",
                "required_inputs": ("email_messages",),
                "dependencies": (JobDependency(job_key="email.read_messages", kind="hard"),),
                "depends_on_jobs": ("email.read_messages",),
            }
        )
    if job.job_key == "research.synthesize_report" and report_uses_internal_crm(intent):
        return job.model_copy(
            update={
                "required_inputs": ("crm_records",),
                "dependencies": (JobDependency(job_key="crm.read_records", kind="hard"),),
                "depends_on_jobs": ("crm.read_records",),
            }
        )
    return job
