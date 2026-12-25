"""Governed public internet actions: page read, browser session, open write."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from backend.services.internet import InternetAccessMode, fetch_public_page
from backend.services.internet.browser_session import browser_session_as_dict, run_browser_session
from backend.services.internet.open_write import execute_open_write
from backend.services.ontology.evidence_lineage import (
    EvidenceLineage,
    EvidenceLineageResolution,
    EvidenceOriginType,
    EvidenceSourceIdentity,
)
from backend.services.tools.action_registry import ActionDefinition, ActionRegistry
from backend.services.tools.contact_observation import (
    extract_observed_contacts,
    page_host,
    prospect_source_url,
)
from backend.services.tools.schemas import (
    ActionResult,
    ActionRuntimeContext,
    EvidenceItem,
    ResearchObserveContactsInput,
    ResearchVerifyPublicCandidatesInput,
    ResearchVerifyPublicIdentityInput,
    SideEffectClass,
    ToolInvocation,
    WebBrowserSessionInput,
    WebOpenWriteInput,
    WebPageReadInput,
)

# These hosts publish listings, reviews, or lead-generation pages.  A matching
# industry/location title on one of them is evidence about a market, not proof
# of an individual company's identity.  Keep this policy in the observer so
# every public-search provider gets the same identity boundary.
_DIRECTORY_HOST_MARKERS = (
    "directory",
    "angi.com",
    "bestprosintown.com",
    "bestpickreports.com",
    "consumeraffairs.com",
    "forbes.com",
    "homeadvisor.com",
    "hvacinformed.com",
    "houzz.com",
    "thumbtack.com",
    "yelp.",
    "yellowpages",
    "facebook.",
    "linkedin.",
    "instagram.",
    "maps.",
    "angi.",
    "bestpickreports.",
    "downtobid.",
    "ensun.",
    "hvacservice.io",
    "indeed.",
    "myhomepros.",
    "reddit.",
)

_DIRECTORY_PAGE_MARKERS = (
    "contractor database",
    "find and invite",
    "find local pros",
    "join as a pro",
    "jobs, employment",
    "browse contractors",
    "search results",
    "request a quote from",
    "top 10 best",
)

_GENERIC_INDUSTRY_WORDS = {"company", "companies", "contractor", "contractors", "services", "service"}


def _research_observation_side_effect(invocation: ToolInvocation) -> SideEffectClass:
    """Classify fixture observation separately from governed public access."""

    payload = ResearchObserveContactsInput.model_validate(invocation.input)
    return SideEffectClass.INTERNAL_READ if payload.local_fixture_only else SideEffectClass.EXTERNAL_READ


def _industry_evidence_markers(industry: object) -> tuple[str, ...]:
    """Return bounded page markers for the declared mission industry."""

    raw = str(industry or "").lower()
    markers = {token for token in re.findall(r"[a-z0-9]+", raw) if len(token) >= 4}
    markers.difference_update(_GENERIC_INDUSTRY_WORDS)
    if "roof" in raw or "roofing" in raw:
        markers.update({"roof", "roofing"})
    if "hvac" in raw or "heating" in raw or "cooling" in raw:
        markers.update({"hvac", "heating", "cooling", "air conditioning", "furnace"})
    return tuple(sorted(markers, key=lambda item: (-len(item), item)))


def _is_directory_or_third_party_host(host: str) -> bool:
    normalized = host.lower().removeprefix("www.").rstrip(".")
    return any(marker in normalized for marker in _DIRECTORY_HOST_MARKERS)


def _is_directory_or_third_party_page(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text.lower())
    return any(marker in normalized for marker in _DIRECTORY_PAGE_MARKERS)


def _identity_tokens(value: str) -> list[str]:
    return [
        token
        for token in re.findall(r"[a-z0-9]{3,}", value.lower().replace("'", ""))
        if token not in {"the", "and", "inc", "llc", "company", "companies", "services", "service"}
    ]


def _host_identity_tokens(host: str) -> list[str]:
    label = host.lower().removeprefix("www.").split(".", 1)[0]
    tokens = re.findall(r"[a-z0-9]{3,}", re.sub(r"([a-z])([A-Z])", r"\1 \2", label))
    if len(label) >= 4:
        # Three-letter prefixes create accidental matches (for example,
        # ``ian`` inside unrelated words). Keep only meaningful host labels.
        tokens.extend(label[:size] for size in (4, 5, 6) if len(label) >= size)
    return [
        token
        for token in tokens
        if token not in {"company", "companies", "heating", "cooling", "plumbing", "services", "service"}
    ]


def _contains_identity_marker(observed: str, marker: str) -> bool:
    """Match a criterion as a word/phrase, not an arbitrary substring."""

    escaped = re.escape(marker.lower().strip())
    if marker.lower().strip() == "global":
        escaped = r"global(?:ly)?"
    return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", observed.lower()) is not None


def _contains_any_identity_marker(observed: str, markers: tuple[str, ...] | list[str]) -> bool:
    return any(_contains_identity_marker(observed, marker) for marker in markers if marker)


def _identity_evidence_excerpt(observed: str, markers: tuple[str, ...], *, limit: int = 280) -> str | None:
    """Return bounded observed text around a matched marker, never an inferred claim."""

    normalized = re.sub(r"\s+", " ", observed).strip()
    for marker in markers:
        pattern = re.escape(marker.lower().strip())
        if marker.lower().strip() == "global":
            pattern = r"global(?:ly)?"
        match = re.search(
            rf"(?<![a-z0-9]){pattern}(?![a-z0-9])",
            normalized.lower(),
        )
        if match is None:
            continue
        start = max(0, match.start() - 80)
        return normalized[start : start + limit]
    return None


def web_page_read(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = WebPageReadInput.model_validate(invocation.input)
    snapshot = fetch_public_page(
        url_or_domain=payload.url,
        timeout_seconds=payload.timeout_seconds,
        action_name="web.page_read",
    )
    output = snapshot.as_dict()
    output["access_mode"] = InternetAccessMode.PAGE_READ.value
    output["related_modes"] = {
        "browser_session": "web.browser_session (flag AJENDA_BROWSER_SESSION_ENABLED)",
        "open_write": "web.open_write (flag AJENDA_OPEN_WRITE_ENABLED)",
    }
    real = bool(output.get("real"))
    title = output.get("title") or ""
    summary = (
        f"Read public page {output.get('url')} (status={output.get('status_code')}, title={title[:80]!r}, real={real})."
        if real
        else f"Public page read failed for {payload.url}: {output.get('error') or 'unknown error'}."
    )
    evidence = EvidenceItem(
        evidence_type="action_result",
        evidence_source="tool.invoke.web.page_read",
        action_name="web.page_read",
        tool_provider="ajenda_internet",
        tenant_id=context.tenant_id,
        task_id=str(context.task_id),
        mission_id=str(context.mission_id) if context.mission_id else None,
        summary=summary,
        structured_payload={
            "url": output.get("url"),
            "status_code": output.get("status_code"),
            "title": output.get("title"),
            "real": real,
            "access_mode": InternetAccessMode.PAGE_READ.value,
            "browser_ready": False,
        },
        confidence=0.9 if real else 0.4,
        limitations=[
            "single HTTPS GET only — no JavaScript execution",
            "redirects disabled by NetworkEgressAuthority",
            "response body bounded; HTML extraction is best-effort",
        ],
        provenance={
            "runtime_path": "TaskDispatcher -> tool.invoke -> ToolRuntimeAuthority -> ActionRegistry",
            "network_egress_authority": "backend.services.network_egress.NetworkEgressAuthority",
            "internet_access": "backend.services.internet.page_read",
            "access_mode": InternetAccessMode.PAGE_READ.value,
        },
        side_effect_class=SideEffectClass.EXTERNAL_READ,
    )
    return ActionResult(
        action="web.page_read",
        provider="ajenda_internet",
        side_effect_class=SideEffectClass.EXTERNAL_READ,
        output=output,
        evidence=[evidence],
        summary=summary,
        confidence=0.9 if real else 0.4,
    )


def web_browser_session(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = WebBrowserSessionInput.model_validate(invocation.input)
    snapshot = run_browser_session(
        url_or_domain=payload.url,
        timeout_seconds=payload.timeout_seconds,
        wait_until=payload.wait_until,
        extract_text=payload.extract_text,
        allowed_origins=payload.allowed_origins,
        commands=[command.model_dump(exclude_none=True) for command in payload.commands],
        observation_requirements=[item.model_dump(exclude_none=True) for item in payload.observation_requirements],
    )
    output = browser_session_as_dict(snapshot)
    real = bool(output.get("real"))
    title = output.get("title") or ""
    raw_extraction: object = output.get("extraction")
    extraction: dict[str, Any] = raw_extraction if isinstance(raw_extraction, dict) else {}
    output["web_page_observation"] = {
        "source_url": payload.url,
        "final_url": output.get("url") if real else None,
        "title": title or None,
        "extracted_observations": extraction.get("observation_requirements") or [],
        "observation_timestamp": extraction.get("observation_timestamp"),
        "browser_trace": extraction.get("steps") or [],
        "blocked_requests": extraction.get("blocked_samples") or [],
        "observation_satisfied": extraction.get("observation_satisfied") is True,
        "network_provenance": {
            "request_vetting": extraction.get("request_vetting"),
            "dns_pin": extraction.get("dns_pin"),
            "dns_pinned_hosts": extraction.get("dns_pinned_hosts") or [],
            "allowed_hosts": extraction.get("allowed_hosts") or [],
            "engine": extraction.get("engine"),
            "ephemeral_context": extraction.get("ephemeral_context") is True,
        },
    }
    if output.get("error"):
        output["web_page_observation"]["error"] = output["error"]
    summary = (
        f"Browser session {output.get('url')} (status={output.get('status_code')}, title={title[:80]!r}, real={real})."
        if real
        else f"Browser session failed for {payload.url}: {output.get('error') or 'unknown error'}."
    )
    evidence = EvidenceItem(
        evidence_type="action_result",
        evidence_source="tool.invoke.web.browser_session",
        action_name="web.browser_session",
        tool_provider="ajenda_internet",
        tenant_id=context.tenant_id,
        task_id=str(context.task_id),
        mission_id=str(context.mission_id) if context.mission_id else None,
        summary=summary,
        structured_payload={
            "url": output.get("url"),
            "status_code": output.get("status_code"),
            "title": output.get("title"),
            "real": real,
            "access_mode": InternetAccessMode.BROWSER_SESSION.value,
            "ephemeral": True,
            "browser_ready": output.get("browser_ready"),
            "observation_requirements": extraction.get("observation_requirements", []),
            "observation_satisfied": extraction.get("observation_satisfied", False),
            "browser_trace": extraction.get("steps", []),
            "blocked_requests": extraction.get("blocked_samples", []),
            "network_provenance": output["web_page_observation"]["network_provenance"],
        },
        confidence=0.85 if real else 0.35,
        limitations=[
            "requires AJENDA_BROWSER_SESSION_ENABLED=true",
            "ephemeral Playwright context destroyed after each call",
            "URL vetted by NetworkEgressAuthority before navigation",
            "bounded read-only browser contract; no authentication or external writes",
        ],
        provenance={
            "runtime_path": "TaskDispatcher -> tool.invoke -> ToolRuntimeAuthority -> ActionRegistry",
            "internet_access": "backend.services.internet.browser_session",
            "access_mode": InternetAccessMode.BROWSER_SESSION.value,
            "tenant_isolation": "single_use_context",
        },
        side_effect_class=SideEffectClass.EXTERNAL_READ,
    )
    return ActionResult(
        action="web.browser_session",
        provider="ajenda_internet",
        side_effect_class=SideEffectClass.EXTERNAL_READ,
        output=output,
        evidence=[evidence],
        summary=summary,
        confidence=0.85 if real else 0.35,
    )


def research_verify_public_identity(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    """Verify one official public page against explicit identity expectations."""

    payload = ResearchVerifyPublicIdentityInput.model_validate(invocation.input)
    snapshot = run_browser_session(
        url_or_domain=payload.url,
        timeout_seconds=payload.timeout_seconds,
        allowed_origins=[payload.url],
        observation_requirements=[{"kind": "title"}, {"kind": "body"}],
    )
    observed = " ".join(
        str(item.get("value") or "")
        for item in (snapshot.extraction.get("observation_requirements", []) if snapshot.extraction else [])
        if isinstance(item, dict)
    ).lower()
    title = next(
        (
            str(item.get("value") or "")
            for item in (snapshot.extraction.get("observation_requirements", []) if snapshot.extraction else [])
            if isinstance(item, dict) and item.get("kind") == "title"
        ),
        "",
    )
    host = page_host(snapshot.url)
    company_tokens = _identity_tokens(payload.expected_company)
    host_tokens = _host_identity_tokens(host)
    company_phrase = " ".join(company_tokens)
    company_phrase_match = bool(company_phrase) and _contains_identity_marker(observed, company_phrase)
    host_match = _contains_any_identity_marker(observed, tuple(token for token in host_tokens if len(token) >= 4))
    company_match = company_phrase_match or host_match
    industry_markers = _industry_evidence_markers(payload.industry)
    industry_match = _contains_any_identity_marker(observed, industry_markers)
    location_markers = _identity_tokens(payload.location)
    location_match = _contains_any_identity_marker(observed, location_markers)
    directory = _is_directory_or_third_party_host(host) or _is_directory_or_third_party_page(observed)
    verified = bool(
        snapshot.real and not directory and (company_match or host_match) and industry_match and location_match
    )
    gaps = []
    if not snapshot.real:
        gaps.append(snapshot.error or "page_not_observed")
    if directory:
        gaps.append("directory_or_third_party_page")
    if not (company_match or host_match):
        gaps.append("company_identity_not_matched")
    if not industry_match:
        gaps.append("industry_not_observed")
    if not location_match:
        gaps.append("location_not_observed")
    company_markers = tuple(dict.fromkeys((company_phrase, *host_tokens)))
    identity_match_evidence = [
        {
            "criterion": "company_name_or_domain",
            "matched": company_match or host_match,
            "match_basis": "company_phrase" if company_phrase_match else "official_host_token" if host_match else None,
            "markers": list(company_markers),
            "observed_excerpt": _identity_evidence_excerpt(observed, company_markers),
            "source_url": snapshot.url if snapshot.real else None,
        },
        {
            "criterion": "industry",
            "matched": industry_match,
            "markers": list(_industry_evidence_markers(payload.industry)),
            "observed_excerpt": _identity_evidence_excerpt(observed, industry_markers),
            "source_url": snapshot.url if snapshot.real else None,
        },
        {
            "criterion": "location",
            "matched": location_match,
            "markers": list(location_markers),
            "observed_excerpt": _identity_evidence_excerpt(observed, tuple(location_markers)),
            "source_url": snapshot.url if snapshot.real else None,
        },
    ]
    artifact = {
        "source_url": payload.url,
        "final_url": snapshot.url if snapshot.real else None,
        "title": title or None,
        "expected_company": payload.expected_company,
        "expected_industry": payload.industry,
        "expected_location": payload.location,
        "identity_status": "verified" if verified else "unverified",
        "identity_evidence_urls": [snapshot.url] if verified else [],
        "identity_match_reasons": [
            reason
            for reason, matched in (
                ("company_name_or_domain", company_match or host_match),
                ("industry", industry_match),
                ("location", location_match),
            )
            if matched
        ],
        "identity_match_evidence": identity_match_evidence,
        "identity_gaps": gaps,
        "observation_timestamp": snapshot.extraction.get("observation_timestamp") if snapshot.extraction else None,
        "browser_trace": snapshot.extraction.get("steps", []) if snapshot.extraction else [],
        "blocked_requests": snapshot.extraction.get("blocked_samples", []) if snapshot.extraction else [],
    }
    summary = f"Public identity {'verified' if verified else 'unverified'} for {payload.expected_company}."
    evidence = EvidenceItem(
        evidence_type="action_result",
        evidence_source="tool.invoke.research.verify_public_identity",
        action_name="research.verify_public_identity",
        tool_provider="ajenda_internet",
        tenant_id=context.tenant_id,
        task_id=str(context.task_id),
        mission_id=str(context.mission_id) if context.mission_id else None,
        summary=summary,
        structured_payload=artifact,
        confidence=0.9 if verified else 0.35,
        limitations=["official page evidence is required", "directory pages are never accepted as company identity"],
        provenance={"runtime_path": "TaskDispatcher -> tool.invoke -> ToolRuntimeAuthority -> ActionRegistry"},
        side_effect_class=SideEffectClass.EXTERNAL_READ,
    )
    return ActionResult(
        action="research.verify_public_identity",
        provider="ajenda_internet",
        side_effect_class=SideEffectClass.EXTERNAL_READ,
        output={"public_identity_observation": artifact},
        evidence=[evidence],
        summary=summary,
        confidence=0.9 if verified else 0.35,
    )


def web_open_write(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = WebOpenWriteInput.model_validate(invocation.input)
    # Rate limit is tenant-scoped inside execute_open_write (never worker_id).
    result = execute_open_write(
        tenant_id=context.tenant_id,
        url=payload.url,
        method=payload.method,
        idempotency_key=payload.idempotency_key,
        json_body=payload.json_body,
        body_text=payload.body_text,
        headers=payload.headers,
        timeout_seconds=payload.timeout_seconds,
        session_factory=context.session_factory,
    )
    output = result.as_dict()
    output["idempotency_key_present"] = True
    real = bool(output.get("real"))
    summary = (
        f"Open write {payload.method} {payload.url} status={output.get('status_code')} real={real}."
        if real
        else f"Open write blocked/failed for {payload.url}: {output.get('error') or 'unknown error'}."
    )
    evidence = EvidenceItem(
        evidence_type="action_result",
        evidence_source="tool.invoke.web.open_write",
        action_name="web.open_write",
        tool_provider="ajenda_internet",
        tenant_id=context.tenant_id,
        task_id=str(context.task_id),
        mission_id=str(context.mission_id) if context.mission_id else None,
        summary=summary,
        structured_payload={
            "url": output.get("url"),
            "method": output.get("method"),
            "status_code": output.get("status_code"),
            "real": real,
            "access_mode": InternetAccessMode.OPEN_WRITE.value,
            "rate_limit_remaining": output.get("rate_limit_remaining"),
        },
        confidence=0.8 if real else 0.3,
        limitations=[
            "requires AJENDA_OPEN_WRITE_ENABLED=true",
            "per-tenant hourly rate limit (AJENDA_OPEN_WRITE_MAX_PER_HOUR)",
            "idempotency_key required",
            "HTTPS-only via NetworkEgressAuthority; no credential headers",
        ],
        provenance={
            "runtime_path": "TaskDispatcher -> tool.invoke -> ToolRuntimeAuthority -> ActionRegistry",
            "network_egress_authority": "backend.services.network_egress.NetworkEgressAuthority",
            "internet_access": "backend.services.internet.open_write",
            "access_mode": InternetAccessMode.OPEN_WRITE.value,
        },
        side_effect_class=SideEffectClass.EXTERNAL_WRITE,
    )
    return ActionResult(
        action="web.open_write",
        provider="ajenda_internet",
        side_effect_class=SideEffectClass.EXTERNAL_WRITE,
        output=output,
        evidence=[evidence],
        summary=summary,
        confidence=0.8 if real else 0.3,
    )


def research_observe_contacts(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = ResearchObserveContactsInput.model_validate(invocation.input)
    action_name = invocation.action
    effective_side_effect_class = _research_observation_side_effect(invocation)
    raw_prospects = [item for item in payload.prospects if isinstance(item, dict)]
    candidate_empty_sources = payload.context.get("valid_empty_upstream")
    valid_empty_upstream = (
        [
            item
            for item in candidate_empty_sources
            if isinstance(item, dict)
            and item.get("classification") == "valid_empty"
            and isinstance(item.get("source_task_id"), str)
            and isinstance(item.get("reason"), str)
            and item["reason"].strip()
        ]
        if isinstance(candidate_empty_sources, list)
        else []
    )
    if payload.binding_required and not raw_prospects and not (not payload.collect_contacts and valid_empty_upstream):
        raise ValueError(f"{action_name} requires bound prospect_candidates")

    seen_urls: set[str] = set()
    duplicate_url_count = 0
    pages: list[dict[str, object]] = []
    observed_contacts: list[dict[str, object]] = []
    verified_prospect_candidates: list[dict[str, object]] = []
    unobserved: list[dict[str, object]] = []
    followed_directory_links = 0
    followed_link_hosts: set[str] = set()
    limit = payload.requested_quantity
    page_attempt_limit = min(max(limit * 3, limit), 50)
    location = str(payload.context.get("location") or "").casefold()
    location_markers = tuple(
        token for token in re.findall(r"[a-z0-9]{3,}", location) if token not in {"the", "and", "area"}
    )
    # Preserve the original local observation fallback if the caller supplies no
    # typed market location; composition binds the actual location for public verification.
    if not location_markers:
        location_markers = ("dallas", "dfw", "texas", " tx ")

    for prospect in raw_prospects:
        if len(verified_prospect_candidates) >= limit:
            break
        if len(pages) >= page_attempt_limit:
            break
        url = prospect_source_url(prospect)
        if payload.local_fixture_only:
            internal_crm_source = payload.context.get("source") == "internal_crm"
            fixture_contacts: list[dict[str, object]] = []
            contact_source = "internal_crm" if internal_crm_source else "local_fixture"
            contact_real = internal_crm_source
            raw_contacts = prospect.get("contacts") if internal_crm_source else None
            if isinstance(raw_contacts, list):
                for contact in raw_contacts:
                    if not isinstance(contact, dict):
                        continue
                    for key, kind in (("email", "email"), ("phone", "phone")):
                        value = contact.get(key)
                        if isinstance(value, str) and value.strip():
                            fixture_contacts.append(
                                {
                                    "kind": kind,
                                    "value": value.strip(),
                                    "source_url": f"crm://{contact.get('id') or prospect.get('prospect_id') or prospect.get('company')}",
                                    "real": contact_real,
                                    "via": contact_source,
                                }
                            )
            if not fixture_contacts:
                for key, kind in (
                    ("email", "email"),
                    ("phone", "phone"),
                    ("contact_email", "email"),
                    ("contact_phone", "phone"),
                ):
                    value = prospect.get(key)
                    if isinstance(value, str) and value.strip():
                        fixture_contacts.append(
                            {
                                "kind": kind,
                                "value": value.strip(),
                                "source_url": (
                                    f"crm://{prospect.get('prospect_id') or prospect.get('company')}"
                                    if internal_crm_source
                                    else f"fixture://{prospect.get('prospect_id') or prospect.get('company')}"
                                ),
                                "real": contact_real,
                                "via": contact_source,
                            }
                        )
            if not fixture_contacts and internal_crm_source:
                # Tenant-owned CRM identity is already authoritative.  A
                # missing phone/email is an evidence gap for qualification,
                # not a reason to discard the company itself.
                company = prospect.get("company") or prospect.get("name")
                source_url = f"crm://{prospect.get('prospect_id') or prospect.get('id') or company}"
                product_description = str(prospect.get("product_description") or prospect.get("description") or "")
                research_summary = str(
                    prospect.get("research_summary")
                    or prospect.get("automation_opportunity")
                    or product_description
                    or "Tenant-owned internal CRM company record."
                )
                pages.append(
                    {
                        "url": source_url,
                        "real": True,
                        "status_code": None,
                        "title": company,
                        "error": None,
                        "company": company,
                        "domain": prospect.get("domain"),
                        "identity_status": "verified",
                        "source_reliability": "tenant_internal_crm",
                        "identity_evidence_urls": [],
                        "evidence_class": "tenant_internal_crm",
                    }
                )
                verified_prospect_candidates.append(
                    {
                        **prospect,
                        "company": company,
                        "product_description": product_description,
                        "research_summary": research_summary,
                        "real": True,
                        "source": "internal_crm",
                        "identity_status": "verified",
                        "identity_evidence_urls": [],
                        "sources": [],
                        "observed_contacts": [],
                    }
                )
                continue
            if not fixture_contacts and not payload.collect_contacts:
                # An identity-only fixture proves the company, not a contact field.
                company = prospect.get("company") or prospect.get("name")
                source_url = f"fixture://{prospect.get('prospect_id') or prospect.get('id') or company}"
                description = str(
                    prospect.get("product_description")
                    or prospect.get("description")
                    or prospect.get("automation_opportunity")
                    or "Local fixture company record."
                )
                research_summary = str(
                    prospect.get("research_summary") or prospect.get("automation_opportunity") or description
                )
                pages.append(
                    {
                        "url": source_url,
                        "real": False,
                        "status_code": None,
                        "title": company,
                        "error": None,
                        "company": company,
                        "domain": prospect.get("domain"),
                        "identity_status": "verified",
                        "source_reliability": "local_fixture",
                        "identity_evidence_urls": [source_url],
                        "evidence_class": "fixture",
                    }
                )
                verified_prospect_candidates.append(
                    {
                        **prospect,
                        "company": company,
                        "real": False,
                        "source": "local_fixture",
                        "product_description": description,
                        "research_summary": research_summary,
                        "identity_status": "verified",
                        "identity_evidence_urls": [source_url],
                        "sources": prospect.get("sources") if isinstance(prospect.get("sources"), list) else [],
                        "observed_contacts": [],
                    }
                )
                continue
            if not fixture_contacts:
                unobserved.append(
                    {
                        "company": prospect.get("company"),
                        "reason": "no_contact_in_internal_crm"
                        if internal_crm_source
                        else "no_contact_in_local_fixture",
                        "prospect_id": prospect.get("prospect_id"),
                    }
                )
                continue
            source_url = str(fixture_contacts[0]["source_url"])
            fixture_identity_evidence = [source_url]
            product_description = str(
                prospect.get("product_description")
                or prospect.get("description")
                or prospect.get("automation_opportunity")
                or "Tenant-owned internal CRM company record."
            )
            research_summary = str(
                prospect.get("research_summary")
                or prospect.get("automation_opportunity")
                or product_description
                or "Tenant-owned internal CRM company record."
            )
            pages.append(
                {
                    "url": source_url,
                    "real": contact_real,
                    "status_code": None,
                    "title": prospect.get("company"),
                    "error": None,
                    "company": prospect.get("company"),
                    "domain": prospect.get("domain"),
                    "identity_status": "verified",
                    "source_reliability": "tenant_internal_crm" if internal_crm_source else "local_fixture",
                    "identity_evidence_urls": fixture_identity_evidence,
                    "evidence_class": "tenant_internal_crm" if internal_crm_source else "fixture",
                }
            )
            # Local fixtures are authoritative test data. Promote the
            # observed fixture company into the same verified identity stream
            # used by public research so acceptance never depends on the raw
            # discovery payload.
            verified_prospect_candidates.append(
                {
                    **prospect,
                    "real": contact_real,
                    "source": contact_source,
                    "product_description": product_description,
                    "research_summary": research_summary,
                    "identity_status": "verified",
                    "identity_evidence_urls": fixture_identity_evidence,
                    "evidence_class": "tenant_internal_crm" if internal_crm_source else "fixture",
                    "sources": prospect.get("sources") if isinstance(prospect.get("sources"), list) else [],
                }
            )
            for item in fixture_contacts if payload.collect_contacts else []:
                observed_contacts.append(
                    {
                        **item,
                        "company": prospect.get("company"),
                        "domain": prospect.get("domain"),
                        "website": str(prospect.get("website") or prospect.get("url") or ""),
                        "product_description": str(prospect.get("product_description") or ""),
                        "research_summary": str(prospect.get("research_summary") or ""),
                        "sources": prospect.get("sources") if isinstance(prospect.get("sources"), list) else [],
                        "prospect_id": prospect.get("prospect_id"),
                        "identity_status": "verified",
                        "identity_evidence_urls": fixture_identity_evidence,
                        "evidence_class": "tenant_internal_crm" if internal_crm_source else "fixture",
                        "contact_role_status": "verified" if prospect.get("role") else "unverified",
                        "contact_role_evidence": "bound prospect role" if prospect.get("role") else None,
                    }
                )
            continue
        if str(payload.context.get("source") or "") == "external_crm":
            # Provider-backed CRM observations are already authoritative API
            # observations. Do not route them through public web fetching or
            # synthesize a contact when HubSpot returned none.
            provider_id = str(prospect.get("provider_record_id") or prospect.get("id") or "").strip()
            source_url = (
                f"hubspot://companies/{provider_id}"
                if provider_id
                else f"hubspot://companies/{prospect.get('company') or 'search'}"
            )
            contacts = [item for item in (prospect.get("contacts") or []) if isinstance(item, dict)]
            pages.append(
                {
                    "url": source_url,
                    "real": True,
                    "status_code": None,
                    "title": prospect.get("company"),
                    "error": None,
                    "company": prospect.get("company"),
                    "domain": prospect.get("domain"),
                    "identity_status": "verified",
                    "source_reliability": "hubspot_crm",
                    "identity_evidence_urls": [source_url],
                    "evidence_class": "external_crm_observation",
                }
            )
            if not contacts:
                unobserved.append(
                    {
                        "company": prospect.get("company"),
                        "reason": "no_contact_in_external_crm",
                        "prospect_id": prospect.get("prospect_id"),
                    }
                )
                continue
            observed_contacts_for_prospect: list[dict[str, object]] = []
            for contact in contacts:
                contact_map = contact if isinstance(contact, dict) else {}
                contact_id = str(contact_map.get("id") or "").strip()
                raw_contact_properties = contact_map.get("properties")
                contact_properties = raw_contact_properties if isinstance(raw_contact_properties, dict) else {}
                email = str(contact_properties.get("email") or contact_map.get("email") or "").strip()
                phone = str(contact_properties.get("phone") or contact_map.get("phone") or "").strip()
                contact_observation = {
                    "id": contact_id or None,
                    "kind": "email" if email else "phone" if phone else "contact",
                    "value": email or phone or contact_id,
                    "email": email or None,
                    "phone": phone or None,
                    "source_url": (f"hubspot://contacts/{contact_id}" if contact_id else source_url),
                    "real": True,
                    "via": "external_crm",
                    "company": prospect.get("company"),
                    "domain": prospect.get("domain"),
                    "website": prospect.get("website"),
                    "product_description": prospect.get("product_description"),
                    "research_summary": prospect.get("research_summary"),
                    "sources": prospect.get("sources") if isinstance(prospect.get("sources"), list) else [],
                    "prospect_id": prospect.get("prospect_id"),
                    "identity_status": "verified",
                    "identity_evidence_urls": [source_url],
                    "evidence_class": "external_crm_observation",
                }
                observed_contacts_for_prospect.append(contact_observation)
                observed_contacts.append(contact_observation)
            verified_prospect_candidates.append(
                {
                    **prospect,
                    "real": True,
                    "source": "external_crm",
                    "identity_status": "verified",
                    "identity_evidence_urls": [source_url],
                    "observed_contacts": observed_contacts_for_prospect,
                    "contacts": observed_contacts_for_prospect,
                    "sources": prospect.get("sources") if isinstance(prospect.get("sources"), list) else [source_url],
                }
            )
            continue
        if url is None:
            unobserved.append(
                {
                    "company": prospect.get("company"),
                    "reason": "no_url",
                    "prospect_id": prospect.get("prospect_id"),
                }
            )
            continue
        if url in seen_urls:
            duplicate_url_count += 1
            continue
        seen_urls.add(url)
        snapshot = fetch_public_page(
            url_or_domain=url,
            timeout_seconds=payload.timeout_seconds,
            action_name=action_name,
            text_preview_chars=8000,
        )
        page_record: dict[str, object] = {
            "url": snapshot.url,
            "real": snapshot.real,
            "status_code": snapshot.status_code,
            "title": snapshot.title,
            "error": snapshot.error,
            "company": prospect.get("company"),
            "domain": prospect.get("domain") or page_host(snapshot.url),
            "fetched_at": datetime.now(UTC).isoformat(),
        }
        expected_host = str(prospect.get("domain") or "").lower().removeprefix("www.").split("/")[0]
        actual_host = page_host(snapshot.url)
        company_tokens = [
            token.lower()
            for token in re.findall(r"[a-z0-9]{3,}", str(prospect.get("company") or ""))
            if token.lower() not in {"the", "and", "inc", "llc", "company", "companies"}
        ]
        page_text = " ".join(
            part for part in (snapshot.title, snapshot.text_preview, snapshot.body_preview) if isinstance(part, str)
        ).lower()
        host_matches = bool(
            expected_host
            and actual_host
            and (actual_host == expected_host or actual_host.endswith(f".{expected_host}"))
        )
        directory_host = _is_directory_or_third_party_host(actual_host)
        directory_page = directory_host or _is_directory_or_third_party_page(page_text)
        page_tokens = _identity_tokens(page_text)
        company_matches = bool(company_tokens) and any(token in page_tokens for token in company_tokens)
        host_tokens = _host_identity_tokens(actual_host)
        host_identity_matches = bool(host_tokens) and any(token in page_tokens for token in host_tokens)
        industry_markers = _industry_evidence_markers(
            payload.context.get("industry")
            or prospect.get("industry")
            or prospect.get("research_summary")
            or prospect.get("company")
        )
        industry_evidence = any(marker in page_text for marker in industry_markers)
        locality_evidence = any(marker in page_text for marker in location_markers)
        identity_status = (
            "verified"
            if host_matches
            and not directory_page
            and industry_evidence
            and locality_evidence
            and (company_matches or host_identity_matches or len(company_tokens) <= 1)
            else "unverified"
        )
        page_record["identity_status"] = identity_status
        page_record["source_reliability"] = (
            "official" if host_matches and not directory_page else "directory_or_third_party"
        )
        page_record["identity_evidence_urls"] = [snapshot.url] if identity_status == "verified" else []
        pages.append(page_record)
        if not snapshot.real:
            unobserved.append({**page_record, "reason": snapshot.error or "page_fetch_failed"})
            continue
        if identity_status != "verified":
            # Directory pages may contain convincing contact data, but they do
            # not establish which individual company that data belongs to.
            # Follow only bounded external HTTPS links from the page, then run
            # the same host/name check against each linked page. Directory
            # hosts and generic labels remain unresolved.
            links = snapshot.extraction.get("links", []) if isinstance(snapshot.extraction, dict) else []
            source_host = page_host(snapshot.url)
            # Directory pages commonly place the actual company links after
            # navigation and advertising links.  Inspect a bounded prefix of
            # the extracted links; the global host cap still limits network
            # work and prevents an untrusted page from turning this into a
            # crawler.
            for link in links[:50] if isinstance(links, list) else []:
                if followed_directory_links >= limit * 3:
                    break
                if not isinstance(link, dict):
                    continue
                linked_url = link.get("url")
                label = str(link.get("text") or "").strip()
                if not isinstance(linked_url, str) or not linked_url.startswith("https://") or not label:
                    continue
                linked_host = page_host(linked_url)
                if (
                    not linked_host
                    or linked_host == source_host
                    or any(marker in linked_host for marker in _DIRECTORY_HOST_MARKERS)
                ):
                    continue
                if linked_host in followed_link_hosts:
                    continue
                followed_link_hosts.add(linked_host)
                followed_directory_links += 1
                linked_snapshot = fetch_public_page(
                    url_or_domain=linked_url,
                    timeout_seconds=payload.timeout_seconds,
                    action_name="research.observe_contacts",
                    text_preview_chars=8000,
                )
                linked_text = " ".join(
                    part
                    for part in (linked_snapshot.title, linked_snapshot.text_preview, linked_snapshot.body_preview)
                    if isinstance(part, str)
                ).lower()
                linked_actual_host = page_host(linked_snapshot.url)
                linked_title = str(linked_snapshot.title or "").strip()
                generic_link_label = label.lower() in {
                    "website",
                    "visit website",
                    "learn more",
                    "view website",
                    "view profile",
                    "get details",
                    "read more",
                }
                identity_label = linked_title if generic_link_label and linked_title else label
                tokens = [
                    token.lower()
                    for token in re.findall(r"[a-z0-9]{3,}", identity_label)
                    if token.lower() not in {"the", "and", "inc", "llc", "company", "companies", "website", "home"}
                ]
                host_tokens = _host_identity_tokens(linked_actual_host)
                identity_text_match = bool(tokens) and any(token in linked_text for token in tokens)
                host_text_match = bool(host_tokens) and any(token in linked_text for token in host_tokens)
                industry_text_match = any(marker in linked_text for marker in industry_markers)
                locality_text_match = any(marker in linked_text for marker in location_markers)
                if (
                    not linked_snapshot.real
                    or linked_actual_host != linked_host
                    or not industry_text_match
                    or not locality_text_match
                    or not (identity_text_match or host_text_match)
                ):
                    continue
                company_label = identity_label[:240] or linked_host
                candidate = {
                    **prospect,
                    "prospect_id": f"web:resolved:{linked_host}",
                    "company": company_label,
                    "domain": linked_host,
                    "website": linked_snapshot.url,
                    "url": linked_snapshot.url,
                    "source": "public_search",
                    "real": True,
                    "identity_status": "verified",
                    "identity_evidence_urls": [snapshot.url, linked_snapshot.url],
                    "sources": [snapshot.url, linked_snapshot.url],
                    "research_summary": " ".join(
                        part for part in (linked_snapshot.title, linked_snapshot.text_preview) if isinstance(part, str)
                    )[:1000],
                    "observed_contacts": [],
                }
                verified_prospect_candidates.append(candidate)
                extracted = (
                    extract_observed_contacts(
                        text=" ".join(
                            part
                            for part in (
                                linked_snapshot.title,
                                linked_snapshot.text_preview,
                                linked_snapshot.body_preview,
                            )
                            if isinstance(part, str)
                        ),
                        source_url=linked_snapshot.url,
                    )
                    if payload.collect_contacts
                    else []
                )
                for item in extracted:
                    contact = {
                        **item,
                        "company": candidate["company"],
                        "domain": linked_host,
                        "website": linked_snapshot.url,
                        "product_description": candidate.get("product_description", ""),
                        "research_summary": candidate["research_summary"],
                        "sources": candidate["sources"],
                        "prospect_id": candidate.get("prospect_id"),
                        "identity_status": "verified",
                        "identity_evidence_urls": candidate["identity_evidence_urls"],
                    }
                    observed_contacts.append(contact)
                    candidate["observed_contacts"].append(contact)
                if payload.collect_contacts and not extracted:
                    contact = {
                        "kind": None,
                        "value": None,
                        "source_url": linked_snapshot.url,
                        "real": True,
                        "company": candidate["company"],
                        "domain": linked_host,
                        "website": linked_snapshot.url,
                        "research_summary": candidate["research_summary"],
                        "sources": candidate["sources"],
                        "prospect_id": candidate.get("prospect_id"),
                        "identity_status": "verified",
                        "identity_evidence_urls": candidate["identity_evidence_urls"],
                    }
                    observed_contacts.append(contact)
                    candidate["observed_contacts"].append(contact)
                if len(verified_prospect_candidates) >= limit:
                    break
            unobserved.append({**page_record, "reason": "identity_unverified"})
            continue
        haystack = " ".join(
            part
            for part in (snapshot.title, snapshot.text_preview, snapshot.body_preview)
            if isinstance(part, str) and part
        )
        raw_sources = prospect.get("sources")
        sources = [
            str(source).strip()[:500]
            for source in (raw_sources if isinstance(raw_sources, list) else [])
            if isinstance(source, str) and source.strip()
        ]
        if snapshot.url and snapshot.url not in sources:
            sources.append(snapshot.url[:500])
        extracted = (
            extract_observed_contacts(text=haystack, source_url=snapshot.url) if payload.collect_contacts else []
        )
        if not extracted:
            if identity_status == "verified":
                # Identity verification is independent of contact extraction.
                # A real official company page remains a verified prospect even
                # when its contact details are absent or rendered by JavaScript.
                raw_research_summary = prospect.get("research_summary")
                research_summary = raw_research_summary if isinstance(raw_research_summary, str) else ""
                if not research_summary.strip():
                    raw_signals = prospect.get("signals")
                    signals = (
                        [str(signal).strip() for signal in raw_signals if isinstance(signal, str) and signal.strip()]
                        if isinstance(raw_signals, list)
                        else []
                    )
                    research_summary = " ".join(signals)
                raw_product_description = prospect.get("product_description")
                product_description = raw_product_description if isinstance(raw_product_description, str) else ""
                website = str(prospect.get("website") or prospect.get("url") or snapshot.url or "").strip()
                verified_prospect_candidates.append(
                    {
                        **prospect,
                        "website": website[:500],
                        "real": True,
                        "identity_status": "verified",
                        "identity_evidence_urls": page_record["identity_evidence_urls"],
                        "sources": sources,
                        "research_summary": research_summary.strip()[:1000],
                        "product_description": product_description.strip()[:1000],
                        "observed_contacts": [],
                    }
                )
                if payload.collect_contacts:
                    observed_contacts.append(
                        {
                            "kind": None,
                            "value": None,
                            "source_url": snapshot.url,
                            "real": True,
                            "company": prospect.get("company"),
                            "domain": page_record["domain"],
                            "website": str(prospect.get("website") or prospect.get("url") or snapshot.url)[:500],
                            "product_description": str(prospect.get("product_description") or "")[:1000],
                            "research_summary": str(prospect.get("research_summary") or "")[:1000],
                            "sources": sources,
                            "prospect_id": prospect.get("prospect_id"),
                            "identity_status": "verified",
                            "identity_evidence_urls": page_record["identity_evidence_urls"],
                        }
                    )
                if len(verified_prospect_candidates) >= limit:
                    break
            else:
                unobserved.append({**page_record, "reason": "no_contact_on_page"})
            continue

        raw_research_summary = prospect.get("research_summary")
        research_summary = raw_research_summary if isinstance(raw_research_summary, str) else ""
        if not research_summary.strip():
            raw_signals = prospect.get("signals")
            signals = (
                [str(signal).strip() for signal in raw_signals if isinstance(signal, str) and signal.strip()]
                if isinstance(raw_signals, list)
                else []
            )
            research_summary = " ".join(signals)
        raw_product_description = prospect.get("product_description")
        product_description = raw_product_description if isinstance(raw_product_description, str) else ""
        website = str(prospect.get("website") or prospect.get("url") or snapshot.url or "").strip()

        # A verified official page is itself a verified company artifact. It
        # must be promoted even when the page exposes no phone or email.
        verified_candidate = {
            **prospect,
            "website": website[:500],
            "real": True,
            "identity_status": "verified",
            "identity_evidence_urls": page_record["identity_evidence_urls"],
            "sources": sources,
            "research_summary": research_summary.strip()[:1000],
            "product_description": product_description.strip()[:1000],
            "observed_contacts": [],
        }
        verified_prospect_candidates.append(verified_candidate)

        for item in extracted:
            contact = {
                **item,
                "company": prospect.get("company"),
                "domain": page_record["domain"],
                "website": website[:500],
                "product_description": product_description.strip()[:1000],
                "research_summary": research_summary.strip()[:1000],
                "sources": sources,
                "prospect_id": prospect.get("prospect_id"),
                "identity_status": identity_status,
                "identity_evidence_urls": page_record["identity_evidence_urls"],
                "contact_role_status": "verified" if prospect.get("role") else "unverified",
                "contact_role_evidence": "bound prospect role" if prospect.get("role") else None,
            }
            observed_contacts.append(contact)
            verified_candidate["observed_contacts"].append(contact)

        if len(verified_prospect_candidates) >= limit:
            # The requested quantity is a terminal artifact cardinality. Keep
            # the raw page evidence collected so far, but do not promote extra
            # verified rows beyond the operator's requested count.
            break

    accepted_observation_urls = {
        str(item["source_url"])
        for item in observed_contacts
        if (item.get("real") is True or item.get("via") == "local_fixture")
        and item.get("kind") in {"email", "phone"}
        and str(item.get("value") or "").strip()
    }
    minimum = limit if payload.minimum_verified_quantity is None else payload.minimum_verified_quantity
    accept_met = (
        len(accepted_observation_urls) >= limit
        if payload.collect_contacts
        else len(verified_prospect_candidates) >= minimum
    )
    limitations = (
        ["results are limited to the supplied local fixture records"]
        if payload.local_fixture_only
        else ["contacts are extracted from fetched HTML text only", "javascript-only contact widgets are unobserved"]
        if payload.collect_contacts
        else ["public company identity is verified from fetched HTML text only"]
    )
    # A completed real page with no verified identity is insufficient evidence;
    # transport failures are never upgraded to valid-empty research outcomes.
    completed_identity_rejection = (
        not payload.collect_contacts
        and bool(raw_prospects)
        and not verified_prospect_candidates
        and bool(pages)
        and all(page.get("real") is True for page in pages)
    )
    empty_evidence = (
        not raw_prospects
        and bool(valid_empty_upstream)
        and all(
            item.get("evidence_coverage") != "incomplete"
            and item.get("source_action") == "web.research"
            and item["source_task_id"].strip()
            for item in valid_empty_upstream
        )
    ) or (
        completed_identity_rejection
        and all(
            prospect_source_url(prospect) in {page.get("url") for page in pages if page.get("real") is True}
            for prospect in raw_prospects
        )
    )
    if not payload.collect_contacts and minimum == 0 and not verified_prospect_candidates:
        accept_met = empty_evidence
    identity_urls: list[str] = []
    for candidate in verified_prospect_candidates:
        candidate_identity_urls = candidate.get("identity_evidence_urls")
        if candidate.get("real") is not True or not isinstance(candidate_identity_urls, list):
            continue
        identity_urls.extend(
            url for url in candidate_identity_urls if isinstance(url, str) and url.startswith("https://")
        )
    evidence_source_urls = sorted(accepted_observation_urls) if payload.collect_contacts else sorted(set(identity_urls))
    output = {
        "prospect_candidates": [
            {
                **prospect,
                "identity_status": next(
                    (
                        str(page.get("identity_status"))
                        for page in pages
                        if page.get("company") == prospect.get("company") and page.get("identity_status")
                    ),
                    prospect.get("identity_status", "unverified"),
                ),
                "identity_evidence_urls": next(
                    (
                        page.get("identity_evidence_urls")
                        for page in pages
                        if page.get("company") == prospect.get("company") and page.get("identity_evidence_urls")
                    ),
                    prospect.get("identity_evidence_urls", []),
                ),
            }
            for prospect in raw_prospects
        ],
        "verified_prospect_candidates": verified_prospect_candidates,
        "observed_contacts": observed_contacts,
        "observed_count": len(accepted_observation_urls)
        if payload.collect_contacts
        else len(verified_prospect_candidates),
        "contact_value_count": len(observed_contacts),
        "unobserved": unobserved,
        "pages": pages,
        "directory_link_resolution": {
            "followed_count": followed_directory_links,
            "unique_hosts": len(followed_link_hosts),
            "max_followed": limit * 3,
            "page_attempt_limit": page_attempt_limit,
        },
        "requested_quantity": limit,
        **({"minimum_verified_quantity": minimum} if payload.minimum_verified_quantity is not None else {}),
        "accept_met": accept_met,
        "research_gap": (
            "no verified candidates produced; public identity observation rejected all candidate sources"
            if not verified_prospect_candidates
            else None
        ),
        "valid_empty_result": (
            {
                "classification": "valid_empty",
                "reason": valid_empty_upstream[0]["reason"],
                "source_task_id": valid_empty_upstream[0]["source_task_id"],
                "source_action": valid_empty_upstream[0].get("source_action"),
                **(
                    {"evidence_coverage": "incomplete"}
                    if valid_empty_upstream[0].get("evidence_coverage") == "incomplete"
                    else {}
                ),
            }
            if not raw_prospects
            and valid_empty_upstream
            and not payload.collect_contacts
            and (minimum != 0 or empty_evidence)
            else {
                "classification": "valid_empty",
                "reason": "completed public identity verification rejected all candidate sources",
            }
            if completed_identity_rejection and (minimum != 0 or empty_evidence)
            else None
        ),
        "real": (
            any(item.get("real") is True for item in observed_contacts)
            if payload.collect_contacts
            else any(item.get("real") is True for item in verified_prospect_candidates)
        ),
        "limitations": limitations,
        "condition_observations": [
            {
                "condition_key": item["kind"],
                "value": item["value"],
                "source_url": item["source_url"],
                "real": item.get("real") is True,
            }
            for item in observed_contacts
        ],
        "evidence_quality": {
            "deduplication": {
                "input_count": len(raw_prospects),
                "unique_source_count": len(seen_urls),
                "duplicate_source_count": duplicate_url_count,
                "status": "complete",
            },
            "source_freshness": {
                "status": "captured",
                "field": "pages[].fetched_at",
            },
            "source_reliability": {
                "status": "classified",
                "field": "pages[].source_reliability",
            },
            "contact_role_verification": {
                "status": "verified_or_unverified",
                "field": "observed_contacts[].contact_role_status",
            },
            "rejection_reasons": [
                {"company": item.get("company"), "reason": item.get("reason")} for item in unobserved
            ],
        },
    }
    summary = (
        f"Observed contacts on {len(accepted_observation_urls)}/{limit} source page(s); "
        f"{len(unobserved)} unobserved; accept_met={accept_met}."
        if payload.collect_contacts
        else f"Verified {len(verified_prospect_candidates)} company identities "
        f"(minimum {minimum}, limit {limit}); {len(unobserved)} unresolved; accept_met={accept_met}."
    )
    evidence = EvidenceItem(
        evidence_type="action_result",
        evidence_source=f"tool.invoke.{action_name}",
        action_name=action_name,
        tool_provider="ajenda_internet",
        tenant_id=context.tenant_id,
        task_id=str(context.task_id),
        mission_id=str(context.mission_id) if context.mission_id else None,
        summary=summary,
        structured_payload={
            "observed_count": output["observed_count"],
            "requested_quantity": limit,
            "accept_met": accept_met,
            "unobserved_count": len(unobserved),
            "condition_observations": output["condition_observations"],
        },
        records_inspected=[str(page.get("url")) for page in pages if page.get("url")],
        records_changed=[],
        confidence=0.85 if accept_met else 0.55,
        limitations=list(limitations),
        provenance={
            "runtime_path": f"TaskDispatcher -> tool.invoke -> {action_name}",
            **(
                {"observation_source": "local_fixture", "internet_access": "none"}
                if payload.local_fixture_only
                else {
                    "network_egress_authority": "backend.services.network_egress.NetworkEgressAuthority",
                    "internet_access": "backend.services.internet.page_read",
                }
            ),
        },
        lineage=EvidenceLineage(
            artifact_evidence_id=f"observe-contacts:{context.task_id}",
            origin_type=EvidenceOriginType.SOURCE_OBSERVATION,
            source_identity=(
                EvidenceSourceIdentity(
                    source_system="fixture_data" if payload.local_fixture_only else "public_page",
                    source_record_id=evidence_source_urls[0],
                )
                if evidence_source_urls
                else None
            ),
            resolution=(EvidenceLineageResolution.KNOWN if evidence_source_urls else EvidenceLineageResolution.UNKNOWN),
        ),
        side_effect_class=effective_side_effect_class,
    )
    return ActionResult(
        action=action_name,
        provider="ajenda_internet",
        side_effect_class=effective_side_effect_class,
        output=output,
        evidence=[evidence],
        records_inspected=[str(page.get("url")) for page in pages if page.get("url")],
        summary=summary,
        confidence=0.85 if accept_met else 0.55,
    )


def research_verify_public_candidates(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    """Verify bound public companies without requiring or extracting contacts."""

    payload = ResearchVerifyPublicCandidatesInput.model_validate(invocation.input)
    return research_observe_contacts(
        invocation.model_copy(update={"input": payload.model_dump()}),
        context,
    )


def register_web_actions(registry: ActionRegistry) -> None:
    registry.register(
        ActionDefinition(
            name="web.page_read",
            handler=web_page_read,
            provider="ajenda_internet",
            input_model=WebPageReadInput,
            side_effect_class=SideEffectClass.EXTERNAL_READ,
        )
    )
    registry.register(
        ActionDefinition(
            name="research.verify_public_candidates",
            handler=research_verify_public_candidates,
            provider="ajenda_internet",
            input_model=ResearchVerifyPublicCandidatesInput,
            side_effect_class=SideEffectClass.INTERNAL_READ,
            side_effect_resolver=_research_observation_side_effect,
        )
    )
    registry.register(
        ActionDefinition(
            name="research.observe_contacts",
            handler=research_observe_contacts,
            provider="ajenda_internet",
            input_model=ResearchObserveContactsInput,
            side_effect_class=SideEffectClass.INTERNAL_READ,
            side_effect_resolver=_research_observation_side_effect,
        )
    )
    registry.register(
        ActionDefinition(
            name="research.verify_public_identity",
            handler=research_verify_public_identity,
            provider="ajenda_internet",
            input_model=ResearchVerifyPublicIdentityInput,
            side_effect_class=SideEffectClass.EXTERNAL_READ,
        )
    )
    registry.register(
        ActionDefinition(
            name="web.browser_session",
            handler=web_browser_session,
            provider="ajenda_internet",
            input_model=WebBrowserSessionInput,
            side_effect_class=SideEffectClass.EXTERNAL_READ,
        )
    )
    registry.register(
        ActionDefinition(
            name="web.open_write",
            handler=web_open_write,
            provider="ajenda_internet",
            input_model=WebOpenWriteInput,
            side_effect_class=SideEffectClass.EXTERNAL_WRITE,
        )
    )
