from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from backend.services.mission_runtime_evidence_projection import (
    build_mission_runtime_evidence_projection,
)
from backend.services.tools.mission_input_binding import apply_input_bindings


def _task(*, mission_id, tenant_id, status, metadata=None):
    return SimpleNamespace(
        id=uuid4(), mission_id=mission_id, tenant_id=tenant_id, status=status, metadata_json=metadata or {}
    )


def test_projection_exposes_first_missing_worker_edge_without_claiming_success() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="running",
        metadata={"task_type": "web.research"},
    )

    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_metadata={
            "runtime_task_materialization": {"created_execution_task_ids": [str(task.id)]},
            "runtime_queue_admission": {"admitted_execution_task_ids": [str(task.id)]},
        },
        tasks=[task],
        leases=[],
        lineage=[],
        evidence=[],
    )

    assert projection.read_only is True
    assert projection.grants_execution_authority is False
    assert projection.first_divergence == "task:worker_lease"
    assert f"task:{task.id}:state_running_without_worker_lease" in projection.contradictions
    assert any(node.id == f"queue:{task.id}" and node.kind == "queue" for node in projection.nodes)


def test_projection_flags_completed_task_without_evidence() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="completed",
        metadata={"task_type": "web.research"},
    )

    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_metadata={
            "runtime_task_materialization": {"created_execution_task_ids": [str(task.id)]},
            "runtime_queue_admission": {"admitted_execution_task_ids": [str(task.id)]},
        },
        tasks=[task],
        leases=[],
        lineage=[],
        evidence=[],
    )

    assert f"task:{task.id}:evidence" in projection.missing_evidence
    assert f"task:{task.id}:completed_without_evidence" in projection.contradictions


def test_projection_exposes_terminal_failure_as_first_runtime_divergence() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="failed",
        metadata={
            "task_type": "tool.invoke",
            "failure": {
                "code": "HANDLER_FAILED",
                "message": "qualified_prospects contained no acceptable rows",
                "failed_at": "2026-09-20T02:08:25Z",
            },
        },
    )

    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_metadata={
            "runtime_task_materialization": {"created_execution_task_ids": [str(task.id)]},
            "runtime_queue_admission": {"admitted_execution_task_ids": [str(task.id)]},
        },
        tasks=[task],
        leases=[],
        lineage=[],
        evidence=[],
    )

    assert projection.first_divergence == "task:execution"
    flow = projection.task_flows[0]
    assert flow["failure"]["code"] == "HANDLER_FAILED"
    assert f"task:{task.id}:failure:HANDLER_FAILED" in projection.contradictions
    assert f"task:{task.id}:evidence" in projection.missing_evidence
    assert f"task:{task.id}:failed_without_evidence" in projection.contradictions


def test_projection_names_declared_artifact_when_completed_output_is_missing() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="completed",
        metadata={
            "task_type": "tool.invoke",
            "expected_output_contract": {"artifact": "observed_contacts"},
            "output": {"verified_prospect_candidates": []},
        },
    )
    lease = SimpleNamespace(
        id=uuid4(),
        task_id=task.id,
        tenant_id=tenant_id,
        status="released",
        holder_identity="worker-test",
    )
    evidence = SimpleNamespace(
        id=uuid4(),
        execution_task_id=task.id,
        tenant_id=tenant_id,
        mission_id=mission_id,
        collection_status="collected",
        evidence_type="execution_trace",
        evidence_source="test",
    )

    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_metadata={
            "runtime_task_materialization": {"created_execution_task_ids": [str(task.id)]},
            "runtime_queue_admission": {"admitted_execution_task_ids": [str(task.id)]},
        },
        tasks=[task],
        leases=[lease],
        lineage=[],
        evidence=[evidence],
    )

    assert projection.first_divergence == "task:artifact"
    assert f"task:{task.id}:artifact:observed_contacts" in projection.missing_evidence
    assert f"task:{task.id}:completed_without_artifact:observed_contacts" in projection.contradictions


