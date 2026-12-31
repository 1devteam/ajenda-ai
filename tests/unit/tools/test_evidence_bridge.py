from __future__ import annotations

import uuid
from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from backend.domain.evidence import EvidenceRecord
from backend.domain.execution_task import ExecutionTask
from backend.domain.lineage_record import LineageRecord
from backend.domain.worker_lease import WorkerLease
from backend.services.mission_runtime_projection import build_execution_task_payload
from backend.services.tools.evidence_bridge import (
    CanonicalToolEvidenceError,
    build_tool_action_evidence_records,
    require_canonical_source_observation_evidence,
    require_canonical_tool_action_evidence,
)
from backend.services.tools.schemas import SideEffectClass


def _task(*, tenant_id: str | None = None, task_id: uuid.UUID | None = None) -> ExecutionTask:
    return ExecutionTask(
        id=task_id or uuid.uuid4(),
        tenant_id=tenant_id or str(uuid.uuid4()),
        mission_id=uuid.uuid4(),
        title="tool task",
        description="tool task",
        status="running",
        metadata_json={"task_type": "tool.invoke", "task_graph_node_key": "node-1"},
        compliance_category="operational",
        jurisdiction="US-ALL",
        requires_human_review=False,
    )


def _lease(*, task: ExecutionTask) -> WorkerLease:
    return WorkerLease(
        id=uuid.uuid4(),
        tenant_id=task.tenant_id,
        task_id=task.id,
        status="active",
        holder_identity="worker",
    )


def _lineage(*, task: ExecutionTask, lease: WorkerLease) -> LineageRecord:
    return LineageRecord(
        id=uuid.uuid4(),
        tenant_id=task.tenant_id,
        mission_id=task.mission_id,
        task_id=task.id,
        worker_lease_id=lease.id,
        relationship_type="task_output",
        relationship_reason="tool action completed",
        metadata_json={},
    )


def _tool_output(*, task: ExecutionTask, lease: WorkerLease) -> dict[str, object]:
    return {
        "handler": "tool.invoke",
        "status": "completed",
        "schema_version": 1,
        "action": "record.search",
        "requested_action": "record.search",
        "provider": "local_records",
        "side_effect_class": SideEffectClass.NONE.value,
        "output": {"count": 1},
        "evidence": [
            {
                "evidence_type": "action_result",
                "evidence_source": "tool.invoke.record.search",
                "action_name": "record.search",
                "tool_provider": "local_records",
                "tenant_id": task.tenant_id,
                "task_id": str(task.id),
                "mission_id": str(task.mission_id),
                "summary": "Found 1 account record.",
                "structured_payload": {"count": 1},
                "records_inspected": ["acct-1"],
                "records_changed": [],
                "confidence": 1.0,
                "limitations": ["local proof provider"],
                "provenance": {"provider": "LocalRecordProvider"},
                "lineage": {
                    "artifact_evidence_id": "emitted-action-evidence",
                    "origin_type": "source_observation",
                    "source_identity": {"source_system": "local_records", "source_record_id": "acct-1"},
                    "root_evidence_ids": ["record:acct-1"],
                    "resolution": "known",
                },
                "side_effect_class": SideEffectClass.NONE.value,
                "collection_status": "collected",
            }
        ],
        "records_inspected": ["acct-1"],
        "records_changed": [],
        "summary": "Found 1 account record.",
        "confidence": 1.0,
        "limitations": [],
        "runtime_context": {"worker_id": "worker", "lease_id": str(lease.id)},
    }


