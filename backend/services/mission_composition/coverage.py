"""Deterministic mission applicability and source-capacity assessment.

This module is composition metadata only. It does not select handlers,
resolve credentials, create tasks, access providers, or grant runtime
authority. It makes known source-capacity limits visible before queue
admission.
"""

from __future__ import annotations

import re

from backend.services.ajenda_demo_fixtures import supplemental_demo_records
from backend.services.mission_composition.contracts import (
    CoverageAssessment,
    CoverageMode,
    CoverageStatus,
    MissionIntent,
    TargetEntity,
)
from backend.services.mission_composition.interpretation.lexical import (
    directive_text,
    positive_clause_text,
    valid_company_attribute_filter,
)

COVERAGE_SCHEMA_VERSION = 1


def coverage_mode_for_intent(intent: MissionIntent) -> CoverageMode:
    """Return the source mode without performing any source lookup."""

    return _source_mode(intent)


def _source_mode(intent: MissionIntent) -> CoverageMode:
    text = positive_clause_text(directive_text(intent.language_source())).casefold()
    if re.search(r"\blocal\s+(?:test\s+)?fixtures?\b|\bfixture\s+data\s+only\b", text):
        return "local_fixture"
    if "internal_crm_source" in intent.context_requirements or re.search(
        r"\b(?:ajenda(?:['\u2019]s)?\s+internal\s+crm|internal\s+(?:ajenda\s+)?crm)\b", text
    ):
        return "internal_crm"
    if intent.target_entities or intent.requested_outcomes:
        return "public_or_provider"
    return "unknown"


def _scope(intent: MissionIntent) -> tuple[str | None, str | None, str | None]:
    for entity in intent.target_entities:
        if entity.industry and entity.location:
            industry = " ".join(entity.industry.casefold().split())
            location = " ".join(entity.location.casefold().split())
            return industry, location, f"{industry}:{location}"
    return None, None, None


def _fixture_capacity(industry: str, location: str) -> int:
    accounts = supplemental_demo_records().get("account", {})
    return sum(
        1
        for record in accounts.values()
        if str(record.get("industry", "")).casefold() == industry
        and str(record.get("location", "")).casefold() == location
    )


def crm_collection_scope_key(entity: TargetEntity) -> str | None:
    """Project the existing explicit collection entity without inventing a quota."""

    attributes = entity.attributes
    if (
        entity.type == "company_collection"
        and entity.provenance == "explicit"
        and attributes.get("selection") in {"all", "bounded"}
        and attributes.get("research_mode") == "crm_read"
        and attributes.get("connector") == "hubspot"
        and attributes.get("object_type") == "company"
        and not any(
            value is not None
            for value in (
                entity.industry,
                entity.location,
                entity.name,
                entity.radius_km,
                entity.domain,
                entity.url,
                entity.email,
            )
        )
    ):
        scope = f"{attributes['connector']}:{attributes['object_type']}:{attributes['selection']}"
        if attributes["selection"] == "bounded":
            quantity = attributes.get("requested_quantity")
            if type(quantity) is not int or not 1 <= quantity <= 50:
                return None
            scope += f":{quantity}"
        elif attributes.get("requested_quantity") is not None:
            return None
        predicate = attributes.get("company_attribute_filter")
        if predicate is not None:
            if attributes["selection"] == "bounded" or not valid_company_attribute_filter(predicate):
                return None
            scope += f":{predicate['field']}:equals:{predicate['value'].casefold()}"
        return scope
    return None


def assess_coverage(intent: MissionIntent, *, internal_capacity: int | None = None) -> CoverageAssessment:
    """Assess known applicability/capacity without touching runtime state."""

    mode = _source_mode(intent)
    # Universal retrieval is not a request for three prospects. Preserve
    # unknown cardinality until the provider has exhausted the collection.
    # Leave the historical prospect quantity defaults intact for other lanes.
    if (
        mode == "public_or_provider"
        and set(intent.requested_outcomes) == {"read_crm"}
        and intent.qualification_quantity is None
        and len(intent.target_entities) == 1
        and (collection_scope := crm_collection_scope_key(intent.target_entities[0])) is not None
        and intent.requested_quantity == intent.target_entities[0].attributes.get("requested_quantity")
    ):
        return CoverageAssessment(
            mode=mode,
            status="unknown",
            scope_key=collection_scope,
            requested_quantity=intent.requested_quantity,
            reasons=("source_collection_requires_runtime_observation",),
            source_reference="mission_intent_and_runtime_source_contracts",
        )

    requested = intent.requested_quantity or intent.qualification_quantity or 3
    if mode == "internal_crm" and internal_capacity is not None:
        _, _, scope_key = _scope(intent)
        if internal_capacity < requested:
            return CoverageAssessment(
                mode=mode,
                status="insufficient_capacity",
                scope_key=scope_key,
                requested_quantity=requested,
                available_quantity=internal_capacity,
                reasons=("requested_quantity_exceeds_tenant_internal_crm_capacity",),
                source_reference="tenant_internal_records.account",
            )
        internal_status: CoverageStatus = "supported_with_limits" if internal_capacity == requested else "supported"
        return CoverageAssessment(
            mode=mode,
            status=internal_status,
            scope_key=scope_key,
            requested_quantity=requested,
            available_quantity=internal_capacity,
            reasons=("tenant_internal_crm_capacity_known_at_composition",),
            source_reference="tenant_internal_records.account",
        )
    if mode in {"internal_crm", "public_or_provider", "unknown"}:
        return CoverageAssessment(
            mode=mode,
            status="unknown",
            requested_quantity=requested,
            reasons=("source_capacity_requires_runtime_or_provider_observation",),
            source_reference="mission_intent_and_runtime_source_contracts",
        )

    industry, location, scope_key = _scope(intent)
    if not industry or not location:
        return CoverageAssessment(
            mode="local_fixture",
            status="unsupported_scope",
            requested_quantity=requested,
            reasons=("local_fixture_requires_explicit_industry_and_location",),
            source_reference="ajenda_demo_fixtures.supplemental_demo_records",
        )

    capacity = _fixture_capacity(industry, location)
    if capacity == 0:
        return CoverageAssessment(
            mode="local_fixture",
            status="unsupported_scope",
            scope_key=scope_key,
            requested_quantity=requested,
            available_quantity=0,
            reasons=("no_local_fixture_scope_for_industry_location",),
            source_reference="ajenda_demo_fixtures.supplemental_demo_records",
        )
    if capacity < requested:
        return CoverageAssessment(
            mode="local_fixture",
            status="insufficient_capacity",
            scope_key=scope_key,
            requested_quantity=requested,
            available_quantity=capacity,
            reasons=("requested_quantity_exceeds_local_fixture_capacity",),
            source_reference="ajenda_demo_fixtures.supplemental_demo_records",
        )
    status: CoverageStatus = "supported_with_limits" if capacity == requested else "supported"
    return CoverageAssessment(
        mode="local_fixture",
        status=status,
        scope_key=scope_key,
        requested_quantity=requested,
        available_quantity=capacity,
        reasons=("local_fixture_scope_and_capacity_known",),
        source_reference="ajenda_demo_fixtures.supplemental_demo_records",
    )