def test_projection_accepts_declared_intermediate_output_even_when_read_model_filters_it() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="completed",
        metadata={
            "task_type": "tool.invoke",
            "expected_output_contract": {
                "artifact": "prospect_candidates",
                "materialization_role": "intermediate",
            },
            "handler_result": {
                "output": {"prospect_candidates": [{"company": "Directory result", "source": "public_search"}]}
            },
        },
    )

    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_metadata={
            "runtime_task_materialization": {"created_execution_task_ids": [str(task.id)]},
            "runtime_queue_admission": {"admitted_execution_task_ids": [str(task.id)]},
        },
        tasks=[task],
        leases=[],
        lineage=[],
        evidence=[],
    )

    assert f"task:{task.id}:artifact:prospect_candidates" not in projection.missing_evidence
    assert f"task:{task.id}:completed_without_artifact:prospect_candidates" not in projection.contradictions


def test_projection_exposes_available_selected_and_observed_task_flow() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="completed",
        metadata={
            "node_key": "research",
            "task_type": "tool.invoke",
            "input_bindings": [{"from_step": "compose", "output_path": "prospect_candidates"}],
            "expected_output_contract": {"artifact": "verified_prospect_candidates"},
            "handler_result": {"output": {"verified_prospect_candidates": [{"company": "Acme HVAC"}]}},
        },
    )

    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_metadata={
            "mission_task_graph": {
                "nodes": [{"key": "research", "output_contract": {"artifact": "verified_prospect_candidates"}}],
                "edges": [],
            },
            "runtime_admission": {"selected_nodes": [{"node_key": "research"}]},
            "runtime_task_materialization": {"created_execution_task_ids": [str(task.id)]},
            "runtime_queue_admission": {"admitted_execution_task_ids": [str(task.id)]},
        },
        tasks=[task],
        leases=[],
        lineage=[],
        evidence=[],
    )

    assert projection.available_nodes[0]["key"] == "research"
    assert projection.available_nodes[0]["selected_for_runtime"] is True
    assert projection.selected_nodes == [{"node_key": "research"}]
    flow = projection.task_flows[0]
    assert flow["node_key"] == "research"
    assert flow["input_bindings"][0]["from_step"] == "compose"
    assert flow["observed_output_keys"] == ["verified_prospect_candidates"]


def test_projection_reads_node_key_from_materialization_selection_reference() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="completed",
        metadata={
            "task_type": "tool.invoke",
            "materialization_selection_reference": {"node_key": "ability-web-research"},
            "handler_result": {"output": {"research_report": [{"summary": "observed"}]}},
        },
    )

    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_metadata={
            "runtime_task_materialization": {"created_execution_task_ids": [str(task.id)]},
            "runtime_queue_admission": {"admitted_execution_task_ids": [str(task.id)]},
        },
        tasks=[task],
        leases=[],
        lineage=[],
        evidence=[],
    )

    assert projection.task_flows[0]["node_key"] == "ability-web-research"


def test_projection_exposes_mission_acceptance_facts_without_adjudicating_them() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_status="failed",
        mission_metadata={
            "acceptance": {
                "status": "partially_met",
                "reasons": ["required three drafts, produced two"],
            }
        },
        tasks=[],
        leases=[],
        lineage=[],
        evidence=[],
    )

    assert projection.mission_status == "failed"
    assert projection.acceptance["status"] == "partially_met"
    assert projection.acceptance["reasons"] == ["required three drafts, produced two"]


def test_projection_marks_terminal_acceptance_gap_when_tasks_completed() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_status="failed",
        mission_metadata={"acceptance": {"status": "partially_met", "reasons": ["required ten rows, produced eight"]}},
        tasks=[],
        leases=[],
        lineage=[],
        evidence=[],
    )

    assert projection.first_divergence == "mission:acceptance"


