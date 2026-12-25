"""Read-only mission runtime evidence projection for GRAFT review.

This module exposes persisted execution facts without adjudicating them.  It is
deliberately a projection over existing mission metadata and runtime tables;
it never queues, claims, starts, retries, or authorizes work.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.domain.audit_event import AuditEvent
from backend.domain.evidence import EvidenceRecord
from backend.domain.execution_task import ExecutionTask
from backend.domain.lineage_record import LineageRecord
from backend.domain.worker_lease import WorkerLease
from backend.repositories.runtime_queue_dispatch_repository import QueuePublicationObservation
from backend.services.mission_composition.deliverable_runtime_artifacts import declared_artifact_key
from backend.services.runtime_information_observation import observe_information
from backend.services.tools.mission_input_binding import graph_node_key_for_task, handler_output_for_task


class RuntimeEvidenceNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["mission", "task", "queue", "lease", "lineage", "evidence", "artifact"]
    observed_state: str
    expected_state: str | None = None
    tenant_id: str
    references: dict[str, Any] = Field(default_factory=dict)


class RuntimeEvidenceEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_id: str
    to_id: str
    relationship: str
    expected: bool
    observed: bool
    evidence: list[str] = Field(default_factory=list)


class MissionRuntimeEvidenceProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    mission_id: UUID
    tenant_id: str
    mission_status: str | None = None
    acceptance: dict[str, Any] = Field(default_factory=dict)
    read_only: Literal[True] = True
    grants_execution_authority: Literal[False] = False
    nodes: list[RuntimeEvidenceNode]
    edges: list[RuntimeEvidenceEdge]
    # These sections preserve the planner/runtime boundary for review. They
    # are snapshots of persisted declarations and observations, not judgments.
    available_nodes: list[dict[str, Any]] = Field(default_factory=list)
    selected_nodes: list[dict[str, Any]] = Field(default_factory=list)
    task_flows: list[dict[str, Any]] = Field(default_factory=list)
    record_flows: list[dict[str, Any]] = Field(default_factory=list)
    execution_events: list[dict[str, Any]] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)
    first_divergence: str | None = None
    information_observation: dict[str, Any] = Field(default_factory=dict)


def _metadata(metadata: dict[str, Any], key: str) -> dict[str, Any]:
    value = metadata.get(key)
    return value if isinstance(value, dict) else {}


def _ids(metadata: dict[str, Any], *keys: str) -> set[str]:
    values: set[str] = set()
    for key in keys:
        raw = metadata.get(key)
        if isinstance(raw, list):
            values.update(str(item) for item in raw if isinstance(item, (str, UUID)))
    return values


def _task_artifact_ids(task: ExecutionTask) -> list[str]:
    metadata = task.metadata_json if isinstance(task.metadata_json, dict) else {}
    raw = metadata.get("materialized_artifacts") or metadata.get("artifacts")
    if not isinstance(raw, list):
        return []
    return [str(item.get("artifact_id")) for item in raw if isinstance(item, dict) and item.get("artifact_id")]


def _task_node_key(task: ExecutionTask, metadata: dict[str, Any]) -> str | None:
    """Use the binder's canonical identity before historical projection aliases."""

    canonical = graph_node_key_for_task(task)
    if canonical is not None:
        return canonical

    for key in ("node_key", "step_key", "job_key"):
        value = metadata.get(key)
        if isinstance(value, str) and value:
            return value
    for key in ("materialization_selection_reference", "graph_node_reference"):
        reference = metadata.get(key)
        if not isinstance(reference, dict):
            continue
        value = reference.get("node_key") or reference.get("key")
        if isinstance(value, str) and value:
            return value
    return None


