from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, TypedDict

from backend.db.tenant_session import activate_tenant_session
from backend.services.business_profile.context_resolver import default_company_and_domain
from backend.services.knowledge.knowledge_applicability import SourceConditionObservation
from backend.services.light_crm.records import LightCrmRecordService
from backend.services.light_crm.workflow import complete_internal_crm_upsert
from backend.services.mission_composition.interpretation.lexical import (
    valid_company_attribute_fields,
    valid_company_attribute_filter,
)
from backend.services.ontology.evidence_lineage import (
    EvidenceLineage,
    EvidenceLineageResolution,
    EvidenceOriginType,
    EvidenceSourceIdentity,
)
from backend.services.plugins.contracts import company_collection_attribute_scope, partition_company_attribute_matches
from backend.services.plugins.crm_client import (
    company_attribute_observations,
    company_contacts_observed,
    default_crm_client,
    is_live_external_crm_result,
)
from backend.services.tools.action_registry import ActionDefinition, ActionRegistry
from backend.services.tools.record_store import RecordStore, record_store_limitations, resolve_record_store
from backend.services.tools.schemas import (
    ActionResult,
    ActionRuntimeContext,
    EvidenceItem,
    FollowupDraftInput,
    RecordReadInput,
    RecordSearchInput,
    RecordWriteInput,
    RuntimeCredentialMaterial,
    SalesLeadInput,
    SideEffectClass,
    ToolInvocation,
)
from backend.services.tools.side_effect_resolvers import credential_reference_external_read


def _provider(context: ActionRuntimeContext) -> RecordStore:
    return resolve_record_store(context)


def _evidence(
    *,
    context: ActionRuntimeContext,
    action: str,
    provider: str,
    summary: str,
    payload: dict[str, Any],
    inspected: list[str] | None = None,
    changed: list[str] | None = None,
    side_effect_class: SideEffectClass = SideEffectClass.NONE,
    confidence: float | None = 1.0,
    source_observation: bool = False,
    source_identity: EvidenceSourceIdentity | None = None,
) -> EvidenceItem:
    return EvidenceItem(
        evidence_type="action_result",
        evidence_source=f"tool.invoke.{action}",
        action_name=action,
        tool_provider=provider,
        tenant_id=context.tenant_id,
        task_id=str(context.task_id),
        mission_id=str(context.mission_id) if context.mission_id is not None else None,
        summary=summary,
        structured_payload=payload,
        records_inspected=inspected or [],
        records_changed=changed or [],
        confidence=confidence,
        limitations=record_store_limitations(context),
        provenance={"runtime_path": "TaskDispatcher -> tool.invoke -> ActionRegistry"},
        lineage=(
            EvidenceLineage(
                artifact_evidence_id=f"action-result:{context.task_id}",
                origin_type=EvidenceOriginType.SOURCE_OBSERVATION,
                source_identity=source_identity,
                resolution=(
                    EvidenceLineageResolution.KNOWN
                    if source_identity is not None
                    else EvidenceLineageResolution.UNKNOWN
                ),
            )
            if source_observation
            else None
        ),
        side_effect_class=side_effect_class,
    )