def test_projection_exposes_record_lineage_and_ordered_audit_facts() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="completed",
        metadata={
            "task_type": "tool.invoke",
            "handler_result": {
                "output": {
                    "pages": [
                        {
                            "company": "Directory HVAC",
                            "url": "https://directory.example/hvac",
                            "identity_status": "unverified",
                            "source_reliability": "directory_or_third_party",
                        }
                    ],
                    "verified_prospect_candidates": [
                        {
                            "company": "Acme HVAC",
                            "website": "https://acme.example",
                            "identity_status": "verified",
                        }
                    ],
                }
            },
        },
    )
    first = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        mission_id=mission_id,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        category="runtime",
        action="task.claim",
        actor="worker-1",
        details="claimed",
        payload_json={"task_id": str(task.id)},
    )
    second = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        mission_id=mission_id,
        created_at=datetime(2026, 1, 2, tzinfo=UTC),
        category="runtime",
        action="task.complete",
        actor="worker-1",
        details="completed",
        payload_json={"task_id": str(task.id)},
    )

    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_metadata={},
        tasks=[task],
        leases=[],
        lineage=[],
        evidence=[],
        audit_events=[second, first],
    )

    assert [item["action"] for item in projection.execution_events] == ["task.claim", "task.complete"]
    assert {item["artifact_key"] for item in projection.record_flows} == {
        "pages",
        "verified_prospect_candidates",
    }
    directory = next(item for item in projection.record_flows if item["artifact_key"] == "pages")
    assert directory["identity_status"] == "unverified"
    assert directory["source_reliability"] == "directory_or_third_party"


def test_projection_preserves_dict_artifact_shape_and_digest() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="completed",
        metadata={
            "task_type": "tool.invoke",
            "expected_output_contract": {"artifact": "research_report"},
            "handler_result": {"output": {"research_report": {"market_opportunities": [{"title": "one"}]}}},
        },
    )
    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_metadata={
            "runtime_task_materialization": {"created_execution_task_ids": [str(task.id)]},
            "runtime_queue_admission": {"admitted_execution_task_ids": [str(task.id)]},
        },
        tasks=[task],
        leases=[],
        lineage=[],
        evidence=[],
    )
    flow = projection.task_flows[0]
    assert flow["output_summaries"]["research_report"]["shape"] == "dict"
    report_flow = next(item for item in projection.record_flows if item["artifact_key"] == "research_report")
    assert report_flow["value_shape"] == "dict"
    assert report_flow["output_summary"]["sha256"].startswith("sha256:")


def test_projection_prefers_canonical_node_identity_to_legacy_alias() -> None:
    mission_id = uuid4()
    tenant_id = str(uuid4())
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="planned",
        metadata={"graph_node_key": "canonical-node", "node_key": "legacy-node"},
    )
    projection = build_mission_runtime_evidence_projection(
        mission_id=mission_id,
        tenant_id=tenant_id,
        mission_metadata={},
        tasks=[task],
        leases=[],
        lineage=[],
        evidence=[],
    )
    assert projection.task_flows[0]["node_key"] == "canonical-node"
    assert projection.task_flows[0]["binding_observation"] == {"status": "unavailable"}


def _binding_fixture():
    mission_id = uuid4()
    tenant_id = str(uuid4())
    upstream = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="completed",
        metadata={
            "graph_node_key": "research",
            "handler_result": {"output": {"prospect_candidates": [{"company": "Fixture company"}]}},
        },
    )
    task = _task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        status="completed",
        metadata={
            "graph_node_key": "report",
            "dependency_keys": ["research"],
            "tool_invocation": {"action": "research.synthesize_report"},
            "input_bindings": [
                {
                    "from_step": "research",
                    "output_path": "$.prospect_candidates",
                    "input_path": "$.input.prospects",
                }
            ],
        },
    )
    _, audit = apply_input_bindings(
        tool_input={"prospects": [], "binding_required": True},
        task=task,
        mission_tasks=[upstream, task],
    )
    audit["primary_prospect"] = {"private_field": "not-for-observer"}
    lease = SimpleNamespace(id=uuid4(), tenant_id=tenant_id, task_id=task.id, status="released", holder_identity="test")
    task.metadata_json["handler_result"] = {
        "handler": "tool.invoke",
        "schema_version": 1,
        "input_binding_audit": audit,
        "runtime_context": {
            "tenant_id": tenant_id,
            "mission_id": str(mission_id),
            "task_id": str(task.id),
            "lease_id": str(lease.id),
        },
        "output": {"research_report": {"summary": "fixture"}},
    }
    return task, upstream, lease


