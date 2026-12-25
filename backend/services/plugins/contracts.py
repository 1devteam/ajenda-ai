from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

PluginCategory = Literal["brain", "crm", "email", "calendar", "social", "http", "webhook", "devtools"]
PluginMode = Literal["standalone", "plugin", "hybrid"]


@dataclass(frozen=True, slots=True)
class CrmContractPaths:
    search_path: str = "/v1/search"
    upsert_path: str = "/v1/upsert"
    read_path: str | None = None


@dataclass(frozen=True, slots=True)
class PluginContract:
    plugin_id: str
    display_name: str
    category: PluginCategory
    provider: str
    mode: PluginMode
    description: str
    credential_provider: str | None = None
    credential_types: tuple[str, ...] = ()
    integration_types: tuple[str, ...] = ()
    trusted_hosts: tuple[str, ...] = ()
    crm_paths: CrmContractPaths | None = None
    supported_actions: tuple[str, ...] = ()
    standalone_actions: tuple[str, ...] = ()
    requires_external_credential: bool = False
    documentation_ref: str | None = None


STANDARD_CRM_CONTRACT = CrmContractPaths(
    search_path="/v1/search",
    upsert_path="/v1/upsert",
)

BUILTIN_PLUGIN_CONTRACTS: tuple[PluginContract, ...] = (
    PluginContract(
        plugin_id="ajenda-brain",
        display_name="Ajenda Central Brain",
        category="brain",
        provider="ajenda_brain",
        mode="standalone",
        description=(
            "Tenant-scoped durable contacts, accounts, and opportunities plus local "
            "sales intelligence. No external CRM required."
        ),
        supported_actions=(
            "record.search",
            "record.read",
            "record.write",
            "sales.research",
            "sales.qualify",
            "sales.score_lead",
            "sales.recommend_next_action",
            "sales.draft_followup",
            "sales.log_activity",
            "sales.create_followup_task",
            "web.research",
            "web.search",
            "gtm.lead_enrich",
            "gtm.email_draft",
            "retrieval.hybrid_search",
        ),
        standalone_actions=(
            "record.search",
            "record.read",
            "record.write",
            "web.research",
            "web.search",
            "sales.qualify",
            "sales.score_lead",
            "sales.recommend_next_action",
            "sales.draft_followup",
            "gtm.lead_enrich",
            "gtm.email_draft",
            "retrieval.hybrid_search",
        ),
        documentation_ref="docs/product/plugin-architecture.md#ajenda-central-brain",
    ),
    PluginContract(
        plugin_id="hubspot-crm",
        display_name="HubSpot CRM Adapter",
        category="crm",
        provider="external_crm",
        mode="plugin",
        description="HTTP CRM adapter implementing the standard /v1/search and /v1/upsert contract.",
        credential_provider="external_crm",
        credential_types=("api_key", "platform_master"),
        integration_types=("hubspot", "generic"),
        crm_paths=STANDARD_CRM_CONTRACT,
        supported_actions=("sales.research", "crm.research", "crm.read", "gtm.crm_upsert"),
        requires_external_credential=True,
        documentation_ref="docs/product/external-provider-credential-contract.md",
    ),
    PluginContract(
        plugin_id="gmail-email",
        display_name="Gmail API",
        category="email",
        provider="external_email",
        mode="plugin",
        description="Send and read email via Gmail REST API using OAuth bearer tokens.",
        credential_provider="external_email",
        credential_types=("api_key",),
        integration_types=("gmail",),
        trusted_hosts=("gmail.googleapis.com",),
        supported_actions=("gtm.email_send", "gtm.email_check"),
        requires_external_credential=True,
        documentation_ref="docs/product/plugin-architecture.md#gmail-plugin",
    ),
    PluginContract(
        plugin_id="smtp-email",
        display_name="SMTP Email",
        category="email",
        provider="external_email",
        mode="plugin",
        description=(
            "Send email via tenant SMTP (any standards-compliant host: Workspace app password, "
            "M365, SES, SendGrid, Mailgun, Postmark, etc.). JSON secret: host, port, user, password."
        ),
        credential_provider="external_email",
        credential_types=("smtp",),
        integration_types=("smtp",),
        supported_actions=("gtm.email_send",),
        requires_external_credential=True,
        documentation_ref="docs/product/plugin-architecture.md#smtp-plugin",
    ),
    PluginContract(
        plugin_id="linkedin-read",
        display_name="LinkedIn Read API",
        category="social",
        provider="external_read_provider",
        mode="plugin",
        description="Read-only LinkedIn profile lookups via OAuth bearer tokens to api.linkedin.com.",
        credential_provider="external_read_provider",
        credential_types=("api_key",),
        integration_types=("linkedin",),
        trusted_hosts=("api.linkedin.com",),
        supported_actions=("linkedin.profile_read", "provider.external_read"),
        requires_external_credential=True,
        documentation_ref="docs/product/external-provider-credential-contract.md#linkedin-read",
    ),
    PluginContract(
        plugin_id="salesforce-read",
        display_name="Salesforce Read API",
        category="crm",
        provider="external_read_provider",
        mode="plugin",
        description="Read-only Salesforce SOQL queries via tenant instance host and OAuth bearer token.",
        credential_provider="external_read_provider",
        credential_types=("api_key",),
        integration_types=("salesforce",),
        supported_actions=("salesforce.soql_read", "provider.external_read"),
        requires_external_credential=True,
        documentation_ref="docs/product/external-provider-credential-contract.md#salesforce-read",
    ),
    PluginContract(
        plugin_id="google-calendar-read",
        display_name="Google Calendar Read API",
        category="calendar",
        provider="external_read_provider",
        mode="plugin",
        description="Read-only Google Calendar event listings via OAuth bearer token to www.googleapis.com.",
        credential_provider="external_read_provider",
        credential_types=("api_key",),
        integration_types=("google_calendar",),
        trusted_hosts=("www.googleapis.com",),
        supported_actions=("google_calendar.events_read", "provider.external_read"),
        requires_external_credential=True,
        documentation_ref="docs/product/external-provider-credential-contract.md#google-calendar-read",
    ),
    PluginContract(
        plugin_id="github-read",
        display_name="GitHub Read API",
        category="devtools",
        provider="external_read_provider",
        mode="plugin",
        description="Read-only GitHub repository metadata via OAuth bearer token to api.github.com.",
        credential_provider="external_read_provider",
        credential_types=("api_key",),
        integration_types=("github",),
        trusted_hosts=("api.github.com",),
        supported_actions=("github.repo_read", "provider.external_read"),
        requires_external_credential=True,
        documentation_ref="docs/product/external-provider-credential-contract.md#github-read",
    ),
    PluginContract(
        plugin_id="governed-http",
        display_name="Governed HTTP Egress",
        category="http",
        provider="httpx",
        mode="standalone",
        description="SSRF-hardened HTTP client for web research and API reads.",
        supported_actions=("http.request", "web.research", "web.search"),
        standalone_actions=("http.request", "web.research", "web.search"),
        documentation_ref="docs/product/plugin-architecture.md#governed-http",
    ),
    PluginContract(
        plugin_id="tenant-webhooks",
        display_name="Tenant Webhooks",
        category="webhook",
        provider="webhook_dispatch",
        mode="standalone",
        description="Dispatch events to tenant-configured webhook endpoints.",
        supported_actions=("webhook.dispatch",),
        standalone_actions=("webhook.dispatch",),
    ),
    PluginContract(
        plugin_id="local-calendar",
        display_name="Local Calendar",
        category="calendar",
        provider="local_calendar",
        mode="standalone",
        description="In-process calendar provider for scheduling without Google Calendar.",
        supported_actions=("calendar.read", "calendar.create_event"),
        standalone_actions=("calendar.read", "calendar.create_event"),
    ),
)