def record_search(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = RecordSearchInput.model_validate(invocation.input)
    if payload.active_prospects_only:
        from backend.services.light_crm.schemas import ACTIVE_PROSPECT_LIFECYCLE_STAGES

        if payload.record_type != "contact" or payload.query or payload.filters or payload.limit > 20:
            raise ValueError("Existing prospect review requires a bounded active-contact collection")
        provider = _provider(context)
        records = []
        for stage in sorted(ACTIVE_PROSPECT_LIFECYCLE_STAGES):
            records.extend(
                provider.search_records(
                    tenant_id=context.tenant_id,
                    record_type="contact",
                    filters={"lifecycle_stage": stage},
                    limit=payload.limit + 1,
                )
            )
            if len(records) > payload.limit:
                raise ValueError("Stored prospects exceed complete review bound; narrow the requested scope")
        if not records:
            raise ValueError("No stored active prospect contacts; no follow-up drafts can be created")
        if len({str(row.get("id") or "") for row in records}) != len(records) or any(
            not row.get("id") or not row.get("source") for row in records
        ):
            raise ValueError("Invalid stored prospect identity or provenance")
    else:
        records = _provider(context).search_records(
            tenant_id=context.tenant_id,
            record_type=payload.record_type,
            query=payload.query,
            filters=payload.filters,
            limit=payload.limit,
        )
    inspected = [str(record["id"]) for record in records if "id" in record]
    # Preserve raw rows for auditability and expose a normalized alias for
    # composed qualification/drafting. Tenant-scoped internal rows are already
    # identity-bearing; they must not be treated like unverified public hits.
    crm_records: list[dict[str, Any]] = []
    for record in records:
        normalized = dict(record)
        normalized.setdefault("prospect_id", str(record.get("id") or ""))
        normalized.setdefault("company", record.get("name") or record.get("title"))
        normalized.setdefault("source", "internal_record")
        normalized.setdefault("identity_status", "verified")
        if payload.active_prospects_only:
            normalized["prospect_id"] = str(record["id"])
            normalized["company"] = record.get("company") or record.get("account_name") or record.get("name")
            normalized["existing_prospect_observed"] = True

        if payload.record_type == "account":
            # Bind observation to tenant-owned CRM relationships rather than
            # inventing contact data or falling back to public discovery.
            related_contacts = _provider(context).search_records(
                tenant_id=context.tenant_id,
                record_type="contact",
                filters={"account_id": str(record.get("id") or "")},
                limit=50,
            )
            if related_contacts:
                normalized["contacts"] = related_contacts
        crm_records.append(normalized)
    output = {
        "record_type": payload.record_type,
        "records": records,
        # Canonical mission artifact alias for the internal CRM → GTM path.
        # Keep ``records`` for existing callers and evidence consumers.
        "crm_records": crm_records,
        "count": len(crm_records),
        **(
            {"complete_active_prospect_collection": True, "selection_limit": payload.limit}
            if payload.active_prospects_only
            else {}
        ),
    }
    summary = f"Found {len(records)} {payload.record_type} record(s)."
    return ActionResult(
        action="record.search",
        provider="local_records",
        output=output,
        evidence=[
            _evidence(
                context=context,
                action="record.search",
                provider="local_records",
                summary=summary,
                payload=output,
                inspected=inspected,
                source_observation=True,
            )
        ],
        records_inspected=inspected,
        summary=summary,
        confidence=1.0,
    )


def record_read(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = RecordReadInput.model_validate(invocation.input)
    record = _provider(context).read_record(
        tenant_id=context.tenant_id,
        record_type=payload.record_type,
        record_id=payload.record_id,
    )
    raw_condition_observations = record.get("condition_observations", []) if record is not None else []
    if not isinstance(raw_condition_observations, list):
        raise ValueError("record condition_observations must be a list")
    condition_observations = tuple(
        SourceConditionObservation.model_validate(item) for item in raw_condition_observations
    )
    observation_keys = [
        (
            item.condition_key,
            tuple((subject.object_type.value, subject.object_id) for subject in item.subject_refs),
        )
        for item in condition_observations
    ]
    if len(observation_keys) != len(set(observation_keys)):
        raise ValueError("record condition_observations must be unique per condition and subject")
    output = {
        "record_type": payload.record_type,
        "record": record,
        "found": record is not None,
        "condition_observations": [item.model_dump(mode="json") for item in condition_observations],
    }
    summary = f"Read {payload.record_type} record {payload.record_id}: {'found' if record else 'not found'}."
    inspected = [payload.record_id] if record else []
    return ActionResult(
        action="record.read",
        provider="local_records",
        output=output,
        evidence=[
            _evidence(
                context=context,
                action="record.read",
                provider="local_records",
                summary=summary,
                payload=output,
                inspected=inspected,
                source_observation=True,
                source_identity=(
                    EvidenceSourceIdentity(
                        source_system="tenant_record_store",
                        source_record_id=f"{payload.record_type}:{payload.record_id}",
                    )
                    if record is not None
                    else None
                ),
            )
        ],
        records_inspected=inspected,
        summary=summary,
        confidence=1.0,
    )


def record_write(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = RecordWriteInput.model_validate(invocation.input)
    if payload.tenant_id is not None and payload.tenant_id != context.tenant_id:
        raise ValueError("record.write tenant_id must match the runtime tenant")

    composition_context = payload.context.get("source") == "mission_composition"
    if composition_context:
        enriched = [dict(item) for item in payload.context.get("enriched_prospects", []) if isinstance(item, dict)]
        prospects = enriched or [
            dict(item) for item in payload.context.get("qualified_prospects", []) if isinstance(item, dict)
        ]
        if not prospects:
            raise ValueError("record.write requires at least one qualified prospect")
    else:
        prospects = [dict(item) for item in payload.context.get("prospect_candidates", []) if isinstance(item, dict)]
    observed_contacts = [dict(item) for item in payload.context.get("observed_contacts", []) if isinstance(item, dict)]
    if prospects:
        persisted: list[dict[str, Any]] = []
        readback: list[dict[str, Any]] = []
        projections: list[dict[str, Any]] = []
        session = context.session_factory() if callable(context.session_factory) else None
        provider = None if session is not None else _provider(context)
        try:
            if session is not None:
                activate_tenant_session(session, context.tenant_id)
            for prospect in prospects:
                identity = str(
                    prospect.get("prospect_id")
                    or prospect.get("domain")
                    or prospect.get("company")
                    or prospect.get("name")
                    or ""
                ).strip()
                if not identity:
                    raise ValueError("record.write internal CRM prospect requires a stable identity")
                canonical_identity = identity.casefold()
                record_id = f"contact-ajenda-{hashlib.sha256(canonical_identity.encode()).hexdigest()[:20]}"
                matching_contacts = [
                    item
                    for item in observed_contacts
                    if canonical_identity
                    in {
                        str(item.get("prospect_id") or "").strip().casefold(),
                        str(item.get("domain") or "").strip().casefold(),
                        str(item.get("company") or item.get("name") or "").strip().casefold(),
                    }
                ]
                record_data = {
                    **prospect,
                    "id": record_id,
                    "source": "mission_composition",
                    "workflow_context": str(payload.context.get("workflow_context") or "crm"),
                    "canonical_identity": canonical_identity,
                    "lifecycle_stage": "observed",
                    "observed_contacts": matching_contacts,
                }
                store = LightCrmRecordService(session=session) if session is not None else None
                read_store = store if store is not None else provider
                assert read_store is not None
                existing = read_store.read_record(
                    tenant_id=context.tenant_id, record_type=payload.record_type, record_id=record_id
                )
                if session is not None:
                    written = complete_internal_crm_upsert(
                        session=session,
                        tenant_id=context.tenant_id,
                        record_type=payload.record_type,
                        data=record_data,
                        mission_id=str(context.mission_id) if context.mission_id else None,
                        task_id=str(context.task_id),
                        commit=False,
                    )
                    persisted_record_id = str(written.get("id") or record_id)
                    crm = LightCrmRecordService(session=session)
                    opportunities = crm.list_records(
                        tenant_id=context.tenant_id,
                        record_type="opportunity",
                        filters={"contact_id": persisted_record_id},
                        limit=1,
                    )
                    # The durable projection may be created by the workflow hook
                    # during this same transaction. Query by the stable contact
                    # identity as a fallback so the action result exposes the
                    # opportunity even when the filtered projection query does
                    # not see the freshly flushed JSON field yet.
                    if not opportunities:
                        opportunities = [
                            item
                            for item in crm.list_records(
                                tenant_id=context.tenant_id,
                                record_type="opportunity",
                                query=persisted_record_id,
                                limit=10,
                            )
                            if str(item.get("contact_id") or "") == persisted_record_id
                        ][:1]
                    if not opportunities:
                        opportunity = crm.ensure_opportunity_for_contact(
                            tenant_id=context.tenant_id,
                            contact=written,
                        )
                        if opportunity is not None:
                            opportunities = [opportunity]
                    timeline = crm.list_timeline(
                        tenant_id=context.tenant_id,
                        record_type=payload.record_type,
                        record_id=record_id,
                        limit=10,
                    )
                    projections.append(
                        {
                            "contact_id": persisted_record_id,
                            "account_id": written.get("account_id"),
                            "opportunity_id": opportunities[0].get("id") if opportunities else None,
                            "activity_ids": [item.get("id") for item in timeline if item.get("id")],
                        }
                    )
                else:
                    assert provider is not None
                    written = provider.write_record(
                        tenant_id=context.tenant_id,
                        record_type=payload.record_type,
                        record_id=record_id,
                        data=record_data,
                    )
                verified = read_store.read_record(
                    tenant_id=context.tenant_id,
                    record_type=payload.record_type,
                    record_id=str(written.get("id") or record_id),
                )
                if verified != written:
                    raise ValueError(f"record.write read-back verification failed for {record_id}")
                operation = "unchanged" if existing == written else ("updated" if existing else "created")
                persisted.append({**written, "operation": operation})
                readback.append(
                    {
                        "record_type": payload.record_type,
                        "record_id": str(written.get("id") or record_id),
                        "verified": True,
                        "content_sha256": hashlib.sha256(
                            json.dumps(verified, sort_keys=True, separators=(",", ":")).encode()
                        ).hexdigest(),
                    }
                )
            if session is not None:
                session.commit()
        except Exception:
            if session is not None:
                session.rollback()
            raise
        finally:
            if session is not None:
                session.close()
        changed = [str(item["id"]) for item in persisted]
        output = {
            "internal_crm_records": persisted,
            "crm_readback_records": readback,
            "persisted_count": len(persisted),
            "readback_verified_count": len(readback),
            "crm_projection_records": projections,
            "executed_at": datetime.now(UTC).isoformat(),
        }
        summary = f"Persisted and read-back verified {len(persisted)} Ajenda internal CRM record(s)."
        return ActionResult(
            action="record.write",
            provider="local_records",
            side_effect_class=SideEffectClass.INTERNAL_WRITE,
            output=output,
            evidence=[
                _evidence(
                    context=context,
                    action="record.write",
                    provider="local_records",
                    summary=summary,
                    payload=output,
                    inspected=changed,
                    changed=changed,
                    side_effect_class=SideEffectClass.INTERNAL_WRITE,
                )
            ],
            records_inspected=changed,
            records_changed=changed,
            summary=summary,
            confidence=1.0,
        )

    record = _provider(context).write_record(
        tenant_id=context.tenant_id,
        record_type=payload.record_type,
        record_id=payload.record_id,
        data=payload.data,
    )
    changed = [str(record["id"])]
    output = {
        "record_type": payload.record_type,
        "record": record,
        # Owner-authoritative event time: captured only after the write returns.
        "executed_at": datetime.now(UTC).isoformat(),
    }
    summary = f"Wrote {payload.record_type} record {record['id']} in local proof provider."
    return ActionResult(
        action="record.write",
        provider="local_records",
        side_effect_class=SideEffectClass.INTERNAL_WRITE,
        output=output,
        evidence=[
            _evidence(
                context=context,
                action="record.write",
                provider="local_records",
                summary=summary,
                payload=output,
                changed=changed,
                side_effect_class=SideEffectClass.INTERNAL_WRITE,
            )
        ],
        records_changed=changed,
        summary=summary,
        confidence=1.0,
    )


def sales_research(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = SalesLeadInput.model_validate(invocation.input)
    context_map = payload.context if isinstance(payload.context, dict) else {}
    bound_prospects = [dict(item) for item in (context_map.get("prospect_candidates") or []) if isinstance(item, dict)]
    targets = bound_prospects or [dict(payload.lead)]
    require_external_crm = bool(context_map.get("require_external_crm"))
    exact_name = require_external_crm and context_map.get("crm_match_mode") == "exact_name"
    bounded = require_external_crm and context_map.get("crm_match_mode") == "bounded_companies"
    collection = bounded or (require_external_crm and context_map.get("crm_match_mode") == "all_companies")
    quantity = context_map.get("requested_quantity")
    if bounded and (type(quantity) is not int or not 1 <= quantity <= 50):
        raise ValueError("Invalid bounded CRM quantity")
    if not bounded and quantity is not None:
        raise ValueError("Unexpected bounded CRM quantity")
    associated_contacts = context_map.get("include_associated_contacts") is True
    missing_fields = context_map.get("missing_attribute_fields")
    if missing_fields is not None and (not collection or not valid_company_attribute_fields(missing_fields)):
        raise ValueError("CRM missing attributes require a valid bound company collection")
    predicate = context_map.get("company_attribute_filter")
    if predicate is not None and (not collection or bounded or not valid_company_attribute_filter(predicate)):
        raise ValueError("CRM attribute filter requires a valid bound company collection")
    attribute_scope = company_collection_attribute_scope(missing_fields, predicate)
    if associated_contacts and not collection:
        raise ValueError("Associated contacts require a bound company collection")
    if collection:
        if bound_prospects or payload.lead or payload.account_id or payload.contact_id:
            raise ValueError("Unfiltered CRM collection cannot carry another target scope")
        targets = [{}]

    cred: RuntimeCredentialMaterial | dict[str, Any] | None = context.runtime_credentials.get(
        "sales.research"
    ) or context.runtime_credentials.get("crm.research")
    attempted_external = invocation.credential_reference is not None or cred is not None

    researched_prospects: list[dict[str, Any]] = []
    related_records: list[dict[str, Any]] = []
    crm_matches: list[dict[str, Any]] = []
    crm_records: list[dict[str, Any]] = []
    seen_crm_ids: set[str] = set()
    research_notes: list[str] = []
    inspected: list[str] = []
    sources: list[str] = []
    status_codes: list[int] = []
    any_external = False
    any_external_attempt_failed = False

    for target in targets:
        account_id = str(target.get("account_id") or (payload.account_id if not bound_prospects else "") or "")
        related: list[dict[str, Any]] = []
        if account_id:
            account = _provider(context).read_record(
                tenant_id=context.tenant_id, record_type="account", record_id=account_id
            )
            if account:
                related.append(account)

        if collection:
            company, domain = "", None
        elif bound_prospects or require_external_crm:
            # Explicit external reads and bound research targets both own their
            # identity. Never replace a missing name or domain with tenant profile data.
            company = str(target.get("company") or target.get("name") or "").strip()
            domain = str(target.get("domain") or "").strip() or None
            if not company and not domain:
                raise ValueError(
                    "sales.research requires each bound prospect to provide company/name or domain; "
                    "refusing tenant-profile substitution"
                )
        else:
            company, domain = default_company_and_domain(
                context=context,
                company=str(target.get("company", "") or ""),
                domain=str(target.get("domain", "") or "") or None,
            )

        if collection:

            class CollectionOptions(TypedDict, total=False):
                requested_quantity: int | None
                include_associated_contacts: bool
                attribute_fields: tuple[str, ...]
                association_predicate: dict[str, str]

            options: CollectionOptions = {}
            if bounded:
                options["requested_quantity"] = quantity
            if associated_contacts:
                options["include_associated_contacts"] = True
            if attribute_scope:
                options["attribute_fields"] = attribute_scope
            if predicate is not None and associated_contacts:
                options["association_predicate"] = predicate
            search = default_crm_client().list_companies(
                context=context, credential=cred, invocation=invocation, action_name="sales.research", **options
            )
            if search.selection_complete is not True if bounded else search.collection_complete is not True:
                raise ValueError(
                    f"HubSpot CRM collection incomplete: {search.error or 'missing completeness evidence'}"
                )
        else:
            search = default_crm_client().search(
                context=context,
                company=company,
                domain=domain or "",
                credential=cred,
                invocation=invocation,
                action_name="sales.research",
            )
        use_external = is_live_external_crm_result(
            source=search.source,
            real=search.real,
            error=search.error,
        )
        external_attempt_failed = bool(attempted_external and search.error)

        # Explicit HubSpot / CRM-read missions must not silently complete on brain fallback.
        if require_external_crm:
            if search.error:
                raise ValueError(
                    f"HubSpot CRM read failed and internal brain fallback is disabled for this mission: {search.error}"
                )
            if not use_external:
                raise ValueError(
                    "HubSpot CRM read required external records but no live HubSpot result was returned; "
                    "refusing Ajenda-brain fallback for explicit CRM read"
                )

        actual_matches = [item for item in search.results if isinstance(item, dict)]
        if predicate is not None:
            if len(actual_matches) != search.count or search.source != "hubspot":
                raise ValueError("CRM filtered collection scan incomplete")
            scan_records = actual_matches
            actual_matches, unknown_ids = partition_company_attribute_matches(
                scan_records,
                predicate,
                observation_scope=attribute_scope,
            )
            selected = {str(item["id"]) for item in actual_matches}
            if any(
                ("contacts" in item or "contact_association" in item)
                and (not associated_contacts or str(item["id"]) not in selected)
                for item in scan_records
            ):
                raise ValueError("CRM filtered collection contains out-of-scope contact evidence")
        if use_external:
            # Normalize only actual provider rows into the existing crm_records
            # artifact. Retain raw properties and identities for lineage.
            for item in actual_matches:
                if associated_contacts and not company_contacts_observed(item):
                    raise ValueError("CRM associated contact evidence incomplete")
                properties = item.get("properties")
                props = properties if isinstance(properties, dict) else {}
                provider_id = str(item.get("id") or "").strip()
                observed_name = str(props.get("name") or "").strip()
                if not provider_id:
                    continue
                if exact_name and observed_name.casefold() != company.casefold():
                    continue
                if provider_id in seen_crm_ids:
                    continue
                seen_crm_ids.add(provider_id)
                row = {
                    **item,
                    "id": provider_id,
                    "provider_record_id": provider_id,
                    "source": search.source,
                    "research_source": search.source,
                    "research_real": True,
                    "real": True,
                    "prospect_id": provider_id,
                    "identity_status": "verified",
                    "provider_properties": props,
                    "company": observed_name or None,
                    "domain": props.get("domain") or None,
                    "website": props.get("website") or None,
                    "product_description": props.get("description")
                    or "No product description was provided by the CRM.",
                    "research_summary": f"Observed CRM record {provider_id} through the governed adapter.",
                    "sources": [f"hubspot://companies/{provider_id}"] if search.source == "hubspot" else [],
                }
                # CRM absence remains absence; do not synthesize properties.
                if missing_fields:
                    observations = company_attribute_observations(item, attribute_scope)
                    row["missing_information"] = {field: observations[field] for field in missing_fields}
                crm_records.append(row)
        notes = (
            [f"external CRM plugin search via {search.source} (count={search.count})"]
            if use_external
            else [f"Ajenda central brain search (count={search.count})"]
        )
        if external_attempt_failed:
            notes.append(f"external attempt failed: {search.error}; used internal brain fallback")

        researched = {
            **target,
            "crm_matches": actual_matches if predicate is not None else search.results,
            "research_notes": notes,
            "research_source": search.source,
            "research_real": True,
            "plugin_required": use_external,
            "hybrid_mode": external_attempt_failed,
        }
        if related:
            researched["related_records"] = related
        if search.status_code is not None:
            researched["research_status_code"] = search.status_code
            status_codes.append(search.status_code)
        researched_prospects.append(researched)

        related_records.extend(related)
        crm_matches.extend(
            actual_matches if predicate is not None else [item for item in search.results if isinstance(item, dict)]
        )
        research_notes.extend(notes)
        sources.append(search.source)
        any_external = any_external or use_external
        any_external_attempt_failed = any_external_attempt_failed or external_attempt_failed
        inspected.extend(str(item["id"]) for item in related if item.get("id"))
        inspected.extend(str(item["id"]) for item in search.results if isinstance(item, dict) and item.get("id"))

    # Keep the direct-action response shape while emitting the declared discovery
    # artifact consumed by observe/qualify/enrich. The provider payload is
    # normalized from observed CRM properties; no contact or business fact is
    # synthesized when HubSpot did not return it.
    prospect_candidates: list[dict[str, Any]] = []
    for researched in researched_prospects:
        if require_external_crm:
            # A zero-hit response must not become a verified placeholder.
            continue
        candidate = dict(researched)
        matches = [item for item in (researched.get("crm_matches") or []) if isinstance(item, dict)]
        match = matches[0] if matches else {}
        raw_properties = match.get("properties")
        properties = raw_properties if isinstance(raw_properties, dict) else {}
        provider_id = str(match.get("id") or "").strip()
        company = str(properties.get("name") or candidate.get("company") or "").strip()
        domain = str(properties.get("domain") or candidate.get("domain") or "").strip() or None
        website = str(properties.get("website") or "").strip() or (f"https://{domain}" if domain else None)
        product_description = str(properties.get("description") or "").strip()
        if not product_description:
            product_description = "No product description was provided by HubSpot CRM."
        research_summary = (
            f"Observed HubSpot CRM company record {provider_id or company}. "
            f"Provider properties were read through the governed CRM adapter."
        )
        source_reference = f"hubspot://companies/{provider_id}" if provider_id else "hubspot://companies/search"
        candidate.update(
            {
                "id": provider_id or candidate.get("id"),
                "prospect_id": provider_id or candidate.get("prospect_id") or company,
                "company": company,
                "domain": domain,
                "website": website,
                "product_description": product_description,
                "research_summary": research_summary,
                "sources": [source_reference],
                "source": "external_crm",
                "research_source": "external_crm",
                "research_real": True,
                "real": True,
                "identity_status": "verified",
                "provider_record_id": provider_id or None,
                "provider_properties": properties,
            }
        )
        if isinstance(match.get("contacts"), list):
            candidate["contacts"] = [item for item in match["contacts"] if isinstance(item, dict)]
        prospect_candidates.append(candidate)

    if require_external_crm:
        prospect_candidates = [dict(row) for row in crm_records]

    # Existing single-lead callers remain valid while composed runtime nodes
    # consume the canonical prospect_candidates artifact.
    first_target = targets[0] if targets else {}
    unique_sources = list(dict.fromkeys(sources))
    output: dict[str, Any] = {
        "lead": first_target,
        "related_records": related_records,
        "crm_matches": crm_matches,
        "crm_records": crm_records,
        "research_notes": research_notes,
        "researched_prospects": researched_prospects,
        "prospect_candidates": prospect_candidates,
        "real": True,
        "plugin_required": any_external,
        "source": unique_sources[0] if len(unique_sources) == 1 else "mixed",
        "hybrid_mode": any_external_attempt_failed,
    }
    if collection:
        expected_count = len(actual_matches) if predicate is not None else search.count
        if len(crm_records) != expected_count:
            raise ValueError("CRM collection normalization lost provider identities")
        output["crm_collection"] = {
            "scope": "bounded_companies" if bounded else "all_companies",
            "complete": search.collection_complete,
            "page_count": search.page_count,
            "count": len(crm_records),
        }
        if bounded:
            output["crm_collection"].update(requested_quantity=quantity, selection_complete=search.selection_complete)
        if predicate is not None:
            output["crm_scan_records"] = scan_records
            output["crm_collection"].update(
                {
                    "attribute_filter": dict(predicate),
                    "scanned_count": len(scan_records),
                    "unknown_record_ids": unknown_ids,
                    "unknown_count": len(unknown_ids),
                    "result_status": "matches_found" if crm_records else "no_stored_matches",
                }
            )
        if associated_contacts:
            output["crm_collection"]["associated_contacts_complete"] = True
        if missing_fields:
            output["crm_collection"]["observed_attribute_fields"] = list(missing_fields)
            output["crm_collection"]["attribute_observations_complete"] = True
    if any_external_attempt_failed:
        output["external_attempt_failed"] = True
    if any_external and cred is not None:
        output["credential_reference"] = {
            "provider": getattr(getattr(cred, "reference", None), "provider", None)
            if not isinstance(cred, dict)
            else cred.get("provider"),
        }
        if len(status_codes) == 1:
            output["real_response"] = {"status_code": status_codes[0]}
        if invocation.idempotency_key:
            output["idempotency_key"] = invocation.idempotency_key

    inspected = list(dict.fromkeys(inspected))
    # ActionResult.provider is the registry owner and must remain the
    # registered ``ajenda_brain`` provider. External HubSpot provenance is
    # carried in the result payload/evidence source fields above.
    provider = "ajenda_brain"
    side_effect_class = (
        SideEffectClass.EXTERNAL_READ if invocation.credential_reference is not None else SideEffectClass.INTERNAL_READ
    )
    summary = f"Researched {len(researched_prospects)} prospect(s) with {len(crm_matches)} CRM match(es)." + (
        " via external plugin" if any_external else " via Ajenda brain"
    )
    confidence = 0.9 if any_external else 0.85
    return ActionResult(
        action="sales.research",
        provider=provider,
        side_effect_class=side_effect_class,
        output=output,
        evidence=[
            _evidence(
                context=context,
                action="sales.research",
                provider=provider,
                summary=summary,
                payload=output,
                inspected=inspected,
                side_effect_class=side_effect_class,
                confidence=confidence,
            )
        ],
        records_inspected=inspected,
        summary=summary,
        confidence=confidence,
    )


def _normalize_observed_lead(lead: dict[str, Any]) -> dict[str, Any]:
    """Map observe-contact records onto lead email/phone fields."""

    normalized = dict(lead)
    kind = str(normalized.get("kind") or "").strip().lower()
    value = str(normalized.get("value") or "").strip()
    if kind == "email" and value and not normalized.get("email"):
        normalized["email"] = value
    if kind == "phone" and value and not normalized.get("phone"):
        normalized["phone"] = value
    return normalized


def _is_invented_enrich_contact(lead: dict[str, Any]) -> bool:
    if lead.get("simulated") is True or lead.get("enrichment_mode") == "local_simulated":
        return True
    if str(lead.get("source") or "") == "local_gtm_heuristic":
        return True
    contacts = lead.get("contacts")
    if isinstance(contacts, list):
        for item in contacts:
            if not isinstance(item, dict):
                continue
            if item.get("simulated") is True or str(item.get("source") or "") == "local_gtm_heuristic":
                return True
    return False


def _has_real_contact(lead: dict[str, Any]) -> bool:
    """True only for a caller-supplied or observed mailbox/phone — not search snippets."""

    if _is_invented_enrich_contact(lead):
        return False
    email = str(lead.get("email") or "").strip()
    if email and "@" in email:
        local = email.split("@", 1)[0].lower()
        if local != "contact":
            return True
        if str(lead.get("source") or "") == "local_gtm_heuristic":
            return False
        return True
    if str(lead.get("phone") or "").strip():
        return True
    contacts = lead.get("contacts")
    if isinstance(contacts, list):
        for item in contacts:
            if not isinstance(item, dict):
                continue
            if item.get("real") is True and item.get("simulated") is not True:
                return True
            value = str(item.get("email") or item.get("value") or "").strip()
            if value and "@" in value and item.get("simulated") is not True:
                return True
    return False


def _merge_observed_contacts(
    prospects: list[dict[str, Any]], observed_contacts: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Attach observed contact artifacts to their matching prospect records."""

    if not observed_contacts:
        return prospects
    merged: list[dict[str, Any]] = []
    for prospect in prospects:
        item = dict(prospect)
        identities = {
            str(item.get(key) or "").strip().casefold()
            for key in ("prospect_id", "account_id", "domain", "company", "name")
            if str(item.get(key) or "").strip()
        }
        matches = [
            contact
            for contact in observed_contacts
            if identities
            & {
                str(contact.get(key) or "").strip().casefold()
                for key in ("prospect_id", "account_id", "domain", "company", "name")
                if str(contact.get(key) or "").strip()
            }
        ]
        if matches:
            existing = item.get("observed_contacts")
            prior = existing if isinstance(existing, list) else []
            item["observed_contacts"] = [*prior, *matches]
            for contact in matches:
                kind = str(contact.get("kind") or "").strip().casefold()
                value = str(contact.get("value") or "").strip()
                if contact.get("source_url") and not item.get("source_url"):
                    item["source_url"] = contact["source_url"]
                if kind == "email" and value and not item.get("email"):
                    item["email"] = value
                elif kind == "phone" and value and not item.get("phone"):
                    item["phone"] = value
        merged.append(item)
    return merged


def _first_lead_text(*values: Any) -> str:
    """Return explicit lead text without synthesizing missing facts."""

    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (list, tuple)):
            items = [str(item).strip() for item in value if isinstance(item, str) and item.strip()]
            if items:
                return "; ".join(items)
    return ""


def _lead_source_references(lead: dict[str, Any]) -> list[str]:
    """Preserve explicit source references used by qualification."""

    references: list[str] = []
    raw_sources = lead.get("sources")
    values: list[Any] = list(raw_sources) if isinstance(raw_sources, (list, tuple)) else []
    raw_identity_sources = lead.get("identity_evidence_urls")
    if isinstance(raw_identity_sources, (list, tuple)):
        values.extend(raw_identity_sources)
    values.extend((lead.get("source_url"), lead.get("website"), lead.get("url")))
    for value in values:
        if not isinstance(value, str):
            continue
        normalized = value.strip()
        if normalized and normalized not in references:
            references.append(normalized[:500])
    return references


def _ajenda_relevance(*, lead: dict[str, Any], context: dict[str, Any]) -> str:
    """Describe relevance only when the inputs contain an automation or intent signal."""

    opportunity = _first_lead_text(
        lead.get("automation_opportunity"),
        lead.get("workflow"),
        context.get("automation_opportunity"),
    )
    if opportunity:
        return f"Ajenda may be relevant to the observed automation opportunity: {opportunity[:500]}."
    intent = _first_lead_text(lead.get("intent"), context.get("intent"))
    if intent:
        return f"Ajenda may be relevant because the observed intent signal identifies a workflow to evaluate: {intent[:500]}."
    return ""


def _qualify_one(lead: dict[str, Any], *, context: dict[str, Any], account_id: str | None) -> dict[str, Any]:
    lead = _normalize_observed_lead(lead)
    fit_points = 0
    reasons: list[str] = []
    if lead.get("company") or account_id:
        fit_points += 35
        reasons.append("company/account context present")
    if lead.get("role") or lead.get("title"):
        fit_points += 25
        reasons.append("buyer role context present")
    if lead.get("intent") or context.get("intent"):
        fit_points += 25
        reasons.append("intent signal present")
    if _has_real_contact(lead):
        fit_points += 15
        reasons.append("contactability present")
    if lead.get("domain") or lead.get("url") or lead.get("signals"):
        fit_points += 15
        reasons.append("research signals present")
    if lead.get("source") == "public_search" or lead.get("source") == "internal_record":
        fit_points += 10
        reasons.append("sourced from research world-state")
    score = min(fit_points, 100)
    provider_record_basis = context.get("provider_source") == "hubspot"
    dimensions = {
        "business_fit": 10
        if (lead.get("company") or account_id)
        and (
            lead.get("industry")
            or lead.get("location")
            or account_id
            or (provider_record_basis and lead.get("identity_status") == "verified")
        )
        else 5
        if (lead.get("company") or account_id)
        else 0,
        "automation_opportunity": 10
        if lead.get("automation_opportunity") or lead.get("workflow") or context.get("automation_opportunity")
        else 5
        if lead.get("intent") or context.get("intent")
        else 0,
        "evidence_quality": 10
        if lead.get("identity_status") == "verified" and (lead.get("source_url") or lead.get("url"))
        else 8
        if lead.get("source") == "internal_record"
        else 4
        if lead.get("signals") or lead.get("source_url") or lead.get("url")
        else 0,
        "urgency": 10 if lead.get("urgency") else 5 if lead.get("intent") or context.get("intent") else 0,
    }
    score_10 = round(sum(dimensions.values()) / len(dimensions))
    mission_scoring = bool(context.get("mission_specific_scoring")) or "qualification_threshold_10" in context
    threshold_10 = int(context.get("qualification_threshold_10", 7) or 7)
    contactable = _has_real_contact(lead)
    identity_verified = (
        lead.get("identity_status") == "verified" or lead.get("source") == "internal_record" or bool(account_id)
    )
    # A composed qualification/ranking stage evaluates the persisted research
    # artifact. Public identity and evidence are sufficient to rank a prospect;
    # contactability is required later by enrichment/send authority. Isolated
    # sales.qualify calls retain the stricter contact gate.
    ranking_only = bool(context.get("ranking_only"))
    qualified = (
        identity_verified
        if ranking_only
        else (
            identity_verified and contactable
            if provider_record_basis
            else (
                score_10 >= threshold_10 and identity_verified
                if mission_scoring
                else contactable and lead.get("identity_status") != "unverified"
            )
        )
    )
    if qualified and provider_record_basis:
        reasons.append("verified HubSpot identity and observed contactability")
    if not qualified and (not contactable or lead.get("identity_status") == "unverified"):
        reasons.append("not qualified without an observed or supplied contact")
    if lead.get("identity_status") == "unverified":
        reasons.append("identity is unverified")
    return {
        "score": score,
        "score_10": score_10,
        "qualification_dimensions": dimensions,
        "qualification_threshold_10": threshold_10,
        "qualified": qualified,
        "reasons": reasons or ["insufficient local qualification signals"],
    }


def sales_qualify(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = SalesLeadInput.model_validate(invocation.input)
    prospects_in = [p for p in payload.prospects if isinstance(p, dict)]
    observed_contacts = [dict(item) for item in payload.context.get("observed_contacts", []) if isinstance(item, dict)]
    prospects_in = _merge_observed_contacts(prospects_in, observed_contacts)
    if not prospects_in and (payload.lead or payload.account_id):
        prospects_in = [dict(payload.lead)] if payload.lead else [{"account_id": payload.account_id}]

    qualified_prospects: list[dict[str, Any]] = []
    scored_prospects: list[dict[str, Any]] = []
    for index, prospect in enumerate(prospects_in):
        lead = _normalize_observed_lead(dict(prospect))
        # Mission-scoped industry/location are evidence constraints for every
        # bound prospect, not just the first seed lead.
        for field in ("industry", "location", "intent", "automation_opportunity"):
            if field not in lead and payload.context.get(field):
                lead[field] = payload.context[field]
        if payload.lead and index == 0:
            # Merge seed lead fields without overwriting bound prospect identity.
            for key, value in payload.lead.items():
                lead.setdefault(key, value)
        result = _qualify_one(lead, context=payload.context, account_id=payload.account_id)
        company = str(lead.get("company") or lead.get("name") or f"prospect-{index + 1}")[:160]
        sources = _lead_source_references(lead)
        website = _first_lead_text(lead.get("website"), lead.get("url"))
        if not website and lead.get("domain"):
            website = f"https://{str(lead['domain']).strip()}"
        product_description = _first_lead_text(
            lead.get("product_description"),
            lead.get("description"),
            lead.get("products_services"),
        )[:1000]
        research_summary = _first_lead_text(
            lead.get("research_summary"),
            lead.get("signals"),
            lead.get("research_notes"),
        )[:1000]
        qualification_evidence = {
            "qualification_dimensions": result["qualification_dimensions"],
            "qualification_reasons": result["reasons"],
            "source_references": sources,
        }
        entry = {
            **{k: v for k, v in lead.items() if k not in {"score", "qualified", "reasons"}},
            "prospect_id": str(lead.get("prospect_id") or lead.get("id") or f"qualify:{index}:{company}")[:80],
            "company": company,
            "website": website[:500],
            "product_description": product_description,
            "research_summary": research_summary,
            "sources": sources,
            "qualification_evidence": qualification_evidence,
            "ajenda_relevance": _ajenda_relevance(lead=lead, context=payload.context),
            "score": result["score"],
            "score_10": result["score_10"],
            "qualification_dimensions": result["qualification_dimensions"],
            "qualification_threshold_10": result["qualification_threshold_10"],
            "qualified": result["qualified"],
            "reasons": result["reasons"],
            "disqualifiers": [] if result["qualified"] else result["reasons"],
            "recommended_next_action": (
                "Proceed to the next governed stage using this qualified prospect."
                if result["qualified"]
                else "Gather the missing qualification evidence before advancing this prospect."
            ),
        }
        scored_prospects.append(entry)
        if result["qualified"]:
            qualified_prospects.append(entry)

    # Qualification is a ranked stage. Preserve every score for evidence, but
    # pass only the requested strongest rows to downstream enrichment/drafting.
    qualified_prospects.sort(key=lambda item: (-int(item.get("score_10") or 0), str(item.get("prospect_id") or "")))
    requested_quantity = int(payload.context.get("requested_quantity") or len(qualified_prospects) or 0)
    if requested_quantity > 0:
        qualified_prospects = qualified_prospects[:requested_quantity]

    primary = (
        qualified_prospects[0]
        if qualified_prospects
        else scored_prospects[0]
        if scored_prospects
        else _qualify_one(payload.lead, context=payload.context, account_id=payload.account_id)
    )
    score = int(primary.get("score") or 0)
    qualified = bool(primary.get("qualified"))
    output = {
        "score": score,
        "score_10": primary.get("score_10", 0),
        "qualification_dimensions": primary.get("qualification_dimensions", {}),
        "qualification_threshold_10": primary.get("qualification_threshold_10", 7),
        "qualified": qualified,
        "reasons": primary.get("reasons") or ["insufficient local qualification signals"],
        "qualified_prospects": qualified_prospects,
        "prospect_count": len(qualified_prospects),
        "scored_prospects": scored_prospects,
    }
    summary = f"Qualified {len(qualified_prospects)} prospect(s); primary score={score}, qualified={qualified}."
    return ActionResult(
        action="sales.qualify",
        provider="local_sales",
        output=output,
        evidence=[
            _evidence(
                context=context,
                action="sales.qualify",
                provider="local_sales",
                summary=summary,
                payload=output,
                confidence=0.72,
            )
        ],
        summary=summary,
        confidence=0.72,
    )


def sales_score_lead(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    result = sales_qualify(invocation, context)
    output = {
        "lead_score": result.output["score"],
        "score_band": "high" if result.output["score"] >= 75 else "medium" if result.output["score"] >= 50 else "low",
        "reasons": result.output["reasons"],
    }
    summary = f"Lead score is {output['lead_score']} ({output['score_band']})."
    return ActionResult(
        action="sales.score_lead",
        provider="local_sales",
        output=output,
        evidence=[
            _evidence(
                context=context,
                action="sales.score_lead",
                provider="local_sales",
                summary=summary,
                payload=output,
                confidence=0.72,
            )
        ],
        summary=summary,
        confidence=0.72,
    )


def sales_recommend_next_action(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = SalesLeadInput.model_validate(invocation.input)
    qualify_result = sales_qualify(invocation, context)
    score = int(qualify_result.output["score"])
    recommendation = "draft_followup" if score >= 60 else "research_more"
    rationale = (
        "Qualification score is high enough for follow-up."
        if score >= 60
        else "More account/contact context is needed."
    )
    output = {"recommendation": recommendation, "rationale": rationale, "lead": payload.lead, "score": score}
    summary = f"Recommended next action: {recommendation}."
    return ActionResult(
        action="sales.recommend_next_action",
        provider="local_sales",
        output=output,
        evidence=[
            _evidence(
                context=context,
                action="sales.recommend_next_action",
                provider="local_sales",
                summary=summary,
                payload=output,
                confidence=0.7,
            )
        ],
        summary=summary,
        confidence=0.7,
    )


def sales_draft_followup(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = FollowupDraftInput.model_validate(invocation.input)
    from backend.services.draft_generation import generate_and_persist_draft

    if payload.context.get("existing_prospect_followup") is True:
        from backend.services.light_crm.schemas import ACTIVE_PROSPECT_LIFECYCLE_STAGES

        if not payload.prospects or context.session_factory is None:
            raise ValueError("Existing prospect drafts require bound stored prospect records and durable artifacts")
        # Validate the whole source collection before generating any draft.
        targets = []
        seen = set()
        for row in payload.prospects:
            pid = row.get("id")
            name = row.get("name") or row.get("company")
            if (
                not isinstance(pid, str)
                or not pid
                or pid in seen
                or row.get("prospect_id") != pid
                or row.get("existing_prospect_observed") is not True
                or not row.get("source")
                or row.get("lifecycle_stage") not in ACTIVE_PROSPECT_LIFECYCLE_STAGES
                or not isinstance(name, str)
                or not name.strip()
                or len(name) > 160
                or any(ch in name for ch in "\r\n")
            ):
                raise ValueError("Existing prospect row lacks valid scoped identity")
            seen.add(pid)
            targets.append((pid, name, row.get("company"), row["source"]))
        drafts = []
        for pid, name, company, source in targets:
            result = generate_and_persist_draft(
                context,
                artifact_type="follow_up",
                topic=payload.topic,
                tone=payload.tone,
                recipient_name=name,
                extra_context={
                    "existing_prospect_followup": True,
                    "prospect_id": pid,
                    "prospect_company": company,
                    "record_source": source,
                },
            )
            if not result.get("artifact_id") or not result.get("draft"):
                raise ValueError("Durable follow-up draft missing")
            drafts.append(
                {
                    "prospect_id": pid,
                    "company": company,
                    "recipient_name": name,
                    "recipient": None,
                    "recipient_bound": False,
                    "subject": "Checking in about next steps",
                    "draft": result["draft"],
                    "artifact_id": result["artifact_id"],
                    "review_status": "pending",
                    "source": source,
                    "history_verified": False,
                }
            )
        output = {"introduction_drafts": drafts, "draft_count": len(drafts), "existing_prospect_followup": True}
        summary = f"Prepared {len(drafts)} pending-review follow-up drafts for stored prospects; nothing sent."
        return ActionResult(
            action=invocation.action,
            provider="local_sales",
            side_effect_class=SideEffectClass.NONE,
            output=output,
            evidence=[
                _evidence(
                    context=context,
                    action=invocation.action,
                    provider="local_sales",
                    summary=summary,
                    payload=output,
                    side_effect_class=SideEffectClass.NONE,
                )
            ],
            summary=summary,
        )
    output = generate_and_persist_draft(
        context,
        artifact_type="follow_up",
        topic=payload.topic,
        tone=payload.tone,
        recipient_name=payload.recipient_name,
        extra_context=payload.context,
    )
    mode = output.get("generation_mode", "template")
    summary = f"Drafted follow-up message ({mode}) without sending it."
    return ActionResult(
        action="sales.draft_followup",
        provider="local_sales",
        side_effect_class=SideEffectClass.NONE,
        output=output,
        evidence=[
            _evidence(
                context=context,
                action="sales.draft_followup",
                provider="local_sales",
                summary=summary,
                payload=output,
                confidence=0.8 if mode == "llm" else 0.74,
            )
        ],
        summary=summary,
        confidence=0.8 if mode == "llm" else 0.74,
    )


def sales_log_activity(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = RecordWriteInput.model_validate(invocation.input)
    write_invocation = ToolInvocation(
        action="record.write",
        input={
            "record_type": "activity",
            "record_id": payload.record_id,
            "data": payload.data,
        },
    )
    result = record_write(write_invocation, context)
    return ActionResult(
        action="sales.log_activity",
        provider="local_sales",
        side_effect_class=SideEffectClass.INTERNAL_WRITE,
        output=result.output,
        evidence=[
            _evidence(
                context=context,
                action="sales.log_activity",
                provider="local_sales",
                summary="Logged local sales activity.",
                payload=result.output,
                changed=result.records_changed,
                side_effect_class=SideEffectClass.INTERNAL_WRITE,
            )
        ],
        records_changed=result.records_changed,
        summary="Logged local sales activity.",
        confidence=1.0,
    )


def sales_create_followup_task(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    payload = RecordWriteInput.model_validate(invocation.input)
    write_invocation = ToolInvocation(
        action="record.write",
        input={
            "record_type": "task",
            "record_id": payload.record_id,
            "data": payload.data,
        },
    )
    result = record_write(write_invocation, context)
    return ActionResult(
        action="sales.create_followup_task",
        provider="local_sales",
        side_effect_class=SideEffectClass.INTERNAL_WRITE,
        output=result.output,
        evidence=[
            _evidence(
                context=context,
                action="sales.create_followup_task",
                provider="local_sales",
                summary="Created local follow-up task.",
                payload=result.output,
                changed=result.records_changed,
                side_effect_class=SideEffectClass.INTERNAL_WRITE,
            )
        ],
        records_changed=result.records_changed,
        summary="Created local follow-up task.",
        confidence=1.0,
    )


def register_sales_actions(registry: ActionRegistry) -> None:
    registry.register(
        ActionDefinition(
            name="record.search", handler=record_search, provider="local_records", input_model=RecordSearchInput
        )
    )
    registry.register(
        ActionDefinition(name="record.read", handler=record_read, provider="local_records", input_model=RecordReadInput)
    )
    registry.register(
        ActionDefinition(
            name="record.write",
            handler=record_write,
            provider="local_records",
            input_model=RecordWriteInput,
            side_effect_class=SideEffectClass.INTERNAL_WRITE,
        )
    )
    registry.register(
        ActionDefinition(
            name="sales.research",
            handler=sales_research,
            provider="ajenda_brain",
            input_model=SalesLeadInput,
            side_effect_class=SideEffectClass.INTERNAL_READ,
            side_effect_resolver=credential_reference_external_read,
            aliases=("crm.research", "crm.read"),
        )
    )
    registry.register(
        ActionDefinition(
            name="sales.qualify", handler=sales_qualify, provider="local_sales", input_model=SalesLeadInput
        )
    )
    registry.register(
        ActionDefinition(
            name="sales.score_lead", handler=sales_score_lead, provider="local_sales", input_model=SalesLeadInput
        )
    )
    registry.register(
        ActionDefinition(
            name="sales.recommend_next_action",
            handler=sales_recommend_next_action,
            provider="local_sales",
            input_model=SalesLeadInput,
        )
    )
    registry.register(
        ActionDefinition(
            name="sales.draft_followup",
            handler=sales_draft_followup,
            provider="local_sales",
            input_model=FollowupDraftInput,
            aliases=("gtm.message_draft",),
        )
    )
    registry.register(
        ActionDefinition(
            name="sales.log_activity",
            handler=sales_log_activity,
            provider="local_sales",
            input_model=RecordWriteInput,
            side_effect_class=SideEffectClass.INTERNAL_WRITE,
        )
    )
    registry.register(
        ActionDefinition(
            name="sales.create_followup_task",
            handler=sales_create_followup_task,
            provider="local_sales",
            input_model=RecordWriteInput,
            side_effect_class=SideEffectClass.INTERNAL_WRITE,
        )
    )