def test_build_tool_action_evidence_records_maps_evidence_to_durable_contract() -> None:
    task = _task()
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)

    records = build_tool_action_evidence_records(
        task=task,
        lease=lease,
        task_output=_tool_output(task=task, lease=lease),
        lineage_record=lineage,
    )

    assert len(records) == 1
    record = records[0]
    assert record.tenant_id == task.tenant_id
    assert record.mission_id == task.mission_id
    assert record.execution_task_id == task.id
    assert record.task_graph_node_key == "node-1"
    assert record.evidence_type == "execution_trace"
    assert record.evidence_source == "tool.invoke.record.search"
    assert record.structured_payload == {"count": 1}
    assert record.artifact_references == [
        {
            "artifact_type": "lineage_record",
            "relationship_type": "task_output",
            "relationship_reason": "tool action completed",
            "lineage_record_id": str(lineage.id),
        }
    ]
    assert (
        record.provenance_metadata["runtime_path"]
        == "TaskDispatcher -> WorkerRuntimeService.complete -> EvidenceRecord"
    )
    assert record.provenance_metadata["tool_evidence_type"] == "action_result"
    assert record.provenance_metadata["records_inspected"] == ["acct-1"]
    assert record.provenance_metadata["evidence_lineage"] == {
        "schema_version": 1,
        "artifact_evidence_id": str(record.id),
        "origin_type": "source_observation",
        "source_identity": {"source_system": "local_records", "source_record_id": "acct-1"},
        "root_evidence_ids": ["record:acct-1"],
        "parent_evidence_ids": [],
        "ancestor_evidence_ids": [],
        "resolution": "known",
    }
    assert record.trust_signal == {
        "confidence": 1.0,
        "side_effect_class": SideEffectClass.NONE.value,
        "collection_status": "collected",
    }
    assert record.collection_status == "collected"


def test_build_tool_action_evidence_records_maps_action_result_evidence_alias() -> None:
    task = _task()
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)
    output = _tool_output(task=task, lease=lease)
    output["evidence"][0]["evidence_type"] = "action_result_evidence"  # type: ignore[index]

    records = build_tool_action_evidence_records(
        task=task,
        lease=lease,
        task_output=output,
        lineage_record=lineage,
    )

    assert len(records) == 1
    assert records[0].evidence_type == "execution_trace"
    assert records[0].provenance_metadata["tool_evidence_type"] == "action_result_evidence"


def test_build_tool_action_evidence_records_ignores_non_tool_outputs() -> None:
    task = _task()
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)

    assert (
        build_tool_action_evidence_records(
            task=task,
            lease=lease,
            task_output={"handler": "echo", "status": "completed"},
            lineage_record=lineage,
        )
        == []
    )


def test_build_tool_action_evidence_records_requires_tool_evidence() -> None:
    task = _task()
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)

    with pytest.raises(ValueError, match="must include evidence"):
        build_tool_action_evidence_records(
            task=task,
            lease=lease,
            task_output={"handler": "tool.invoke", "status": "completed"},
            lineage_record=lineage,
        )

    with pytest.raises(ValueError, match="must be non-empty"):
        build_tool_action_evidence_records(
            task=task,
            lease=lease,
            task_output={"handler": "tool.invoke", "status": "completed", "evidence": []},
            lineage_record=lineage,
        )


def test_build_tool_action_evidence_records_fails_closed_on_scope_mismatch() -> None:
    task = _task()
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)
    output = _tool_output(task=task, lease=lease)
    output["evidence"][0]["tenant_id"] = str(uuid.uuid4())  # type: ignore[index]

    with pytest.raises(ValueError, match="tenant_id must match"):
        build_tool_action_evidence_records(
            task=task,
            lease=lease,
            task_output=output,
            lineage_record=lineage,
        )


def test_build_tool_action_evidence_records_requires_task_output_lineage() -> None:
    task = _task()
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)
    lineage.relationship_type = "other"

    with pytest.raises(ValueError, match="task_output lineage"):
        build_tool_action_evidence_records(
            task=task,
            lease=lease,
            task_output=_tool_output(task=task, lease=lease),
            lineage_record=lineage,
        )


def test_build_tool_action_evidence_records_ignores_incomplete_tool_output() -> None:
    task = _task()
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)
    output = _tool_output(task=task, lease=lease)
    output["status"] = "failed"

    assert build_tool_action_evidence_records(task=task, lease=lease, task_output=output, lineage_record=lineage) == []


def test_build_tool_action_evidence_records_handles_malformed_optional_task_graph_node_key_safely() -> None:
    task = _task()
    task.metadata_json["task_graph_node_key"] = {"unexpected": "object"}
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)

    records = build_tool_action_evidence_records(
        task=task,
        lease=lease,
        task_output=_tool_output(task=task, lease=lease),
        lineage_record=lineage,
    )

    assert len(records) == 1
    assert records[0].task_graph_node_key is None