def _binding_observation(
    task: ExecutionTask,
    *,
    metadata: dict[str, Any],
    scoped_task_ids: set[str],
    scoped_lease_ids: set[str],
) -> dict[str, Any]:
    """Expose the persisted handler receipt, not declared or recomputed bindings.

    The result describes the recorded invocation only; a later retry may have
    a different lease or delivery generation. Missing receipts are not evidence
    of an empty binding. Never export bound values or the primary prospect.
    """

    result = metadata.get("handler_result")
    if not isinstance(result, dict) or "input_binding_audit" not in result:
        return {"status": "unavailable"}
    invalid = {"status": "invalid"}
    audit = result["input_binding_audit"]
    context = result.get("runtime_context")
    if (
        result.get("handler") != "tool.invoke"
        or result.get("schema_version") != 1
        or not isinstance(audit, dict)
        or not isinstance(context, dict)
        or context.get("tenant_id") != task.tenant_id
        or context.get("task_id") != str(task.id)
        or context.get("mission_id") != (str(task.mission_id) if task.mission_id is not None else None)
    ):
        return invalid
    lease_id = context.get("lease_id")
    if not isinstance(lease_id, str) or not lease_id:
        return invalid
    observed: dict[str, Any] = {
        "source": "handler_result.input_binding_audit",
        "scope": "recorded_invocation",
        "lease_reference_status": "matched" if lease_id in scoped_lease_ids else "unresolved",
    }
    if lease_id in scoped_lease_ids:
        observed["lease_id"] = lease_id

    applied = audit.get("bindings_applied")
    if not isinstance(applied, list):
        return invalid
    if "skipped" in audit:
        skipped = audit["skipped"]
        if applied or skipped not in ("no_dependencies", "missing_tool_invocation"):
            return invalid
        return {**observed, "status": "skipped", "reason_code": skipped, "bindings_applied": []}

    fields = ("from_step", "output_path", "input_path", "value_kind")
    rows: list[dict[str, Any]] = []
    for entry in applied:
        if not isinstance(entry, dict) or any(
            not isinstance(entry.get(field), str) or not entry[field].strip() for field in fields
        ):
            return invalid
        count = entry.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return invalid
        rows.append({**{field: entry[field] for field in fields}, "count": count})

    required = audit.get("binding_required")
    prospect_count = audit.get("prospect_count")
    if (
        not isinstance(required, bool)
        or not isinstance(prospect_count, int)
        or isinstance(prospect_count, bool)
        or prospect_count < 0
    ):
        return invalid
    empty_sources = audit.get("valid_empty_upstream", [])
    if not isinstance(empty_sources, list):
        return invalid
    empty_rows: list[dict[str, Any]] = []
    for entry in empty_sources:
        if (
            not isinstance(entry, dict)
            or entry.get("classification") != "valid_empty"
            or not isinstance(entry.get("source_task_id"), str)
            or entry.get("source_action")
            not in ("web.research", "research.verify_public_candidates", "research.observe_contacts")
        ):
            return invalid
        source_id = entry["source_task_id"]
        matched = source_id in scoped_task_ids
        empty_row: dict[str, Any] = {
            "classification": "valid_empty",
            "source_action": entry["source_action"],
            "source_reference_status": "matched" if matched else "unresolved",
        }
        if matched:
            empty_row["source_task_id"] = source_id
        if entry.get("evidence_coverage") == "incomplete":
            empty_row["evidence_coverage"] = "incomplete"
        empty_rows.append(empty_row)

    return {
        **observed,
        "status": "recorded",
        "bindings_applied": rows,
        "binding_required": required,
        "prospect_count": prospect_count,
        "valid_empty_upstream": empty_rows,
    }


def _output_summary(value: Any) -> dict[str, Any]:
    """Describe an observed handler value without treating it as valid output."""

    if isinstance(value, list):
        shape = "list"
        count = len(value)
        item_types = sorted({type(item).__name__ for item in value})
        keys = sorted({str(key) for item in value if isinstance(item, dict) for key in item})
    elif isinstance(value, dict):
        shape = "dict"
        count = 1
        item_types = []
        keys = sorted(str(key) for key in value)
    elif value is None:
        shape = "null"
        count = 0
        item_types = []
        keys = []
    else:
        shape = type(value).__name__
        count = 1
        item_types = []
        keys = []
    digest = hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    return {
        "shape": shape,
        "count": count,
        "item_types": item_types,
        "keys": keys,
        "sha256": f"sha256:{digest}",
    }


