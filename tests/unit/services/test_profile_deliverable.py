from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from backend.domain.enums import ExecutionTaskState
from backend.domain.execution_task import ExecutionTask
from backend.domain.mission import Mission
from backend.services.mission_composition.profile_deliverable import assemble_profile_deliverable


def _mission() -> Mission:
    mission = Mission(
        id=uuid.uuid4(),
        tenant_id="tenant-profile",
        objective="Read the approved business profile.",
        status="completed",
        compliance_category="operational",
        jurisdiction="US-ALL",
    )
    now = datetime.now(UTC)
    mission.created_at = now
    mission.updated_at = now
    return mission


def _task(mission: Mission, payload: dict[str, object]) -> ExecutionTask:
    task = ExecutionTask(
        id=uuid.uuid4(),
        tenant_id=mission.tenant_id,
        mission_id=mission.id,
        title="Profile read",
        description="Read approved profile",
        status=ExecutionTaskState.COMPLETED.value,
        metadata_json={
            "expected_output_contract": {"artifact": "business_profile_facts"},
            "handler_result": {"output": {"business_profile_facts": payload}},
        },
        requires_human_review=False,
    )
    now = datetime.now(UTC)
    task.created_at = now
    task.updated_at = now
    return task


def test_profile_deliverable_is_typed_and_authority_free() -> None:
    mission = _mission()
    deliverable = assemble_profile_deliverable(
        mission=mission,
        tasks=[
            _task(
                mission,
                {
                    "approved_facts": {"business_name": {"value": "Acme"}},
                    "profile_brief": {"facts": {"business_name": "Acme"}, "missing_fields": []},
                    "profile_id": str(uuid.uuid4()),
                },
            )
        ],
    )

    assert deliverable.kind == "business_profile_brief"
    assert deliverable.complete is True
    assert deliverable.grants_execution_authority is False


def test_profile_deliverable_fails_closed_for_missing_artifact() -> None:
    mission = _mission()
    with pytest.raises(ValueError, match="artifact is absent"):
        assemble_profile_deliverable(mission=mission, tasks=[])


def test_completed_profile_task_is_not_fulfilled_when_acceptance_failed():
    mission = _mission()
    mission.metadata_json = {"acceptance": {"status": "partially_met"}}
    result = assemble_profile_deliverable(
        mission=mission,
        tasks=[
            _task(
                mission,
                {
                    "approved_facts": {},
                    "profile_brief": {"facts": {}, "missing_fields": ["business_name"]},
                    "profile_id": str(uuid.uuid4()),
                },
            )
        ],
    )
    assert not result.complete


def test_scoped_profile_projection_does_not_claim_unverified_receipt():
    mission = _mission()
    task = _task(
        mission,
        {
            "approved_facts": {"business_name": {"value": "Acme"}},
            "profile_brief": {"facts": {"business_name": "Acme"}},
            "profile_id": str(uuid.uuid4()),
        },
    )
    task.metadata_json["expected_output_contract"]["objective_scope_id"] = "scope-profile"
    mission.metadata_json = {
        "acceptance": {
            "status": "partially_met",
            "objective_results": [
                {"scope_id": "scope-profile", "artifact_key": "business_profile_facts", "status": "unfulfilled"}
            ],
        }
    }
    result = assemble_profile_deliverable(mission=mission, tasks=[task])
    assert not result.complete
    assert result.evidence_ids == ()