def test_build_tool_action_evidence_records_handles_malformed_optional_capability_reference_safely() -> None:
    task = _task()
    task.metadata_json["capability_reference"] = {"capability_id": "not-a-uuid"}
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)

    records = build_tool_action_evidence_records(
        task=task,
        lease=lease,
        task_output=_tool_output(task=task, lease=lease),
        lineage_record=lineage,
    )

    assert len(records) == 1
    assert records[0].capability_id is None


def test_build_tool_action_evidence_records_handles_malformed_optional_adapter_reference_safely() -> None:
    task = _task()
    task.metadata_json["adapter_reference"] = {"adapter_id": "not-a-uuid"}
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)

    records = build_tool_action_evidence_records(
        task=task,
        lease=lease,
        task_output=_tool_output(task=task, lease=lease),
        lineage_record=lineage,
    )

    assert len(records) == 1
    assert records[0].capability_adapter_id is None


def test_evidence_api_create_does_not_call_runtime_bridge() -> None:
    from pathlib import Path

    route_source = Path("backend/api/routes/evidence.py").read_text()

    assert "build_tool_action_evidence_records" not in route_source
    assert "evidence_bridge" not in route_source


def test_runtime_bridge_does_not_call_evidence_api_route() -> None:
    from pathlib import Path

    bridge_source = Path("backend/services/tools/evidence_bridge.py").read_text()

    assert "backend.api.routes.evidence" not in bridge_source


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"graph_node_key": " canonical "}, "canonical"),
        ({"materialization_selection_reference": {"node_key": "selected"}}, "selected"),
        ({"graph_node_key": "canonical", "task_graph_node_key": "old"}, "canonical"),
        ({"graph_node_key": None, "task_graph_node_key": "old"}, "old"),
        ({"graph_node_key": {"bad": True}, "task_graph_node_key": 3}, None),
        ({"graph_node_key": "x" * 161}, None),
        ({"task_graph_node_key": "x" * 161}, None),
        ({}, None),
    ],
)
def test_bridge_projects_optional_existing_node_identity(metadata: dict[str, object], expected: str | None) -> None:
    task = _task()
    task.metadata_json = metadata
    lease = _lease(task=task)
    record = build_tool_action_evidence_records(
        task=task,
        lease=lease,
        task_output=_tool_output(task=task, lease=lease),
        lineage_record=_lineage(task=task, lease=lease),
    )[0]
    assert record.task_graph_node_key == expected
    assert record.materialization_reference is not None
    assert record.materialization_reference["schema_version"] == 2
    assert record.schema_version == 1


def _canonical_fixture() -> tuple[ExecutionTask, WorkerLease, LineageRecord, EvidenceRecord, Mock]:
    task = _task()
    task.metadata_json = build_execution_task_payload(
        {
            "graph_node_key": "research-node",
            "payload_preview": {
                "runtime_task_type": "tool.invoke",
                "input_contract": {"tool_invocation": {"action": "record.search"}},
            },
        }
    )
    lease = _lease(task=task)
    lineage = _lineage(task=task, lease=lease)
    output = _tool_output(task=task, lease=lease)
    task.metadata_json["handler_result"] = output
    lineage.metadata_json = output
    task.status = "completed"
    lease.status = "released"
    record = build_tool_action_evidence_records(
        task=task,
        lease=lease,
        task_output=output,
        lineage_record=lineage,
    )[0]
    session = Mock(spec=Session)
    session.get.side_effect = lambda model, identity: {
        (ExecutionTask, task.id): task,
        (WorkerLease, lease.id): lease,
        (LineageRecord, lineage.id): lineage,
    }.get((model, identity))
    session.scalars.return_value.all.return_value = [record]
    return task, lease, lineage, record, session


def _validate_canonical(record: EvidenceRecord, session: Mock) -> None:
    item = require_canonical_tool_action_evidence(
        session=session,
        record=record,
        expected_action="record.search",
        expected_role=None,
    )
    assert item.action_name == "record.search"
    session.add.assert_not_called()
    session.flush.assert_not_called()
    session.commit.assert_not_called()