def _project_binding(task, upstream, leases):
    projection = build_mission_runtime_evidence_projection(
        mission_id=task.mission_id,
        tenant_id=task.tenant_id,
        mission_metadata={},
        tasks=[upstream, task],
        leases=leases,
        lineage=[],
        evidence=[],
    )
    return next(flow["binding_observation"] for flow in projection.task_flows if flow["task_id"] == str(task.id))


def test_projection_reads_actual_binder_receipt_without_exporting_bound_values() -> None:
    task, upstream, lease = _binding_fixture()
    original = deepcopy(task.metadata_json)
    observation = _project_binding(task, upstream, [lease])
    assert observation["status"] == "recorded"
    assert observation["scope"] == "recorded_invocation"
    assert observation["lease_reference_status"] == "matched"
    assert observation["lease_id"] == str(lease.id)
    assert observation["bindings_applied"] == original["handler_result"]["input_binding_audit"]["bindings_applied"]
    assert observation["prospect_count"] == 1
    assert "primary_prospect" not in observation
    assert "not-for-observer" not in str(observation)
    assert task.metadata_json == original


def test_projection_does_not_treat_missing_or_skipped_receipt_as_empty_success() -> None:
    task, upstream, lease = _binding_fixture()
    result = task.metadata_json["handler_result"]
    task.metadata_json["input_binding_audit"] = result.pop("input_binding_audit")
    assert _project_binding(task, upstream, [lease]) == {"status": "unavailable"}
    result["input_binding_audit"] = {"bindings_applied": [], "skipped": "no_dependencies"}
    observation = _project_binding(task, upstream, [lease])
    assert observation["status"] == "skipped"
    assert observation["reason_code"] == "no_dependencies"


def test_projection_rejects_mismatched_receipt_scope_and_malformed_count() -> None:
    for key in ("tenant_id", "mission_id", "task_id"):
        task, upstream, lease = _binding_fixture()
        task.metadata_json["handler_result"]["runtime_context"][key] = str(uuid4())
        assert _project_binding(task, upstream, [lease]) == {"status": "invalid"}
    task, upstream, lease = _binding_fixture()
    task.metadata_json["handler_result"]["input_binding_audit"]["bindings_applied"][0]["count"] = True
    assert _project_binding(task, upstream, [lease]) == {"status": "invalid"}


def test_projection_does_not_attribute_receipt_to_unrelated_lease_or_source_task() -> None:
    task, upstream, lease = _binding_fixture()
    foreign_id = str(uuid4())
    audit = task.metadata_json["handler_result"]["input_binding_audit"]
    audit["valid_empty_upstream"] = [
        {
            "classification": "valid_empty",
            "source_task_id": str(upstream.id),
            "source_action": "web.research",
            "reason": "fixture reason",
            "evidence_coverage": "incomplete",
        },
        {
            "classification": "valid_empty",
            "source_task_id": foreign_id,
            "source_action": "web.research",
            "reason": "unscoped reason",
        },
    ]
    lease.tenant_id = str(uuid4())
    observation = _project_binding(task, upstream, [lease])
    assert observation["lease_reference_status"] == "unresolved"
    assert "lease_id" not in observation
    matched, unresolved = observation["valid_empty_upstream"]
    assert matched["source_task_id"] == str(upstream.id)
    assert matched["evidence_coverage"] == "incomplete"
    assert unresolved["source_reference_status"] == "unresolved"
    assert "source_task_id" not in unresolved
    assert foreign_id not in str(observation)
