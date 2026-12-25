"""Typed composition artifact schemas and structural payload validation.

Schemas describe the fields an artifact contract guarantees when that artifact is
materialized. The shared validator is used by runtime completion and the descriptive
deliverable read model. Schemas do not select jobs, grant execution authority, or
claim that an artifact has actually been produced.
"""

from __future__ import annotations

from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from backend.services.mission_composition.deliverable_contract import DeliverableFieldKey
from backend.services.mission_composition.job_catalog import BUSINESS_JOBS_BY_KEY
from backend.services.plugins.contracts import (
    company_attribute_observations,
    company_collection_attribute_scope,
    company_contacts_observed,
    partition_company_attribute_matches,
)


class ArtifactFieldProjection(BaseModel):
    """One guaranteed projection from an artifact into a deliverable field."""

    model_config = ConfigDict(extra="forbid")

    deliverable_field: DeliverableFieldKey
    json_path: str = Field(min_length=1, max_length=240)
    scope: Literal["per_item", "whole_artifact"]
    required_when_item_exists: bool = True


class CompositionArtifactSchema(BaseModel):
    """Declarative field contract for one composition artifact."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    artifact_key: str = Field(min_length=1, max_length=120)
    producer_job: str = Field(min_length=1, max_length=160)
    fields: tuple[ArtifactFieldProjection, ...] = Field(min_length=1, max_length=30)
    grants_execution_authority: Literal[False] = False


PROSPECT_CANDIDATES_SCHEMA = CompositionArtifactSchema(
    artifact_key="prospect_candidates",
    producer_job="research.discover_prospects",
    fields=(
        ArtifactFieldProjection(
            deliverable_field="company_name",
            json_path="$[].company",
            scope="per_item",
            # Discovery payloads persisted before the company-name projection
            # was formalized remain readable; a request for the field still
            # fails closed when the value is absent.
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(
            deliverable_field="website",
            json_path="$[].website",
            scope="per_item",
        ),
        ArtifactFieldProjection(
            deliverable_field="product_description",
            json_path="$[].product_description",
            scope="per_item",
        ),
        ArtifactFieldProjection(
            deliverable_field="research_summary",
            json_path="$[].research_summary",
            scope="per_item",
        ),
        ArtifactFieldProjection(
            deliverable_field="sources",
            json_path="$[].sources",
            scope="per_item",
        ),
        ArtifactFieldProjection(
            deliverable_field="research_source",
            json_path="$[].source",
            scope="per_item",
            # Source partitioning was added after the original discovery
            # artifact contract; historical rows remain readable.
            required_when_item_exists=False,
        ),
    ),
)

OBSERVED_CONTACTS_SCHEMA = CompositionArtifactSchema(
    artifact_key="observed_contacts",
    producer_job="research.observe_sources",
    fields=(
        ArtifactFieldProjection(
            deliverable_field="sources",
            json_path="$[].sources",
            scope="per_item",
        ),
    ),
)

VERIFIED_PROSPECT_CANDIDATES_SCHEMA = CompositionArtifactSchema(
    artifact_key="verified_prospect_candidates",
    producer_job="research.observe_sources",
    fields=(
        ArtifactFieldProjection(
            deliverable_field="company_name",
            json_path="$[].company",
            scope="per_item",
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(deliverable_field="website", json_path="$[].website", scope="per_item"),
        ArtifactFieldProjection(
            deliverable_field="services", json_path="$[].services", scope="per_item", required_when_item_exists=False
        ),
        ArtifactFieldProjection(
            deliverable_field="product_description", json_path="$[].product_description", scope="per_item"
        ),
        ArtifactFieldProjection(
            deliverable_field="research_summary", json_path="$[].research_summary", scope="per_item"
        ),
        ArtifactFieldProjection(deliverable_field="sources", json_path="$[].sources", scope="per_item"),
        ArtifactFieldProjection(
            deliverable_field="research_source",
            json_path="$[].source",
            scope="per_item",
            required_when_item_exists=False,
        ),
    ),
)

PUBLIC_IDENTITY_OBSERVATION_SCHEMA = CompositionArtifactSchema(
    artifact_key="public_identity_observation",
    producer_job="research.verify_public_identity",
    fields=(
        ArtifactFieldProjection(
            deliverable_field="expected_company", json_path="$.expected_company", scope="whole_artifact"
        ),
        ArtifactFieldProjection(
            deliverable_field="expected_industry", json_path="$.expected_industry", scope="whole_artifact"
        ),
        ArtifactFieldProjection(
            deliverable_field="expected_location", json_path="$.expected_location", scope="whole_artifact"
        ),
        ArtifactFieldProjection(
            deliverable_field="identity_status", json_path="$.identity_status", scope="whole_artifact"
        ),
        ArtifactFieldProjection(
            deliverable_field="identity_evidence_urls", json_path="$.identity_evidence_urls", scope="whole_artifact"
        ),
        ArtifactFieldProjection(
            deliverable_field="identity_match_reasons", json_path="$.identity_match_reasons", scope="whole_artifact"
        ),
        ArtifactFieldProjection(
            deliverable_field="identity_match_evidence",
            json_path="$.identity_match_evidence",
            scope="whole_artifact",
            # Added after the original artifact contract; old persisted
            # observations remain structurally readable, while new missions
            # requesting this field still fail closed when it is absent.
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(deliverable_field="identity_gaps", json_path="$.identity_gaps", scope="whole_artifact"),
        ArtifactFieldProjection(deliverable_field="source_url", json_path="$.source_url", scope="whole_artifact"),
        ArtifactFieldProjection(deliverable_field="final_url", json_path="$.final_url", scope="whole_artifact"),
        ArtifactFieldProjection(deliverable_field="title", json_path="$.title", scope="whole_artifact"),
    ),
)

QUALIFIED_PROSPECTS_SCHEMA = CompositionArtifactSchema(
    artifact_key="qualified_prospects",
    producer_job="sales.qualify_prospects",
    fields=(
        ArtifactFieldProjection(
            deliverable_field="company_name",
            json_path="$[].company",
            scope="per_item",
        ),
        ArtifactFieldProjection(
            # CRM-backed qualification preserves the source website. Keep the
            # field optional for historical qualification artifacts that were
            # produced before this projection was declared.
            deliverable_field="website",
            json_path="$[].website",
            scope="per_item",
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(
            deliverable_field="qualification_score",
            json_path="$[].score",
            scope="per_item",
        ),
        ArtifactFieldProjection(
            deliverable_field="qualification_reasons",
            json_path="$[].reasons",
            scope="per_item",
        ),
        ArtifactFieldProjection(
            deliverable_field="qualification_dimensions",
            json_path="$[].qualification_dimensions",
            scope="per_item",
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(
            deliverable_field="qualification_evidence",
            json_path="$[].qualification_evidence",
            scope="per_item",
        ),
        ArtifactFieldProjection(
            # "Supporting evidence" is the operator-facing name for the
            # typed qualification evidence emitted by the qualifier.
            deliverable_field="supporting_evidence",
            json_path="$[].qualification_evidence",
            scope="per_item",
        ),
        ArtifactFieldProjection(
            deliverable_field="disqualifiers",
            json_path="$[].disqualifiers",
            scope="per_item",
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(
            deliverable_field="recommended_next_action",
            json_path="$[].recommended_next_action",
            scope="per_item",
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(
            deliverable_field="ajenda_relevance",
            json_path="$[].ajenda_relevance",
            scope="per_item",
        ),
    ),
)

REVENUE_RECORDS_SCHEMA = CompositionArtifactSchema(
    artifact_key="revenue_records",
    producer_job="accounting.read_revenue",
    fields=(
        ArtifactFieldProjection(deliverable_field="revenue_amount", json_path="$[].amount", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="revenue_currency", json_path="$[].currency", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="revenue_source", json_path="$[].source", scope="per_item"),
    ),
)

BUSINESS_REVIEW_REPORT_SCHEMA = CompositionArtifactSchema(
    artifact_key="business_review_report",
    producer_job="business.review_income",
    fields=(
        ArtifactFieldProjection(
            deliverable_field="research_summary",
            json_path="$.income_opportunities",
            scope="whole_artifact",
        ),
        ArtifactFieldProjection(
            deliverable_field="income_opportunities",
            json_path="$.income_opportunities",
            scope="whole_artifact",
        ),
        ArtifactFieldProjection(
            deliverable_field="supporting_evidence",
            json_path="$.supporting_evidence",
            scope="whole_artifact",
        ),
        ArtifactFieldProjection(
            deliverable_field="estimated_business_impact",
            json_path="$.estimated_business_impact",
            scope="whole_artifact",
        ),
        ArtifactFieldProjection(
            deliverable_field="confidence",
            json_path="$.confidence",
            scope="whole_artifact",
        ),
        ArtifactFieldProjection(
            deliverable_field="assumptions",
            json_path="$.assumptions",
            scope="whole_artifact",
        ),
        ArtifactFieldProjection(
            deliverable_field="limitations",
            json_path="$.evidence_gaps",
            scope="whole_artifact",
        ),
        ArtifactFieldProjection(
            deliverable_field="missing_information",
            json_path="$.evidence_gaps",
            scope="whole_artifact",
        ),
    ),
)

WEB_PAGE_OBSERVATION_SCHEMA = CompositionArtifactSchema(
    artifact_key="web_page_observation",
    producer_job="research.observe_web_page",
    fields=(
        ArtifactFieldProjection(deliverable_field="source_url", json_path="$.source_url", scope="whole_artifact"),
        ArtifactFieldProjection(deliverable_field="final_url", json_path="$.final_url", scope="whole_artifact"),
        ArtifactFieldProjection(deliverable_field="title", json_path="$.title", scope="whole_artifact"),
        ArtifactFieldProjection(
            deliverable_field="extracted_observations",
            json_path="$.extracted_observations",
            scope="whole_artifact",
        ),
        ArtifactFieldProjection(
            deliverable_field="observation_timestamp",
            json_path="$.observation_timestamp",
            scope="whole_artifact",
        ),
        ArtifactFieldProjection(deliverable_field="browser_trace", json_path="$.browser_trace", scope="whole_artifact"),
        ArtifactFieldProjection(
            deliverable_field="blocked_requests", json_path="$.blocked_requests", scope="whole_artifact"
        ),
        ArtifactFieldProjection(
            deliverable_field="observation_satisfied",
            json_path="$.observation_satisfied",
            scope="whole_artifact",
        ),
    ),
)

GOAL_PROGRESS_EVALUATION_SCHEMA = CompositionArtifactSchema(
    artifact_key="goal_progress_evaluation",
    producer_job="analysis.evaluate_goal_progress",
    fields=(
        ArtifactFieldProjection(deliverable_field="goal_status", json_path="$.status", scope="whole_artifact"),
        # ``confidence`` is the generic user-facing field name; retain the
        # goal_confidence alias for callers that request it explicitly.
        ArtifactFieldProjection(deliverable_field="confidence", json_path="$.confidence", scope="whole_artifact"),
        ArtifactFieldProjection(deliverable_field="goal_confidence", json_path="$.confidence", scope="whole_artifact"),
        ArtifactFieldProjection(
            deliverable_field="kpi_evaluations", json_path="$.kpi_evaluations", scope="whole_artifact"
        ),
        ArtifactFieldProjection(deliverable_field="progress_gaps", json_path="$.progress_gaps", scope="whole_artifact"),
        ArtifactFieldProjection(deliverable_field="evidence_gaps", json_path="$.evidence_gaps", scope="whole_artifact"),
        ArtifactFieldProjection(
            deliverable_field="evaluation_explanations", json_path="$.explanations", scope="whole_artifact"
        ),
    ),
)

# RevOps stage contracts are deliberately declared against the shapes emitted
# by the governed local actions.  They make research/enrichment/draft/CRM
# lineage inspectable without treating a projection as runtime authority.
RESEARCHED_PROSPECTS_SCHEMA = CompositionArtifactSchema(
    artifact_key="researched_prospects",
    producer_job="sales.research_context",
    fields=(
        ArtifactFieldProjection(deliverable_field="crm_matches", json_path="$[].crm_matches", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="research_notes", json_path="$[].research_notes", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="research_source", json_path="$[].research_source", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="research_status", json_path="$[].research_real", scope="per_item"),
        ArtifactFieldProjection(
            deliverable_field="company_name", json_path="$[].company", scope="per_item", required_when_item_exists=False
        ),
        ArtifactFieldProjection(
            deliverable_field="website", json_path="$[].domain", scope="per_item", required_when_item_exists=False
        ),
    ),
)

ENRICHED_PROSPECTS_SCHEMA = CompositionArtifactSchema(
    artifact_key="enriched_prospects",
    producer_job="gtm.enrich_contacts",
    fields=(
        ArtifactFieldProjection(deliverable_field="company_name", json_path="$[].company", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="contacts", json_path="$[].contacts", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="enrichment_mode", json_path="$[].enrichment_mode", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="enrichment_real", json_path="$[].enrichment_real", scope="per_item"),
        ArtifactFieldProjection(
            deliverable_field="website", json_path="$[].domain", scope="per_item", required_when_item_exists=False
        ),
    ),
)

INTRODUCTION_DRAFTS_SCHEMA = CompositionArtifactSchema(
    artifact_key="introduction_drafts",
    producer_job="email.prepare_outreach",
    fields=(
        # Historical draft artifacts used a whole ``draft`` field and may not
        # have persisted artifact IDs. Keep them readable while requiring the
        # richer fields for newly emitted rows at the action boundary.
        ArtifactFieldProjection(
            deliverable_field="draft_artifact_id",
            json_path="$[].artifact_id",
            scope="per_item",
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(
            deliverable_field="company_name", json_path="$[].company", scope="per_item", required_when_item_exists=False
        ),
        ArtifactFieldProjection(
            deliverable_field="draft_recipient",
            json_path="$[].recipient",
            scope="per_item",
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(
            deliverable_field="draft_subject",
            json_path="$[].subject",
            scope="per_item",
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(
            deliverable_field="recipient_bound",
            json_path="$[].recipient_bound",
            scope="per_item",
            required_when_item_exists=False,
        ),
    ),
)

INTERNAL_CRM_RECORDS_SCHEMA = CompositionArtifactSchema(
    artifact_key="internal_crm_records",
    producer_job="crm.internal_persistence",
    fields=(
        ArtifactFieldProjection(deliverable_field="crm_record_id", json_path="$[].id", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="record_operation", json_path="$[].operation", scope="per_item"),
    ),
)

CRM_RECORDS_SCHEMA = CompositionArtifactSchema(
    artifact_key="crm_records",
    producer_job="crm.read_records",
    fields=(
        ArtifactFieldProjection(deliverable_field="crm_record_id", json_path="$[].id", scope="per_item"),
        ArtifactFieldProjection(
            deliverable_field="company_name", json_path="$[].company", scope="per_item", required_when_item_exists=False
        ),
        ArtifactFieldProjection(deliverable_field="research_source", json_path="$[].source", scope="per_item"),
        ArtifactFieldProjection(
            deliverable_field="contacts",
            json_path="$[].contacts",
            scope="per_item",
            required_when_item_exists=False,
        ),
        ArtifactFieldProjection(
            deliverable_field="missing_information",
            json_path="$[].missing_information",
            scope="per_item",
            required_when_item_exists=False,
        ),
    ),
)

PIPELINE_RECORDS_SCHEMA = CompositionArtifactSchema(
    artifact_key="pipeline_records",
    producer_job="crm.pipeline_maintenance",
    fields=(
        ArtifactFieldProjection(deliverable_field="crm_record_id", json_path="$[].id", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="pipeline_status", json_path="$[].status", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="pipeline_source", json_path="$[].source", scope="per_item"),
        ArtifactFieldProjection(deliverable_field="pipeline_data", json_path="$[].data", scope="per_item"),
    ),
)

ARTIFACT_SCHEMAS_BY_KEY: dict[str, CompositionArtifactSchema] = {
    PROSPECT_CANDIDATES_SCHEMA.artifact_key: PROSPECT_CANDIDATES_SCHEMA,
    OBSERVED_CONTACTS_SCHEMA.artifact_key: OBSERVED_CONTACTS_SCHEMA,
    VERIFIED_PROSPECT_CANDIDATES_SCHEMA.artifact_key: VERIFIED_PROSPECT_CANDIDATES_SCHEMA,
    PUBLIC_IDENTITY_OBSERVATION_SCHEMA.artifact_key: PUBLIC_IDENTITY_OBSERVATION_SCHEMA,
    QUALIFIED_PROSPECTS_SCHEMA.artifact_key: QUALIFIED_PROSPECTS_SCHEMA,
    REVENUE_RECORDS_SCHEMA.artifact_key: REVENUE_RECORDS_SCHEMA,
    BUSINESS_REVIEW_REPORT_SCHEMA.artifact_key: BUSINESS_REVIEW_REPORT_SCHEMA,
    WEB_PAGE_OBSERVATION_SCHEMA.artifact_key: WEB_PAGE_OBSERVATION_SCHEMA,
    GOAL_PROGRESS_EVALUATION_SCHEMA.artifact_key: GOAL_PROGRESS_EVALUATION_SCHEMA,
    RESEARCHED_PROSPECTS_SCHEMA.artifact_key: RESEARCHED_PROSPECTS_SCHEMA,
    ENRICHED_PROSPECTS_SCHEMA.artifact_key: ENRICHED_PROSPECTS_SCHEMA,
    INTRODUCTION_DRAFTS_SCHEMA.artifact_key: INTRODUCTION_DRAFTS_SCHEMA,
    INTERNAL_CRM_RECORDS_SCHEMA.artifact_key: INTERNAL_CRM_RECORDS_SCHEMA,
    CRM_RECORDS_SCHEMA.artifact_key: CRM_RECORDS_SCHEMA,
    PIPELINE_RECORDS_SCHEMA.artifact_key: PIPELINE_RECORDS_SCHEMA,
}


def _path_field(json_path: str) -> str | None:
    prefix = "$[]."
    if not json_path.startswith(prefix):
        return None
    field = json_path[len(prefix) :].strip()
    return field or None


def _public_prospect_errors(item: dict[str, Any], index: int) -> list[str]:
    """Enforce identity quality for rows sourced from public search.

    A provider returning a directory page is useful evidence, but it is not a
    company identity and must never count as a completed prospect artifact.
    """

    if item.get("source") != "public_search":
        return []
    errors: list[str] = []
    if item.get("real") is not True:
        errors.append(f"item {index} public prospect identity is not verified")
    if item.get("identity_status") != "verified":
        errors.append(f"item {index} public prospect identity_status must be verified")
    return errors


def crm_filtered_collection_evidence(
    metadata: dict[str, Any],
    output: dict[str, Any],
) -> dict[str, Any] | None:
    """Retain the bound predicate and provider scan alongside the row artifact."""
    invocation = metadata.get("tool_invocation")
    inp = invocation.get("input") if isinstance(invocation, dict) else None
    context = inp.get("context") if isinstance(inp, dict) else None
    if (
        not isinstance(invocation, dict)
        or not isinstance(inp, dict)
        or not isinstance(context, dict)
        or ("company_attribute_filter" not in context and context.get("crm_match_mode") != "bounded_companies")
    ):
        return None
    return {
        "action": invocation.get("action"),
        "lead": inp.get("lead"),
        "require_external_crm": context.get("require_external_crm"),
        "match_mode": context.get("crm_match_mode"),
        "predicate": context.get("company_attribute_filter"),
        "requested_quantity": context.get("requested_quantity"),
        "include_associated_contacts": context.get("include_associated_contacts"),
        "missing_attribute_fields": context.get("missing_attribute_fields"),
        "source": output.get("source"),
        "plugin_required": output.get("plugin_required"),
        "external_attempt_failed": output.get("external_attempt_failed"),
        "real_response": output.get("real_response"),
        "collection": output.get("crm_collection"),
        "scan": output.get("crm_scan_records"),
        "matches": output.get("crm_matches"),
    }


def validate_crm_filtered_collection(payload: Any, evidence: Any) -> tuple[str, ...]:
    """Validate a complete stored-value query including a genuine empty result.

    A zero-row payload is not evidence on its own. The same predicate must
    reconcile with every provider scan row, raw match, and canonical match.
    Unknown values are accounted separately and never asserted non-HVAC.
    """
    if not isinstance(evidence, dict) or not isinstance(payload, list):
        return ("CRM filtered collection evidence missing",)
    collection = evidence.get("collection")
    response = evidence.get("real_response")
    scan, raw_matches = evidence.get("scan"), evidence.get("matches")
    predicate = evidence.get("predicate")
    if (
        evidence.get("action") not in ("sales.research", "crm.research")
        or evidence.get("lead") != {}
        or evidence.get("require_external_crm") is not True
        or evidence.get("match_mode") != "all_companies"
        or evidence.get("source") != "hubspot"
        or evidence.get("plugin_required") is not True
        or evidence.get("external_attempt_failed")
        or not isinstance(response, dict)
        or response.get("status_code") != 200
        or not isinstance(collection, dict)
        or collection.get("scope") != "all_companies"
        or collection.get("complete") is not True
        or type(collection.get("page_count")) is not int
        or collection["page_count"] < 1
        or collection.get("attribute_filter") != predicate
        or not isinstance(scan, list)
        or not isinstance(raw_matches, list)
        or type(collection.get("scanned_count")) is not int
        or collection["scanned_count"] != len(scan)
        or type(collection.get("count")) is not int
        or collection["count"] != len(payload)
    ):
        return ("CRM filtered collection completeness or provider scope invalid",)
    contacts_requested = evidence.get("include_associated_contacts") is True
    missing_fields = evidence.get("missing_attribute_fields")
    try:
        observation_scope = company_collection_attribute_scope(missing_fields, predicate)
        matches, unknown = partition_company_attribute_matches(
            scan, cast(dict[str, str], predicate), observation_scope=observation_scope
        )
    except (ValueError, TypeError, KeyError):
        return ("CRM filtered collection scan cannot prove predicate",)
    if (
        raw_matches != matches
        or len(matches) != len(payload)
        or collection.get("unknown_record_ids") != unknown
        or type(collection.get("unknown_count")) is not int
        or collection["unknown_count"] != len(unknown)
        or collection.get("result_status") != ("matches_found" if matches else "no_stored_matches")
    ):
        return ("CRM filtered collection matches or unknown values do not reconcile",)
    if contacts_requested and collection.get("associated_contacts_complete") is not True:
        return ("CRM filtered association collection incomplete",)
    if missing_fields and (
        collection.get("attribute_observations_complete") is not True
        or collection.get("observed_attribute_fields") != missing_fields
    ):
        return ("CRM filtered attribute collection incomplete",)
    matched_ids = {str(raw["id"]) for raw in matches}
    if any(
        ("contacts" in item or "contact_association" in item)
        and (not contacts_requested or str(item["id"]) not in matched_ids)
        for item in scan
    ):
        return ("CRM filtered collection includes out-of-scope contacts",)
    for row, raw in zip(payload, matches, strict=True):
        if (
            not isinstance(row, dict)
            or row.get("id") != str(raw["id"])
            or row.get("provider_properties") != raw.get("properties")
            or row.get("source") != "hubspot"
            or row.get("real") is not True
            or row.get("company") != str(raw["properties"].get("name") or "").strip()
        ):
            return ("CRM filtered collection canonical record differs from provider identity",)
        if row.get("observed_attribute_fields") != raw.get("observed_attribute_fields") or row.get(
            "properties"
        ) != raw.get("properties"):
            return ("CRM filtered collection canonical attribute scope differs from provider",)
        if contacts_requested:
            if (
                not company_contacts_observed(raw)
                or not company_contacts_observed(row)
                or row.get("contacts") != raw.get("contacts")
                or row.get("contact_association") != raw.get("contact_association")
            ):
                return ("CRM filtered canonical association differs from provider evidence",)
        elif "contacts" in row or "contact_association" in row:
            return ("CRM filtered canonical record includes unrequested contacts",)
        if missing_fields:
            observed = company_attribute_observations(raw, observation_scope)
            if row.get("missing_information") != {field: observed[field] for field in missing_fields}:
                return ("CRM filtered canonical attribute report differs from provider evidence",)
        elif "missing_information" in row:
            return ("CRM filtered canonical record includes unrequested attribute report",)
    return ()


def validate_crm_bounded_collection(payload: Any, evidence: Any) -> tuple[str, ...]:
    """Reconcile the requested bounded selection with raw provider evidence.

    Exact requested count is not proof of an exhausted provider collection.
    Omitted properties are not evidence of missing values.
    """
    if not isinstance(evidence, dict) or not isinstance(payload, list):
        return ("CRM bounded selection evidence missing",)
    collection = evidence.get("collection")
    response = evidence.get("real_response")
    raw = evidence.get("matches")
    quantity = evidence.get("requested_quantity")
    if (
        evidence.get("action") not in ("sales.research", "crm.research")
        or evidence.get("lead") != {}
        or evidence.get("require_external_crm") is not True
        or evidence.get("match_mode") != "bounded_companies"
        or evidence.get("predicate") is not None
        or type(quantity) is not int
        or not 1 <= quantity <= 50
        or not isinstance(raw, list)
        or len(raw) != quantity
        or len(payload) != quantity
        or not isinstance(collection, dict)
        or collection.get("scope") != "bounded_companies"
        or collection.get("selection_complete") is not True
        or type(collection.get("complete")) is not bool
        or type(collection.get("page_count")) is not int
        or collection["page_count"] < 1
        or type(collection.get("requested_quantity")) is not int
        or collection["requested_quantity"] != quantity
        or type(collection.get("count")) is not int
        or collection["count"] != quantity
        or evidence.get("source") != "hubspot"
        or evidence.get("plugin_required") is not True
        or evidence.get("external_attempt_failed")
        or not isinstance(response, dict)
        or response.get("status_code") != 200
    ):
        return ("CRM bounded selection completeness or provider scope invalid",)
    fields = evidence.get("missing_attribute_fields")
    contacts_requested = evidence.get("include_associated_contacts") is True
    if fields is not None:
        try:
            observation_scope = company_collection_attribute_scope(fields, None)
        except (ValueError, TypeError):
            return ("CRM bounded attribute scope invalid",)
        if (
            collection.get("attribute_observations_complete") is not True
            or collection.get("observed_attribute_fields") != fields
        ):
            return ("CRM bounded attribute observations incomplete",)
    if contacts_requested and collection.get("associated_contacts_complete") is not True:
        return ("CRM bounded association observations incomplete",)
    ids: set[str] = set()
    for row, original in zip(payload, raw, strict=True):
        if not isinstance(row, dict) or not isinstance(original, dict):
            return ("CRM bounded selection row invalid",)
        rid = str(original.get("id") or "").strip()
        props = original.get("properties")
        if (
            not rid
            or rid in ids
            or not isinstance(props, dict)
            or row.get("id") != rid
            or row.get("provider_record_id") != rid
            or row.get("provider_properties") != props
            or row.get("properties") != props
            or row.get("source") != "hubspot"
            or row.get("real") is not True
            or row.get("company") != (str(props.get("name") or "").strip() or None)
            or row.get("observed_attribute_fields") != original.get("observed_attribute_fields")
        ):
            return ("CRM bounded selection identity mismatch",)
        ids.add(rid)
        if fields is not None:
            try:
                observed = company_attribute_observations(original, observation_scope)
            except (ValueError, TypeError):
                return ("CRM bounded attribute evidence invalid",)
            if row.get("missing_information") != observed:
                return ("CRM bounded attribute evidence mismatch",)
        elif "missing_information" in row:
            return ("CRM bounded record includes unrequested attribute report",)
        if contacts_requested:
            if (
                not company_contacts_observed(original)
                or not company_contacts_observed(row)
                or row.get("contacts") != original.get("contacts")
                or row.get("contact_association") != original.get("contact_association")
            ):
                return ("CRM bounded association evidence mismatch",)
        elif any(key in item for key in ("contacts", "contact_association") for item in (row, original)):
            return ("CRM bounded record includes unrequested contact evidence",)
    return ()


def validate_artifact_payload(
    schema: CompositionArtifactSchema,
    payload: Any,
    *,
    crm_collection_evidence: dict[str, Any] | None = None,
    verified_result_evidence: dict[str, Any] | None = None,
) -> tuple[str, ...]:
    """Validate one emitted artifact payload against its declared structural schema."""

    errors: list[str] = []
    proven_filtered_collection = False
    if schema.artifact_key == "crm_records" and crm_collection_evidence is not None:
        if crm_collection_evidence.get("match_mode") == "bounded_companies":
            collection_errors = validate_crm_bounded_collection(payload, crm_collection_evidence)
        else:
            collection_errors = validate_crm_filtered_collection(payload, crm_collection_evidence)
        if collection_errors:
            return collection_errors
        proven_filtered_collection = crm_collection_evidence.get("match_mode") != "bounded_companies"
    proven_verified_selection = False
    if schema.artifact_key == "verified_prospect_candidates" and verified_result_evidence is not None:
        from backend.services.mission_acceptance import validate_verified_fallback

        selection_errors = validate_verified_fallback(payload, verified_result_evidence)
        if selection_errors:
            return selection_errors
        proven_verified_selection = True
    whole_fields = [field for field in schema.fields if field.scope == "whole_artifact"]
    if whole_fields:
        if not isinstance(payload, dict):
            return ("typed whole-artifact payload must be an object",)
        if schema.artifact_key == "web_page_observation" and payload.get("observation_satisfied") is not True:
            errors.append("web page observation requirements were not satisfied")
        for field in whole_fields:
            if not field.json_path.startswith("$."):
                errors.append(f"unsupported artifact schema path: {field.json_path}")
                continue
            path_field = field.json_path[2:].strip()
            if not path_field:
                errors.append(f"unsupported artifact schema path: {field.json_path}")
                continue
            if field.required_when_item_exists and (
                path_field not in payload or payload[path_field] is None or payload[path_field] == ""
            ):
                errors.append(f"artifact missing required field: {path_field}")

    per_item_fields = [field for field in schema.fields if field.scope == "per_item"]
    if per_item_fields:
        if not isinstance(payload, list):
            return ("typed per-item artifact payload must be a list",)
        if not payload and not proven_filtered_collection and not proven_verified_selection:
            return ("typed per-item artifact payload must contain at least one item",)
        for index, item in enumerate(payload):
            if not isinstance(item, dict):
                errors.append(f"item {index} must be an object")
                continue
            errors.extend(_public_prospect_errors(item, index))
            if schema.artifact_key == "crm_records":
                if "contact_association" in item and not company_contacts_observed(item):
                    errors.append(f"item {index} invalid CRM association evidence")
                if "missing_information" in item:
                    try:
                        fields = item.get("observed_attribute_fields")
                        observed = company_attribute_observations(item, cast(list[str] | tuple[str, ...], fields))
                        if proven_filtered_collection and crm_collection_evidence is not None:
                            requested = crm_collection_evidence.get("missing_attribute_fields")
                            observed = {field: observed[field] for field in requested or ()}
                        if (
                            item.get("provider_properties") != item.get("properties")
                            or item["missing_information"] != observed
                        ):
                            raise ValueError("attribute report differs from provider response")
                    except (ValueError, TypeError):
                        errors.append(f"item {index} invalid CRM missing-attribute evidence")
            if schema.artifact_key == "researched_prospects" and item.get("research_real") is not True:
                errors.append(f"item {index} research result is not marked real")
            if schema.artifact_key == "enriched_prospects":
                mode = item.get("enrichment_mode")
                real = item.get("enrichment_real")
                if mode == "local_simulated" and real is True:
                    errors.append(f"item {index} simulated enrichment cannot be marked real")
                if real is True and mode in {"unresolved", "local_simulated"}:
                    errors.append(f"item {index} enrichment mode contradicts enrichment_real")
            if schema.artifact_key == "verified_prospect_candidates" and not str(item.get("company") or "").strip():
                errors.append(f"item {index} missing required field: company")
            for field in per_item_fields:
                item_path_field = _path_field(field.json_path)
                if item_path_field is None:
                    errors.append(f"unsupported artifact schema path: {field.json_path}")
                    continue
                if field.required_when_item_exists and (item_path_field not in item or item[item_path_field] is None):
                    errors.append(f"item {index} missing required field: {item_path_field}")
    return tuple(errors)


def validate_artifact_schema_catalog() -> None:
    """Fail closed if a schema drifts away from the declared job output vocabulary."""

    for artifact_key, schema in ARTIFACT_SCHEMAS_BY_KEY.items():
        if artifact_key != schema.artifact_key:
            raise ValueError(f"artifact schema key mismatch: {artifact_key}")
        job = BUSINESS_JOBS_BY_KEY.get(schema.producer_job)
        if job is None:
            raise ValueError(f"artifact schema references unknown producer job: {schema.producer_job}")
        if schema.artifact_key not in set(job.produced_outputs):
            raise ValueError(f"artifact schema {schema.artifact_key} is not a declared output of {schema.producer_job}")
        field_keys = [field.deliverable_field for field in schema.fields]
        if len(field_keys) != len(set(field_keys)):
            raise ValueError(f"artifact schema contains duplicate deliverable fields: {schema.artifact_key}")