def _queue_publication_observation(rows: list[QueuePublicationObservation], *, available: bool) -> dict[str, Any]:
    """Describe only the latest committed dispatch generation, not queue residency or history."""
    if not available:
        return {"status": "unavailable"}
    if not rows:
        return {"status": "no_dispatch_record"}
    if len(rows) != 1:
        return {"status": "invalid"}
    row = rows[0]
    return {
        "status": "recorded",
        "dispatch_id": str(row.id),
        "dispatch_status": row.status,
        "attempt_count": row.attempt_count,
        "published_at": row.published_at.isoformat() if row.published_at is not None else None,
        "cancelled_at": row.cancelled_at.isoformat() if row.cancelled_at is not None else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at is not None else None,
        "scope": "latest_dispatch_row",
    }


def build_mission_runtime_evidence_projection(
    *,
    mission_id: UUID,
    tenant_id: str,
    mission_metadata: dict[str, Any],
    tasks: list[ExecutionTask],
    leases: list[WorkerLease],
    lineage: list[LineageRecord],
    evidence: list[EvidenceRecord],
    audit_events: list[AuditEvent] | None = None,
    mission_status: str | None = None,
    queue_publications: list[QueuePublicationObservation] | None = None,
) -> MissionRuntimeEvidenceProjection:
    """Join persisted mission/runtime facts into a diagnostic GRAFT artifact."""

    nodes: list[RuntimeEvidenceNode] = [
        RuntimeEvidenceNode(
            id=f"mission:{mission_id}",
            kind="mission",
            observed_state="persisted",
            tenant_id=tenant_id,
            references={
                key: value
                for key in (
                    "mission_task_graph",
                    "graph_materialization",
                    "runtime_admission",
                    "runtime_task_materialization",
                    "runtime_queue_admission",
                    "worker_claim_admission",
                    "worker_start_admission",
                    "worker_run_admission",
                )
                if isinstance((value := mission_metadata.get(key)), dict)
            },
        )
    ]
    edges: list[RuntimeEvidenceEdge] = []
    task_flows: list[dict[str, Any]] = []
    record_flows: list[dict[str, Any]] = []
    contradictions: list[str] = []
    missing: list[str] = []

    graph = _metadata(mission_metadata, "mission_task_graph")
    raw_graph_nodes = graph.get("nodes")
    available_nodes = (
        [dict(node) for node in raw_graph_nodes if isinstance(node, dict)] if isinstance(raw_graph_nodes, list) else []
    )
    admission = _metadata(mission_metadata, "runtime_admission")
    raw_selected_nodes = admission.get("selected_nodes")
    selected_nodes = (
        [dict(node) for node in raw_selected_nodes if isinstance(node, dict)]
        if isinstance(raw_selected_nodes, list)
        else []
    )

    task_by_id = {str(task.id): task for task in tasks if task.tenant_id == tenant_id and task.mission_id == mission_id}
    scoped_task_ids = set(task_by_id)
    publications: dict[str, list[QueuePublicationObservation]] = {}
    for publication in queue_publications or []:
        task_id = str(publication.task_id)
        if publication.tenant_id == tenant_id and publication.mission_id == mission_id and task_id in scoped_task_ids:
            publications.setdefault(task_id, []).append(publication)
    leases_by_task: dict[str, list[WorkerLease]] = {}
    for lease in leases:
        if lease.tenant_id == tenant_id:
            leases_by_task.setdefault(str(lease.task_id), []).append(lease)
    lineage_by_task: dict[str, list[LineageRecord]] = {}
    for lineage_record in lineage:
        if (
            lineage_record.tenant_id == tenant_id
            and lineage_record.mission_id == mission_id
            and str(lineage_record.task_id) in scoped_task_ids
        ):
            lineage_by_task.setdefault(str(lineage_record.task_id), []).append(lineage_record)
    evidence_by_task: dict[str, list[EvidenceRecord]] = {}
    for evidence_record in evidence:
        if (
            evidence_record.tenant_id == tenant_id
            and evidence_record.mission_id == mission_id
            and str(evidence_record.execution_task_id) in scoped_task_ids
        ):
            evidence_by_task.setdefault(str(evidence_record.execution_task_id), []).append(evidence_record)

    queue = _metadata(mission_metadata, "runtime_queue_admission")
    admitted_ids = _ids(queue, "admitted_execution_task_ids", "queued_execution_task_ids")
    materialized_ids = _ids(_metadata(mission_metadata, "runtime_task_materialization"), "created_execution_task_ids")
    selected_keys = {
        str(node.get("node_key") or node.get("key"))
        for node in selected_nodes
        if node.get("node_key") or node.get("key")
    }
    for node in available_nodes:
        node_key = str(node.get("node_key") or node.get("key") or "")
        node["selected_for_runtime"] = node_key in selected_keys

    mission_node = f"mission:{mission_id}"
    for task_id, task in task_by_id.items():
        task_node = f"task:{task_id}"
        nodes.append(
            RuntimeEvidenceNode(
                id=task_node,
                kind="task",
                observed_state=task.status,
                expected_state="materialized" if task_id in materialized_ids else None,
                tenant_id=tenant_id,
                references={"task_type": (task.metadata_json or {}).get("task_type")},
            )
        )
        edges.append(
            RuntimeEvidenceEdge(
                from_id=mission_node,
                to_id=task_node,
                relationship="materializes",
                expected=True,
                observed=task_id in materialized_ids,
                evidence=[task_id],
            )
        )
        if task_id not in materialized_ids:
            contradictions.append(f"task:{task_id}:exists_without_materialization_reference")

        queue_observed = task_id in admitted_ids
        nodes.append(
            RuntimeEvidenceNode(
                id=f"queue:{task_id}",
                kind="queue",
                observed_state="admitted" if queue_observed else "missing",
                expected_state="admitted",
                tenant_id=tenant_id,
                references={
                    key: value
                    for key in ("updated_at", "admitted_at", "admission_status")
                    if (value := queue.get(key)) is not None
                },
            )
        )
        edges.append(
            RuntimeEvidenceEdge(
                from_id=task_node,
                to_id=f"queue:{task_id}",
                relationship="admitted_to_queue",
                expected=True,
                observed=queue_observed,
                evidence=["runtime_queue_admission"] if task_id in admitted_ids else [],
            )
        )
        if (
            task.status in {"queued", "claimed", "running", "completed", "failed", "dead_lettered"}
            and task_id not in admitted_ids
        ):
            contradictions.append(f"task:{task_id}:runtime_state_without_queue_admission")

        task_leases = leases_by_task.get(task_id, [])
        if task_leases:
            for lease in task_leases:
                lease_node = f"lease:{lease.id}"
                nodes.append(
                    RuntimeEvidenceNode(
                        id=lease_node,
                        kind="lease",
                        observed_state=lease.status,
                        tenant_id=tenant_id,
                        references={"holder_identity": lease.holder_identity, "task_id": task_id},
                    )
                )
                edges.append(
                    RuntimeEvidenceEdge(
                        from_id=task_node,
                        to_id=lease_node,
                        relationship="claimed_by",
                        expected=task.status in {"claimed", "running", "completed", "failed", "dead_lettered"},
                        observed=True,
                        evidence=[str(lease.id)],
                    )
                )
        elif task.status in {"claimed", "running", "completed", "failed", "dead_lettered"}:
            missing.append(f"task:{task_id}:worker_lease")
            contradictions.append(f"task:{task_id}:state_{task.status}_without_worker_lease")

        for lineage_record in lineage_by_task.get(task_id, []):
            lineage_node = f"lineage:{lineage_record.id}"
            nodes.append(
                RuntimeEvidenceNode(
                    id=lineage_node,
                    kind="lineage",
                    observed_state=lineage_record.relationship_type,
                    tenant_id=tenant_id,
                    references={"relationship_reason": lineage_record.relationship_reason},
                )
            )
            edges.append(
                RuntimeEvidenceEdge(
                    from_id=task_node,
                    to_id=lineage_node,
                    relationship="has_lineage",
                    expected=True,
                    observed=True,
                    evidence=[str(lineage_record.id)],
                )
            )
        task_evidence = evidence_by_task.get(task_id, [])
        for evidence_record in task_evidence:
            evidence_node = f"evidence:{evidence_record.id}"
            nodes.append(
                RuntimeEvidenceNode(
                    id=evidence_node,
                    kind="evidence",
                    observed_state=evidence_record.collection_status,
                    tenant_id=tenant_id,
                    references={
                        "evidence_type": evidence_record.evidence_type,
                        "source": evidence_record.evidence_source,
                    },
                )
            )
            edges.append(
                RuntimeEvidenceEdge(
                    from_id=task_node,
                    to_id=evidence_node,
                    relationship="produces_evidence",
                    expected=True,
                    observed=True,
                    evidence=[str(evidence_record.id)],
                )
            )
        if task.status in {"completed", "failed", "dead_lettered"} and not task_evidence:
            missing.append(f"task:{task_id}:evidence")
            if task.status == "completed":
                contradictions.append(f"task:{task_id}:completed_without_evidence")
            else:
                contradictions.append(f"task:{task_id}:{task.status}_without_evidence")

        expected_artifact = declared_artifact_key(task)
        # Intermediate discovery rows can be intentionally filtered from the
        # deliverable read model. Runtime evidence must still report the raw
        # declared task output as present, otherwise a successful discovery
        # task is falsely diagnosed as artifact loss.
        task_output = handler_output_for_task(task)
        has_declared_output = expected_artifact in task_output if expected_artifact else False
        if task.status == "completed" and expected_artifact and not has_declared_output:
            missing.append(f"task:{task_id}:artifact:{expected_artifact}")
            contradictions.append(f"task:{task_id}:completed_without_artifact:{expected_artifact}")

        for artifact_key, raw_records in task_output.items():
            if isinstance(raw_records, list):
                records: list[tuple[int | None, Any]] = list(enumerate(raw_records))
            else:
                # Reports and other typed artifacts are commonly dict-shaped.
                # Preserve their existence and shape instead of silently dropping
                # them from the evidence graph.
                records = [(None, raw_records)]
            for record_index, raw_record in records:
                if record_index is None and not isinstance(raw_record, dict):
                    record_flows.append(
                        {
                            "task_id": task_id,
                            "artifact_key": str(artifact_key),
                            "record_index": None,
                            "record_id": None,
                            "value_shape": _output_summary(raw_record)["shape"],
                            "value_count": _output_summary(raw_record)["count"],
                            "source_keys": [],
                            "output_summary": _output_summary(raw_record),
                        }
                    )
                    continue
                if not isinstance(raw_record, dict):
                    record_flows.append(
                        {
                            "task_id": task_id,
                            "artifact_key": str(artifact_key),
                            "record_index": record_index,
                            "record_id": None,
                            "output_summary": _output_summary(raw_record),
                        }
                    )
                    continue
                record_flows.append(
                    {
                        "task_id": task_id,
                        "artifact_key": str(artifact_key),
                        "record_index": record_index,
                        "record_id": raw_record.get("prospect_id")
                        or raw_record.get("artifact_id")
                        or raw_record.get("url")
                        or raw_record.get("website"),
                        "company": raw_record.get("company"),
                        "website": raw_record.get("website"),
                        "url": raw_record.get("url"),
                        "identity_status": raw_record.get("identity_status"),
                        "source_reliability": raw_record.get("source_reliability"),
                        "reason": raw_record.get("reason"),
                        "source": raw_record.get("source"),
                        "value_shape": "dict",
                        "value_count": 1,
                        "source_keys": sorted(str(key) for key in raw_record),
                        "output_summary": _output_summary(raw_record),
                    }
                )

        for artifact_id in _task_artifact_ids(task):
            artifact_node = f"artifact:{artifact_id}"
            nodes.append(
                RuntimeEvidenceNode(
                    id=artifact_node,
                    kind="artifact",
                    observed_state="referenced",
                    tenant_id=tenant_id,
                    references={"artifact_id": artifact_id},
                )
            )
            edges.append(
                RuntimeEvidenceEdge(
                    from_id=task_node,
                    to_id=artifact_node,
                    relationship="produces_artifact",
                    expected=task.status == "completed",
                    observed=True,
                    evidence=[artifact_id],
                )
            )

        metadata = task.metadata_json if isinstance(task.metadata_json, dict) else {}
        raw_failure = metadata.get("failure")
        failure = dict(raw_failure) if isinstance(raw_failure, dict) else {}
        if task.status == "failed":
            # A terminal failure is a runtime fact in its own right. Preserve
            # the durable dispatcher code/message so the evaluator can locate
            # the first broken edge without inferring it from an empty output.
            failure_code = str(failure.get("code") or "unknown").strip()
            failure_message = str(failure.get("message") or "").strip()
            marker = f"task:{task_id}:failure:{failure_code}"
            contradictions.append(marker)
            if failure_message:
                contradictions.append(f"{marker}:{failure_message[:240]}")
        declared_contract = metadata.get("expected_output_contract")
        if not isinstance(declared_contract, dict):
            declared_contract = metadata.get("output_contract")
        if not isinstance(declared_contract, dict):
            declared_contract = {}
        input_bindings = metadata.get("input_bindings")
        observed_output_keys = sorted(str(key) for key in task_output)
        output_summaries = {str(key): _output_summary(value) for key, value in task_output.items()}
        task_flows.append(
            {
                "task_id": task_id,
                "node_key": _task_node_key(task, metadata),
                "task_type": metadata.get("task_type"),
                "status": task.status,
                "input_bindings": [dict(item) for item in input_bindings if isinstance(item, dict)]
                if isinstance(input_bindings, list)
                else [],
                "binding_observation": _binding_observation(
                    task,
                    metadata=metadata,
                    scoped_task_ids=scoped_task_ids,
                    scoped_lease_ids={str(item.id) for item in task_leases},
                ),
                "declared_output_contract": dict(declared_contract),
                "observed_output_keys": observed_output_keys,
                "output_summaries": output_summaries,
                "failure": failure,
                "queue_publication": _queue_publication_observation(
                    publications.get(task_id, []), available=queue_publications is not None
                ),
                "queue_admitted": task_id in admitted_ids,
                "lease_ids": [str(item.id) for item in leases_by_task.get(task_id, [])],
                "lineage_ids": [str(item.id) for item in lineage_by_task.get(task_id, [])],
                "evidence_ids": [str(item.id) for item in evidence_by_task.get(task_id, [])],
                "artifact_ids": _task_artifact_ids(task),
            }
        )

    if not task_by_id:
        missing.append("mission:execution_tasks")
    if task_by_id and not (admitted_ids & scoped_task_ids):
        missing.append("mission:queue_admission")

    first_divergence = None
    acceptance_status = str(_metadata(mission_metadata, "acceptance").get("status") or "").strip().lower()
    if mission_status in {"failed", "blocked"} and acceptance_status in {"failed", "partially_met"}:
        # A mission may have every task reach a terminal state and still fail
        # its declared minimum-row/schema acceptance. Preserve that boundary
        # as a fact when no earlier task execution failure explains it.
        first_divergence = "mission:acceptance"
    for candidate, marker in (
        ("mission:execution_tasks", "mission:execution_tasks"),
        ("mission:queue_admission", "mission:queue_admission"),
        ("task:execution", ":failure:"),
        ("task:worker_lease", ":worker_lease"),
        ("task:evidence", ":evidence"),
        ("task:artifact", ":artifact"),
    ):
        if first_divergence is not None and candidate != "task:execution":
            continue
        if candidate == "task:execution":
            if any(marker in item for item in contradictions):
                first_divergence = candidate
                break
        elif any(item == marker or item.endswith(marker) or f"{marker}:" in item for item in missing):
            first_divergence = candidate
            break

    execution_events = [
        {
            "event_id": str(event.id),
            "created_at": event.created_at.isoformat() if event.created_at else None,
            "category": event.category,
            "action": event.action,
            "actor": event.actor,
            "details": event.details,
            "payload": event.payload_json,
        }
        for event in sorted(audit_events or [], key=lambda item: item.created_at)
        if event.tenant_id == tenant_id and event.mission_id == mission_id
    ]

    return MissionRuntimeEvidenceProjection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_status=mission_status,
        acceptance=_metadata(mission_metadata, "acceptance"),
        nodes=nodes,
        edges=edges,
        available_nodes=available_nodes,
        selected_nodes=selected_nodes,
        task_flows=task_flows,
        record_flows=record_flows,
        execution_events=execution_events,
        contradictions=sorted(set(contradictions)),
        missing_evidence=sorted(set(missing)),
        first_divergence=first_divergence,
        information_observation=observe_information(mission_metadata, task_flows, mission_status),
    )
