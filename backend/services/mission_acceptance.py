"""Evaluate outcome-level acceptance from durable task outputs."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from backend.domain.evidence import EvidenceRecord
    from backend.domain.execution_task import ExecutionTask
    from backend.domain.mission import Mission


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


def _verify_approved_profile_read(
    *, session: Session, mission: Mission, task: ExecutionTask, evidence: EvidenceRecord
) -> dict[str, object]:
    """Reconcile the canonical read receipt to its tenant-owned approved source."""
    from backend.repositories.business_profile_repository import BusinessProfileRepository
    from backend.services.business_profile.record_sync import build_approved_profile_observation
    from backend.services.tools.evidence_bridge import require_canonical_tool_action_evidence
    from backend.services.tools.mission_input_binding import handler_output_for_task
    from backend.services.tools.schemas import SideEffectClass

    item = require_canonical_tool_action_evidence(
        session=session,
        record=evidence,
        expected_action="retrieval.hybrid_search",
        expected_role=None,
    )
    output = handler_output_for_task(task)
    profile = BusinessProfileRepository(session).get_active_profile_for_tenant(tenant_id=mission.tenant_id)
    payload = output.get("business_profile_facts")
    if (
        item.structured_payload != output
        or item.side_effect_class != SideEffectClass.INTERNAL_READ
        or item.tool_provider != "local_retrieval"
        or item.collection_status != "collected"
        or item.provenance.get("profile_hit_count") != 1
        or profile is None
        or not profile.approved_facts
        or not isinstance(payload, dict)
        or payload != build_approved_profile_observation(profile)
        or output.get("business_profile") != payload
        or not payload["profile_brief"].get("facts")
    ):
        raise ValueError("approved profile result is missing or differs from the tenant source")
    return {"profile_id": str(profile.id), "approved_fact_count": len(profile.approved_facts)}


def _verify_single_profile_requirement(*, session: Session | None, mission: Mission | None, tasks: list[Any]) -> None:
    from uuid import UUID

    from backend.domain.evidence import EvidenceRecord
    from backend.domain.mission import MISSION_TASK_GRAPH_METADATA_KEY
    from backend.services.tools.mission_input_binding import graph_node_key_for_task

    if session is None or mission is None or len(tasks) != 1:
        raise ValueError("approved profile requires one canonical runtime task")
    task = tasks[0]
    met = task.metadata_json
    graph = mission.metadata_json.get(MISSION_TASK_GRAPH_METADATA_KEY) or {}
    nodes = {n.get("key"): n for n in graph.get("nodes", [])}
    node = nodes.get(graph_node_key_for_task(task))
    if (
        task.status != "completed"
        or task.mission_id != mission.id
        or task.tenant_id != mission.tenant_id
        or node is None
        or len(nodes) != 1
        or met.get("graph_fingerprint") != graph.get("graph_fingerprint")
        or met.get("graph_version") != graph.get("graph_version")
        or node.get("output_contract") != {"artifact": "business_profile_facts"}
        or met.get("expected_output_contract") != node.get("output_contract")
        or node.get("input_contract", {}).get("tool_invocation") != met.get("tool_invocation")
    ):
        raise ValueError("approved profile task differs from canonical graph")
    refs = met.get("materialized_artifacts") or []
    if len(refs) != 1:
        raise ValueError("approved profile receipt missing")
    evidence = session.get(EvidenceRecord, UUID(refs[0]["evidence_id"]))
    if (
        evidence is None
        or evidence.execution_task_id != task.id
        or evidence.tenant_id != task.tenant_id
        or evidence.mission_id != mission.id
    ):
        raise ValueError("approved profile receipt does not belong to task")
    _verify_approved_profile_read(session=session, mission=mission, task=task, evidence=evidence)


def _evaluate_scoped_requirements(
    tasks: list[Any],
    requirements: list[dict[str, Any]],
    *,
    session: Session | None,
    mission: Mission | None,
    scope_results: list[dict[str, Any]] | None,
) -> tuple[bool, list[str]]:
    """Reconcile each requested node against canonical graph and issued evidence."""
    from uuid import UUID

    from backend.domain.evidence import EvidenceRecord
    from backend.repositories.tenant_internal_record_repository import TenantInternalRecordRepository
    from backend.services.mission_composition.deliverable_completion import evaluate_deliverable_completion
    from backend.services.mission_composition.deliverable_contract import DeliverableRequest
    from backend.services.mission_composition.deliverable_runtime_artifacts import collect_materialized_artifacts
    from backend.services.mission_composition.deliverable_runtime_state import (
        build_deliverable_runtime_state,
        load_deliverable_runtime_state,
    )
    from backend.services.tools.evidence_bridge import require_canonical_source_observation_evidence
    from backend.services.tools.mission_input_binding import graph_node_key_for_task, handler_output_for_task

    if (
        session is None
        or mission is None
        or not isinstance(requirements, list)
        or not requirements
        or not all(isinstance(r, dict) for r in requirements)
    ):
        return False, ["scope verification requires canonical runtime state"]
    from backend.domain.mission import MISSION_TASK_GRAPH_METADATA_KEY

    graph = mission.metadata_json.get(MISSION_TASK_GRAPH_METADATA_KEY) or {}
    nodes = {n.get("key"): n for n in graph.get("nodes", [])}
    keys: list[str] = []
    for requirement in requirements:
        if requirement.get("verification_status") == "unqualified":
            unqualified_nodes = requirement.get("nodes")
            if (
                not isinstance(unqualified_nodes, list)
                or not unqualified_nodes
                or not all(
                    isinstance(item, dict) and isinstance(item.get("node_key"), str) for item in unqualified_nodes
                )
            ):
                return False, ["invalid unqualified scope execution binding"]
            keys.extend(item["node_key"] for item in unqualified_nodes)
        else:
            key = requirement.get("node_key")
            if not isinstance(key, str):
                return False, ["invalid qualified scope execution binding"]
            keys.append(key)
    scope_ids = [r.get("scope_id") for r in requirements]
    if len(set(keys)) != len(keys) or len(set(scope_ids)) != len(scope_ids) or set(nodes) != set(keys):
        return False, ["scope requirements differ from canonical graph"]
    by_key = {}
    for task in tasks:
        key = graph_node_key_for_task(task)
        if key in by_key or key not in nodes or task.tenant_id != mission.tenant_id or task.mission_id != mission.id:
            return False, ["duplicate, unexplained or foreign scope task"]
        by_key[key] = task
    reasons = []
    repo = TenantInternalRecordRepository(session)
    for r in requirements:
        scope = r["scope_id"]
        if r.get("verification_status") == "unqualified":
            observed_tasks = []
            for expected_node in r["nodes"]:
                node_key = expected_node["node_key"]
                node = nodes[node_key]
                task = by_key.get(node_key)
                output_contract = node.get("output_contract") or {}
                inv = (node.get("input_contract") or {}).get("tool_invocation") or {}
                if (
                    output_contract.get("objective_scope_id") != scope
                    or output_contract.get("artifact") != expected_node["artifact"]
                    or inv.get("action") != expected_node["action"]
                ):
                    return False, ["unqualified scope differs from canonical graph"]
                observed_tasks.append(
                    {
                        "node_key": node_key,
                        "task_id": str(task.id) if task is not None else None,
                        "status": task.status if task is not None else "not_started",
                    }
                )
            reason = (
                "No qualified independent result verifier for this objective; execution is not proof of fulfillment."
            )
            reasons.append(f"{scope}: {reason}")
            if scope_results is not None:
                scope_results.append(
                    {
                        "scope_id": scope,
                        "status": "unfulfilled",
                        "verification_status": "unqualified",
                        "observed_tasks": observed_tasks,
                        "reason": reason,
                    }
                )
            continue
        key = r["node_key"]
        task = by_key.get(key)
        node = nodes[key]
        result: dict[str, Any] = {
            "scope_id": scope,
            "node_key": key,
            "artifact_key": r["artifact"],
            "required_rows": r["quantity"],
            "status": "unfulfilled",
        }
        try:
            if not (task is not None and task.status == "completed"):
                raise ValueError("requested node not completed")
            met = task.metadata_json
            expected = {"artifact": r["artifact"], "objective_scope_id": scope}
            if not (node.get("output_contract") == expected and met.get("expected_output_contract") == expected):
                raise ValueError("scope output binding differs")
            if not (
                met.get("graph_fingerprint") == graph.get("graph_fingerprint")
                and met.get("graph_version") == graph.get("graph_version")
            ):
                raise ValueError("task belongs to another graph generation")
            inv = met.get("tool_invocation") or {}
            if not (inv.get("action") == r["action"] and inv.get("input") == r["input"]):
                raise ValueError("task input differs from requested scope")
            if not (node.get("input_contract", {}).get("tool_invocation", {}).get("input") == r["input"]):
                raise ValueError("graph input differs from requested scope")
            refs = met.get("materialized_artifacts") or []
            if not (
                len(refs) == 1 and refs[0].get("objective_scope_id") == scope and (refs[0].get("graph_node_key") == key)
            ):
                raise ValueError("scope evidence reference missing")
            evidence = session.get(EvidenceRecord, UUID(refs[0]["evidence_id"]))
            if not (
                evidence is not None
                and evidence.execution_task_id == task.id
                and (evidence.tenant_id == task.tenant_id)
                and (evidence.mission_id == mission.id)
            ):
                raise ValueError("evidence belongs to another task or tenant")
            if r["action"] == "retrieval.hybrid_search" and r["artifact"] == "business_profile_facts":
                result.update(
                    _verify_approved_profile_read(session=session, mission=mission, task=task, evidence=evidence)
                )
            else:
                item = require_canonical_source_observation_evidence(session=session, record=evidence)
                output = handler_output_for_task(task)
                if not (item.structured_payload == output):
                    raise ValueError("source evidence differs from result")
                raw, rows = output.get("records"), output.get("crm_records")
                quantity = r["quantity"]
                if not (r["action"] == "record.search" and output.get("record_type") == r["input"]["record_type"]):
                    raise ValueError("unverified source lane")
                if not (
                    isinstance(raw, list)
                    and isinstance(rows, list)
                    and (len(raw) == len(rows) == quantity)
                    and (output.get("count") == quantity)
                ):
                    raise ValueError("requested record count not fulfilled")
                ids = [str(row.get("id") or "") for row in raw]
                if not (
                    all(ids)
                    and len(set(ids)) == quantity
                    and (item.records_inspected == ids)
                    and ([str(row.get("id") or "") for row in rows] == ids)
                ):
                    raise ValueError("record identities or independent evidence disagree")
                if not (
                    all(
                        (
                            repo.read_record(
                                tenant_id=mission.tenant_id, record_type=r["input"]["record_type"], record_id=rid
                            )
                            == row
                            for rid, row in zip(ids, raw, strict=True)
                        )
                    )
                ):
                    raise ValueError("tenant record readback differs")
                if not (
                    all(
                        (
                            all((row.get(k) == v for k, v in src.items()))
                            and row.get("company") == (src.get("company") or src.get("name") or src.get("title"))
                            for row, src in zip(rows, raw, strict=True)
                        )
                    )
                ):
                    raise ValueError("normalized artifact differs from source")
                state = load_deliverable_runtime_state(
                    build_deliverable_runtime_state(
                        DeliverableRequest.model_validate(r["deliverable"]), minimum_rows=quantity
                    )
                )
                artifacts = collect_materialized_artifacts([task])
                if not (state is not None and evaluate_deliverable_completion(state.projection, artifacts).complete):
                    raise ValueError("scope deliverable incomplete")
                result.update({"rows": len(rows), "record_ids": ids})
            met_acceptance, local_reasons = _evaluate_legacy_acceptance(tasks=[task], contract=r["acceptance"])
            if not (met_acceptance):
                raise ValueError("; ".join(local_reasons))
            result.update({"status": "verified", "task_id": str(task.id), "evidence_id": str(evidence.id)})
        except (AssertionError, ValueError, KeyError, TypeError, AttributeError) as exc:
            reasons.append(f"{scope}: {exc}")
            result["reason"] = str(exc)
        if scope_results is not None:
            scope_results.append(result)
    return not reasons, reasons


def evaluate_mission_acceptance(
    *,
    tasks: list[Any],
    contract: dict[str, Any],
    session: Session | None = None,
    mission: Mission | None = None,
    scope_results: list[dict[str, Any]] | None = None,
) -> tuple[bool, list[str]]:
    """Return whether a composition mission produced its required deliverables."""

    if "scope_requirements" not in contract and any(
        isinstance(getattr(task, "metadata_json", None), dict)
        and isinstance(task.metadata_json.get("expected_output_contract"), dict)
        and task.metadata_json["expected_output_contract"].get("objective_scope_id") is not None
        for task in tasks
    ):
        # A lost scoped acceptance envelope must never fall back to legacy
        # global counts. This is an acceptance consistency check, not authority.
        return False, ["scoped tasks lack their independent acceptance requirements"]
    if "scope_requirements" in contract:
        return _evaluate_scoped_requirements(
            tasks, contract["scope_requirements"], session=session, mission=mission, scope_results=scope_results
        )
    if contract.get("approved_profile_required"):
        try:
            _verify_single_profile_requirement(session=session, mission=mission, tasks=tasks)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            return False, [str(exc)]
    return _evaluate_legacy_acceptance(tasks=tasks, contract=contract)


def _evaluate_legacy_acceptance(*, tasks: list[Any], contract: dict[str, Any]) -> tuple[bool, list[str]]:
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
