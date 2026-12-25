"""Evaluate outcome-level acceptance from durable task outputs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def _reported_identity(row: object) -> tuple[str, str] | None:
    """Use the same company and website fields emitted by research_synthesize_report."""
    if not isinstance(row, dict) or row.get("identity_status") != "verified":
        return None
    company = row.get("company")
    website = row.get("website") or row.get("url") or ""
    if not isinstance(company, str) or not company.strip() or not isinstance(website, str):
        return None
    return company.strip().casefold(), website.strip()


def _aligned_report(report: dict[str, Any], identities: set[tuple[str, str]], minimum: int) -> bool:
    """A single consolidated report must account for distinct verified results."""
    rows = report.get("comparison")
    if not isinstance(rows, list) or len(rows) < minimum:
        return False
    seen: set[tuple[str, str]] = set()
    for row in rows:
        identity = _reported_identity(row)
        if identity is None or identity not in identities or identity in seen:
            return False
        seen.add(identity)
    return True


def verified_fallback_evidence(metadata: dict[str, Any], output: dict[str, Any]) -> dict[str, Any] | None:
    """Project server-bound verifier inputs and terminal evidence, not discovery counts."""
    invocation = metadata.get("tool_invocation")
    inp = invocation.get("input") if isinstance(invocation, dict) else None
    if (
        not isinstance(invocation, dict)
        or invocation.get("action") != "research.verify_public_candidates"
        or not isinstance(inp, dict)
        or type(inp.get("minimum_verified_quantity")) is not int
        or inp.get("minimum_verified_quantity") != 0
        or inp.get("collect_contacts") is not False
        or inp.get("local_fixture_only") is True
    ):
        return None
    return {
        "target": inp.get("requested_quantity"),
        "requested_quantity": output.get("requested_quantity"),
        "minimum_verified_quantity": output.get("minimum_verified_quantity"),
        "observed_count": output.get("observed_count"),
        "accept_met": output.get("accept_met"),
        "valid_empty_result": output.get("valid_empty_result"),
        "pages": output.get("pages"),
    }


def validate_verified_fallback(payload: Any, evidence: Any) -> tuple[str, ...]:
    """Require evidence even for an accepted empty selection, and enforce the original cap."""
    if not isinstance(evidence, dict) or not isinstance(payload, list):
        return ("verified result selection is missing bound evidence",)
    target = evidence.get("target")
    if (
        type(target) is not int
        or not 1 <= target <= 20
        or evidence.get("requested_quantity") != target
        or type(evidence.get("minimum_verified_quantity")) is not int
        or evidence.get("minimum_verified_quantity") != 0
        or type(evidence.get("observed_count")) is not int
        or evidence.get("observed_count") != len(payload)
        or evidence.get("accept_met") is not True
        or len(payload) > target
    ):
        return ("verified result selection does not satisfy its bound quantity contract",)
    pages = evidence.get("pages")
    real_urls = (
        {
            page["url"]
            for page in pages
            if isinstance(page, dict) and page.get("real") is True and isinstance(page.get("url"), str)
        }
        if isinstance(pages, list)
        else set()
    )
    if not payload:
        marker = evidence.get("valid_empty_result")
        if (
            not isinstance(marker, dict)
            or marker.get("classification") != "valid_empty"
            or not isinstance(marker.get("reason"), str)
            or not marker["reason"].strip()
            or marker.get("evidence_coverage") == "incomplete"
            or not (
                (
                    marker.get("source_action") == "web.research"
                    and isinstance(marker.get("source_task_id"), str)
                    and marker["source_task_id"].strip()
                )
                or (
                    isinstance(pages, list)
                    and bool(pages)
                    and all(isinstance(page, dict) and page.get("real") is True for page in pages)
                )
            )
        ):
            return ("zero verified results require attributable, completed observation evidence",)
    identities: set[tuple[str, str]] = set()
    for row in payload:
        identity = _reported_identity(row)
        if (
            identity is None
            or not identity[1]
            or identity in identities
            or row.get("real") is not True
            or not isinstance(row.get("identity_evidence_urls"), list)
            or not any(isinstance(url, str) and url in real_urls for url in row["identity_evidence_urls"])
        ):
            return ("verified result selection contains an unverified or duplicate identity",)
        identities.add(identity)
    return ()


def evaluate_mission_acceptance(*, tasks: list[Any], contract: dict[str, Any]) -> tuple[bool, list[str]]:
    """Return whether a composition mission produced its required deliverables."""

    if not contract:
        return True, []

    outputs: list[dict[str, Any]] = []
    for task in tasks:
        metadata = task.metadata_json if isinstance(getattr(task, "metadata_json", None), dict) else {}
        result = metadata.get("handler_result")
        if not isinstance(result, dict):
            continue
        nested = result.get("output")
        outputs.append(nested if isinstance(nested, dict) else result)

    reasons: list[str] = []

    def unique_records(key: str, *aliases: str) -> list[dict[str, Any]]:
        records: dict[str, dict[str, Any]] = {}
        for output in outputs:
            for output_key in (key, *aliases):
                raw_items = output.get(output_key, [])
                if isinstance(raw_items, dict):
                    raw_items = [raw_items]
                if not isinstance(raw_items, list):
                    continue
                for item in raw_items:
                    if not isinstance(item, dict):
                        continue
                    identity = str(
                        item.get("prospect_id")
                        or item.get("record_id")
                        or item.get("id")
                        or item.get("company")
                        or item.get("domain")
                        or item.get("artifact_id")
                        or len(records)
                    )
                    records[identity] = item
        return list(records.values())

    candidates = unique_records("prospect_candidates")
    # Public identity observation may promote directory links after the
    # discovery task has completed. Those verified identities are emitted by
    # the observation task and count toward the same candidate contract.
    observed_candidates = unique_records("verified_prospect_candidates")
    for item in observed_candidates:
        identity = str(item.get("prospect_id") or item.get("company") or item.get("domain") or "")
        if identity and not any(
            str(existing.get("prospect_id") or existing.get("company") or existing.get("domain") or "") == identity
            for existing in candidates
        ):
            candidates.append(item)
    qualified = unique_records("qualified_prospects")
    drafts = unique_records("introduction_drafts")
    if contract.get("require_bound_drafts"):
        drafts = [
            item
            for item in drafts
            if str(item.get("company") or item.get("prospect_id") or "").strip()
            and not str(item.get("company") or "").startswith("pending.binding")
        ]

    reports: list[dict[str, Any]] = []
    for output in outputs:
        report = output.get("research_report")
        if isinstance(report, dict):
            reports.append(report)

    business_reviews: list[dict[str, Any]] = []
    for output in outputs:
        review = output.get("business_review_report")
        if isinstance(review, dict):
            business_reviews.append(review)

    candidate_min = int(contract.get("candidate_min", 0) or 0)
    verified: list[dict[str, Any]] = []
    has_verification = any("verified_prospect_candidates" in output for output in outputs)
    fallback_target = contract.get("verified_candidate_target")
    if fallback_target is not None:
        # Do not satisfy a fallback by absence of a task or by raw search hits.
        # Read the actual completed verifier task's durable action/input binding.
        observed = []
        for task in tasks:
            metadata = getattr(task, "metadata_json", None)
            if getattr(task, "status", None) != "completed" or not isinstance(metadata, dict):
                continue
            result = metadata.get("handler_result")
            if not isinstance(result, dict):
                continue
            output = result.get("output", result)
            if not isinstance(output, dict):
                continue
            evidence = verified_fallback_evidence(metadata, output)
            if evidence is not None:
                observed.append((output.get("verified_prospect_candidates"), evidence))
        if (
            len(observed) != 1
            or observed[0][1]["target"] != fallback_target
            or validate_verified_fallback(*observed[0])
            or candidate_min != 0
            or not contract.get("require_verified_identity")
        ):
            reasons.append("required a completed and evidence-bound verified result selection")
    if contract.get("require_verified_identity"):
        # A public discovery row is only an input to identity observation. It
        # must never satisfy the terminal candidate count by itself. Prefer the
        # observation-stage promotion list and fall back to explicitly verified
        # rows for internal/legacy producers.
        verified = [item for item in observed_candidates if item.get("identity_status") == "verified"]
        # A terminal empty result is evidence. Only legacy producers without
        # a verification artifact can fall back to discovery.
        if not has_verification:
            verified = [item for item in candidates if item.get("identity_status") == "verified"]
        if len(verified) < candidate_min:
            reasons.append(f"required {candidate_min} verified prospect identities, produced {len(verified)}")
    elif len(candidates) < candidate_min:
        reasons.append(f"required at least {candidate_min} prospect candidates, produced {len(candidates)}")

    qualified_min = int(contract.get("qualified_min", 0) or 0)
    raw_threshold = contract.get("score_threshold_10")
    threshold = int(raw_threshold) if raw_threshold is not None else 7
    thresholded = [item for item in qualified if int(item.get("score_10", 0) or 0) >= threshold]
    if len(thresholded) < qualified_min:
        reasons.append(
            f"required at least {qualified_min} qualified prospects scoring {threshold}/10, produced {len(thresholded)}"
        )

    draft_min = int(contract.get("draft_min", 0) or 0)
    if len(drafts) < draft_min:
        reasons.append(f"required at least {draft_min} outreach drafts, produced {len(drafts)}")

    if contract.get("existing_prospect_followup_required"):
        reads, followups = [], []
        for task in tasks:
            md = getattr(task, "metadata_json", {}) or {}
            invocation = md.get("tool_invocation") or {}
            inp = invocation.get("input") or {}
            out = (md.get("handler_result") or {}).get("output") or {}
            if getattr(task, "status", None) != "completed":
                continue
            if invocation.get("action") == "record.search" and inp.get("active_prospects_only") is True:
                if out.get("complete_active_prospect_collection") is True and out.get("selection_limit") == inp.get(
                    "limit"
                ):
                    reads.append(out.get("crm_records"))
            if (
                invocation.get("action") == "sales.draft_followup"
                and (inp.get("context") or {}).get("existing_prospect_followup") is True
            ):
                followups.append(out.get("introduction_drafts"))
        aligned = False
        if (
            len(reads) == len(followups) == 1
            and isinstance(reads[0], list)
            and isinstance(followups[0], list)
            and reads[0]
        ):
            source = {row.get("id"): row for row in reads[0] if isinstance(row, dict)}
            generated = followups[0]
            artifact_ids = {row.get("artifact_id") for row in generated if isinstance(row, dict)}
            aligned = (
                len(source) == len(reads[0]) == len(generated) == len(artifact_ids)
                and {row.get("prospect_id") for row in generated if isinstance(row, dict)} == set(source)
                and all(
                    isinstance(row, dict)
                    and isinstance(row.get("artifact_id"), str)
                    and row["artifact_id"]
                    and row.get("recipient") is None
                    and row.get("recipient_bound") is False
                    and row.get("review_status") == "pending"
                    and row.get("history_verified") is False
                    and row.get("recipient_name")
                    == (source[row["prospect_id"]].get("name") or source[row["prospect_id"]].get("company"))
                    and row.get("source") == source[row["prospect_id"]].get("source")
                    and isinstance(row.get("draft"), str)
                    and row["draft"].strip()
                    for row in generated
                )
            )
        if not aligned:
            reasons.append("required one pending durable unsent draft for every observed existing prospect")
    report_required = bool(contract.get("research_report_required", False))
    opportunity_min = int(contract.get("market_opportunities_min", 0) or 0)
    if report_required and not reports:
        reasons.append("required a research_report artifact, produced 0")
    elif report_required and has_verification and contract.get("require_verified_identity") and candidate_min > 0:
        identities = {key for item in verified if (key := _reported_identity(item)) is not None}
        if not any(_aligned_report(report, identities, candidate_min) for report in reports):
            reasons.append(f"required a research_report matching at least {candidate_min} distinct verified identities")
    if contract.get("verified_service_report_required") or contract.get("service_breadth_recommendation_required"):
        from backend.services.mission_composition.service_comparison import (
            recommend_service_breadth,
            verified_service_labels,
        )

        source_rows = []
        service_reports = []
        for task in tasks:
            metadata = getattr(task, "metadata_json", None)
            if getattr(task, "status", None) != "completed" or not isinstance(metadata, dict):
                continue
            invocation = metadata.get("tool_invocation")
            result = metadata.get("handler_result")
            out = result.get("output") if isinstance(result, dict) else None
            if not isinstance(invocation, dict) or not isinstance(out, dict):
                continue
            if invocation.get("action") == "research.verify_public_candidates":
                source_rows.append(out.get("verified_prospect_candidates"))
            if invocation.get("action") == "research.synthesize_report":
                service_reports.append(out.get("research_report"))
        # Require the actual completed verifier and synthesis outputs, not
        # discovery fields or a report that invents labels.
        aligned_services = False
        if (
            len(source_rows) == 1
            and isinstance(source_rows[0], list)
            and source_rows[0]
            and len(service_reports) == 1
            and isinstance(service_reports[0], dict)
        ):
            expected: dict[tuple[str, str], list[str]] = {}
            for row in source_rows[0]:
                service_identity = _reported_identity(row)
                if service_identity is None or not service_identity[1] or service_identity in expected:
                    expected = {}
                    break
                labels = verified_service_labels(row)
                if not labels:
                    expected = {}
                    break
                expected[service_identity] = labels
            report = service_reports[0]
            rows = report.get("comparison")
            aligned_services = bool(
                expected
                and len(expected) >= candidate_min
                and isinstance(rows, list)
                and _aligned_report(report, set(expected), len(expected))
                and all(
                    isinstance(row, dict)
                    and (report_identity := _reported_identity(row)) is not None
                    and row.get("services") == expected.get(report_identity)
                    for row in rows
                )
            )
            if aligned_services and isinstance(rows, list) and contract.get("service_breadth_recommendation_required"):
                recommendation = recommend_service_breadth(rows)
                if recommendation["status"] != "conditional" or report.get("recommendation") != recommendation:
                    reasons.append(
                        "required a unique recommendation aligned to the confirmed service breadth criterion"
                    )
        if not aligned_services:
            reasons.append(
                "required a verified report with attributable website and service observations for every verified identity"
            )
    if any(
        contract.get(key)
        for key in (
            "mail_request_summary_required",
            "calendar_conflict_summary_required",
            "joint_commitment_summary_required",
        )
    ):
        from backend.services.tools.standalone_actions import (
            synthesize_calendar_conflict_observation,
            synthesize_joint_commitment_observation,
            synthesize_mail_request_observation,
        )

        mail_source = ("gtm.email_check", "include_body", "email_messages", ("query", "limit"))
        calendar_source = (
            "google_calendar.events_read",
            "require_complete",
            "calendar_events",
            ("calendar_id", "start", "end", "limit"),
        )
        lanes: tuple[
            tuple[str, tuple[tuple[str, str, str, tuple[str, ...]], ...], str, Callable[..., dict[str, Any]]], ...
        ] = (
            ("mail_request_summary_required", (mail_source,), "mail_requests", synthesize_mail_request_observation),
            (
                "calendar_conflict_summary_required",
                (calendar_source,),
                "calendar_conflicts",
                synthesize_calendar_conflict_observation,
            ),
            (
                "joint_commitment_summary_required",
                (mail_source, calendar_source),
                "joint_commitments",
                synthesize_joint_commitment_observation,
            ),
        )
        for required, sources, source_kind, synthesize in lanes:
            if not contract.get(required):
                continue
            observations: dict[str, list[dict[str, Any]]] = {source[2]: [] for source in sources}
            summaries = []
            for task in tasks:
                md = getattr(task, "metadata_json", {})
                if getattr(task, "status", None) != "completed" or not isinstance(md, dict):
                    continue
                invocation = md.get("tool_invocation") or {}
                inp = invocation.get("input") or {}
                out = (md.get("handler_result") or {}).get("output") or {}
                for read_action, flag, artifact, scope_fields in sources:
                    if invocation.get("action") == read_action and inp.get(flag) is True:
                        observation = out.get(artifact)
                        if isinstance(observation, dict) and all(
                            observation.get(k) == inp.get(k) for k in scope_fields
                        ):
                            observations[artifact].append(observation)
                if invocation.get("action") == "research.synthesize_report" and inp.get("source_kind") == source_kind:
                    summaries.append((inp.get("objective"), out.get("research_report")))
            try:
                aligned = (
                    len(summaries) == 1
                    and all(len(rows) == 1 for rows in observations.values())
                    and isinstance(summaries[0][0], str)
                    and synthesize(*(rows[0] for rows in observations.values()), summaries[0][0]) == summaries[0][1]
                )
            except (ValueError, TypeError, KeyError):
                aligned = False
            if not aligned:
                reasons.append(f"required an evidence-aligned {source_kind} report from completed source reads")
    if opportunity_min:
        opportunities = [
            item
            for report in reports
            for item in report.get("market_opportunities", [])
            if isinstance(item, dict) and str(item.get("title") or "").strip()
        ]
        if len(opportunities) < opportunity_min:
            reasons.append(
                f"required at least {opportunity_min} market opportunities in research_report, produced {len(opportunities)}"
            )

    if contract.get("business_review_required"):
        opportunities = [
            item
            for review in business_reviews
            for item in review.get("income_opportunities", [])
            if isinstance(item, dict) and str(item.get("title") or "").strip()
        ]
        if not business_reviews:
            reasons.append("required a business_review_report artifact, produced 0")
        elif len(opportunities) < int(contract.get("business_opportunities_min", 1) or 1):
            reasons.append(
                "required at least "
                f"{int(contract.get('business_opportunities_min', 1) or 1)} income opportunities in business_review_report, "
                f"produced {len(opportunities)}"
            )

    # The source-search stage may also emit ``crm_records`` (for example,
    # account rows used to bind contact observation).  For persistence
    # acceptance, prefer the producer's explicit persisted-record contract so
    # read-back and projection evidence are compared against the records that
    # were actually written, not against upstream source rows.
    crm_records = unique_records("internal_crm_records")
    if not crm_records:
        crm_records = unique_records("crm_records", "records", "internal_records")
    crm_min = int(contract.get("internal_crm_records_min", 0) or 0)
    if len(crm_records) < crm_min:
        reasons.append(f"required at least {crm_min} persisted internal CRM records, produced {len(crm_records)}")
    if contract.get("internal_crm_readback_required"):
        verified_ids = {
            str(item.get("record_id"))
            for output in outputs
            for item in output.get("crm_readback_records", [])
            if isinstance(item, dict) and item.get("verified") is True and item.get("record_id")
        }
        persisted_ids = {str(item.get("id")) for item in crm_records if item.get("id")}
        missing_readback = sorted(persisted_ids - verified_ids)
        if not persisted_ids or missing_readback:
            reasons.append(
                "required verified internal CRM read-back evidence for every persisted record; "
                f"missing {len(missing_readback) if persisted_ids else crm_min}"
            )

    opportunity_min = int(contract.get("internal_crm_opportunities_min", 0) or 0)
    if opportunity_min:
        persisted_contact_ids = {str(item.get("id")) for item in crm_records if item.get("id")}
        projections = [
            item for output in outputs for item in output.get("crm_projection_records", []) if isinstance(item, dict)
        ]
        projected_opportunities = {
            str(item.get("contact_id"))
            for item in projections
            if item.get("contact_id") in persisted_contact_ids and item.get("opportunity_id")
        }
        if len(projected_opportunities) < opportunity_min:
            reasons.append(
                "required an internal CRM opportunity projection for every persisted record; "
                f"produced {len(projected_opportunities)} of {opportunity_min}"
            )

    return not reasons, reasons