def test_materialized_node_identity_reaches_durable_canonical_evidence() -> None:
    task, _, _, record, session = _canonical_fixture()
    assert "task_graph_node_key" not in task.metadata_json
    assert record.task_graph_node_key == "research-node"
    _validate_canonical(record, session)
    item = require_canonical_source_observation_evidence(session=session, record=record)
    assert item.action_name == "record.search"


@pytest.mark.parametrize("legacy_key", [None, "historical-node"])
def test_historical_bridge_projection_remains_exact(legacy_key: str | None) -> None:
    task, _, _, record, session = _canonical_fixture()
    if legacy_key is not None:
        task.metadata_json["task_graph_node_key"] = legacy_key
    # Recreate the original persisted v1 projection, independent of the new key resolver.
    assert record.materialization_reference is not None
    record.materialization_reference["schema_version"] = 1
    record.task_graph_node_key = legacy_key
    _validate_canonical(record, session)
    record.task_graph_node_key = "research-node"
    with pytest.raises(CanonicalToolEvidenceError, match="not the canonical runtime bridge projection"):
        _validate_canonical(record, session)


@pytest.mark.parametrize("version", [None, True, 2.0, "2", 3])
def test_canonical_evidence_rejects_unsupported_reference_version(version: object) -> None:
    _, _, _, record, session = _canonical_fixture()
    assert record.materialization_reference is not None
    record.materialization_reference["schema_version"] = version
    with pytest.raises(CanonicalToolEvidenceError, match="reference version is unsupported"):
        _validate_canonical(record, session)


def test_new_reference_rejects_forged_identity_and_payload() -> None:
    _, _, _, record, session = _canonical_fixture()
    record.task_graph_node_key = "forged-node"
    with pytest.raises(CanonicalToolEvidenceError, match="not the canonical runtime bridge projection"):
        _validate_canonical(record, session)
    record.task_graph_node_key = "research-node"
    record.structured_payload = {"count": 999}
    with pytest.raises(CanonicalToolEvidenceError, match="not the canonical runtime bridge projection"):
        _validate_canonical(record, session)


def test_canonical_reference_versions_do_not_bypass_unique_projection_check() -> None:
    task, lease, lineage, record, session = _canonical_fixture()
    duplicate = build_tool_action_evidence_records(
        task=task,
        lease=lease,
        task_output=lineage.metadata_json,
        lineage_record=lineage,
    )[0]
    assert duplicate.materialization_reference is not None
    duplicate.materialization_reference["schema_version"] = 1
    duplicate.task_graph_node_key = None
    session.scalars.return_value.all.return_value = [record, duplicate]
    with pytest.raises(CanonicalToolEvidenceError, match="projection is not unique"):
        _validate_canonical(record, session)


def test_canonical_reference_keeps_relational_scope_check() -> None:
    _, lease, _, record, session = _canonical_fixture()
    lease.tenant_id = "other-tenant"
    with pytest.raises(CanonicalToolEvidenceError, match="runtime scope disagrees"):
        _validate_canonical(record, session)


def test_declared_artifact_is_replayed_from_existing_runtime_contract():
    from backend.services.tools.evidence_bridge import declared_materialized_artifact_reference

    task, _, _, record, session = _canonical_fixture()
    task.metadata_json["expected_output_contract"] = {"artifact": "crm_records"}
    reference = declared_materialized_artifact_reference(task, str(record.id))
    task.metadata_json["materialized_artifacts"] = [reference]
    record.artifact_references = [*record.artifact_references, reference]
    _validate_canonical(record, session)
    original = list(record.artifact_references)
    record.artifact_references = [*original[:-1], {**reference, "evidence_id": str(uuid.uuid4())}]
    with pytest.raises(CanonicalToolEvidenceError):
        _validate_canonical(record, session)
    record.artifact_references = original
    task.metadata_json["materialized_artifacts"] = [{**reference, "artifact_key": "forged"}]
    with pytest.raises(CanonicalToolEvidenceError):
        _validate_canonical(record, session)