def company_attribute_observations(
    row: dict[str, Any], fields: list[str] | tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    """Classify observed property values, never unreturned keys, as missing."""
    from backend.services.mission_composition.interpretation.lexical import valid_company_attribute_fields

    if not valid_company_attribute_fields(fields) or row.get("observed_attribute_fields") != list(fields):
        raise ValueError("CRM requested attribute observation scope missing")
    props = row.get("properties")
    if not isinstance(props, dict):
        raise ValueError("CRM attribute properties missing")
    observations: dict[str, dict[str, Any]] = {}
    for field in fields:
        if field not in props:
            raise ValueError(f"CRM requested property {field} was not returned; absence unverified")
        value = props[field]
        if value is not None and not isinstance(value, str):
            raise ValueError(f"CRM property {field} has an invalid provider value")
        missing = value is None or not value.strip()
        observations[field] = {"status": "missing" if missing else "present", "value": value}
    return observations


def company_collection_attribute_scope(
    missing_fields: list[str] | tuple[str, ...] | None,
    predicate: dict[str, str] | None,
) -> tuple[str, ...]:
    """Union the fields owed by all relations without dropping either scope."""
    from backend.services.mission_composition.interpretation.lexical import (
        valid_company_attribute_fields,
        valid_company_attribute_filter,
    )

    if missing_fields is not None and not valid_company_attribute_fields(missing_fields):
        raise ValueError("invalid CRM requested attribute scope")
    if predicate is not None and not valid_company_attribute_filter(predicate):
        raise ValueError("invalid CRM company attribute predicate")
    return tuple(dict.fromkeys([*(missing_fields or ()), *([predicate["field"]] if predicate else [])]))


def partition_company_attribute_matches(
    rows: list[dict[str, Any]],
    predicate: dict[str, str],
    *,
    observation_scope: list[str] | tuple[str, ...] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Select exact stored-value matches and retain rows with unknown values."""
    from backend.services.mission_composition.interpretation.lexical import valid_company_attribute_filter

    if not valid_company_attribute_filter(predicate):
        raise ValueError("invalid CRM company attribute predicate")
    if not isinstance(rows, list):
        raise ValueError("CRM scan rows missing")
    field = predicate["field"]
    expected = predicate["value"].casefold()
    matches: list[dict[str, Any]] = []
    unknown: list[str] = []
    identities: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or not str(row.get("id", "")).isascii() or not str(row.get("id", "")).isdigit():
            raise ValueError("CRM scan row missing provider identity")
        rid = str(row["id"])
        if rid in identities or row.get("archived"):
            raise ValueError("CRM scan contains duplicate or archived identity")
        identities.add(rid)
        scope = observation_scope if observation_scope is not None else [field]
        if field not in scope:
            raise ValueError("CRM predicate field missing from observation scope")
        observation = company_attribute_observations(row, scope)[field]
        if observation["status"] == "missing":
            unknown.append(rid)
        elif observation["value"].strip().casefold() == expected:
            matches.append(row)
    return matches, unknown


def company_contacts_observed(row: dict[str, Any]) -> bool:
    """Validate provider-bound edge completeness and hydrated contact identity."""
    relation = row.get("contact_association")
    contacts = row.get("contacts")
    company_id = str(row.get("id") or "")
    if not isinstance(relation, dict) or not isinstance(contacts, list) or not company_id.isdigit():
        return False
    if (
        relation.get("source") != "hubspot"
        or relation.get("from_object_type") != "company"
        or relation.get("from_id") != company_id
        or relation.get("to_object_type") != "contact"
        or relation.get("complete") is not True
        or type(relation.get("page_count")) is not int
        or relation["page_count"] < 1
        or relation.get("provider_path") != f"/crm/objects/2026-09/companies/{company_id}/associations/contacts"
        or not isinstance(relation.get("edges"), list)
    ):
        return False
    edge_ids: set[str] = set()
    for edge in relation["edges"]:
        if (
            not isinstance(edge, dict)
            or not isinstance(edge.get("associationTypes"), list)
            or not edge["associationTypes"]
        ):
            return False
        target = str(edge.get("toObjectId", ""))
        if not target.isdigit() or target in edge_ids:
            return False
        edge_ids.add(target)
    contact_ids: set[str] = set()
    for contact in contacts:
        if not isinstance(contact, dict) or not isinstance(contact.get("properties"), dict) or contact.get("archived"):
            return False
        target = str(contact.get("id", ""))
        if not target.isdigit() or target in contact_ids:
            return False
        contact_ids.add(target)
    return edge_ids == contact_ids
