"""Observer independence and truthful queue publication, without live side effects."""

from __future__ import annotations

import uuid
from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config import Settings
from backend.domain.execution_task import ExecutionTask
from backend.repositories.runtime_queue_dispatch_repository import (
    QueuePublicationObservation,
    RuntimeQueueDispatchRepository,
)
from backend.services.mission_composition import deliverable_runtime_read_model as refresh_module
from backend.services.mission_composition import shadow_preview as shadow_module
from backend.services.mission_composition.deliverable_contract import extract_deliverable_request
from backend.services.mission_composition.deliverable_runtime_observability import build_deliverable_runtime_state_read
from backend.services.mission_composition.deliverable_runtime_state import (
    DELIVERABLE_RUNTIME_STATE_METADATA_KEY,
    build_deliverable_runtime_state,
)
from backend.services.mission_runtime_evidence_projection import build_mission_runtime_evidence_projection


@pytest.mark.parametrize(
    "enabled, raises, expected", [(True, False, "recorded"), (False, False, "disabled"), (True, True, "unavailable")]
)
def test_completion_is_independent_of_shadow(monkeypatch, enabled, raises, expected):
    preview = shadow_module.build_shadow_preview(
        proposal_id="proposal",
        preview_id="preview",
        task_graph={"nodes": []},
        planned_artifact_keys=("introduction_drafts",),
        coverage_assessment=None,
        epistemic_context=None,
    )
    request = extract_deliverable_request("Return drafts.")
    state = build_deliverable_runtime_state(request, shadow_preview=preview)
    assert state is not None
    mission_id = uuid.uuid4()
    task = ExecutionTask(
        id=uuid.uuid4(),
        tenant_id="tenant",
        mission_id=mission_id,
        title="drafts",
        description="test",
        status="completed",
        metadata_json={
            "expected_output_contract": {"artifact": "introduction_drafts"},
            "handler_result": {"output": {"introduction_drafts": [{"company": "Acme", "subject": "Hello"}]}},
        },
    )
    metadata = {"mission_intake": {"context": {"composition": {DELIVERABLE_RUNTIME_STATE_METADATA_KEY: state}}}}
    monkeypatch.setattr(refresh_module, "shadow_graft_enabled", lambda: True)
    monkeypatch.setattr(shadow_module, "get_settings", lambda: Mock(shadow_graft_enabled=True))
    baseline, complete = refresh_module.refresh_deliverable_completion_metadata(metadata, [task])
    assert complete is not None and complete.complete
    previous = baseline["mission_intake"]["context"]["composition"][DELIVERABLE_RUNTIME_STATE_METADATA_KEY]
    original = deepcopy(baseline)
    monkeypatch.setattr(refresh_module, "shadow_graft_enabled", lambda: enabled)
    monkeypatch.setattr(shadow_module, "get_settings", lambda: Mock(shadow_graft_enabled=enabled))
    # The state module imported the flag function directly; it reads the same settings.
    if raises or not enabled:
        observer = Mock(side_effect=RuntimeError("observer failed"))
        monkeypatch.setattr(refresh_module, "reconcile_shadow_preview", observer)
    updated, observed = refresh_module.refresh_deliverable_completion_metadata(baseline, [task])
    current = updated["mission_intake"]["context"]["composition"][DELIVERABLE_RUNTIME_STATE_METADATA_KEY]
    assert observed == complete
    assert current["completion"] == previous["completion"]
    assert current["shadow_observation_status"] == expected
    assert baseline == original
    if not enabled or raises:
        assert current["runtime_reconciliation"] == previous["runtime_reconciliation"]
        view = build_deliverable_runtime_state_read(updated)
        assert view is not None and view.complete and view.runtime_reconciliation is None
        if not enabled:
            observer.assert_not_called()


@pytest.mark.parametrize("enabled", [False, True])
def test_optional_preview_failure_cannot_block_composition(monkeypatch, enabled):
    monkeypatch.setattr(shadow_module, "shadow_graft_enabled", lambda: enabled)
    builder = Mock(side_effect=RuntimeError("observer failed"))
    monkeypatch.setattr(shadow_module, "build_shadow_preview", builder)
    result = shadow_module.try_build_shadow_preview(
        proposal_id="p",
        preview_id="p:shadow",
        task_graph={},
        planned_artifact_keys=(),
        coverage_assessment=None,
        epistemic_context=None,
    )
    assert result is None
    assert builder.call_count == int(enabled)


def test_publication_is_not_inferred_from_task_state():
    mission_id, task_id = uuid.uuid4(), uuid.uuid4()
    task = ExecutionTask(
        id=task_id,
        tenant_id="tenant",
        mission_id=mission_id,
        title="test",
        description="test",
        status="completed",
        metadata_json={},
    )
    now = datetime.now(UTC)
    row = QueuePublicationObservation(uuid.uuid4(), "tenant", mission_id, task_id, "pending", 2, None, None, now)
    foreign = QueuePublicationObservation(uuid.uuid4(), "other", mission_id, task_id, "published", 1, now, None, now)
    kwargs = dict(
        mission_id=mission_id, tenant_id="tenant", mission_metadata={}, tasks=[task], leases=[], lineage=[], evidence=[]
    )
    for rows, status in [
        (None, "unavailable"),
        ([], "no_dispatch_record"),
        ([foreign], "no_dispatch_record"),
        ([row, row], "invalid"),
        ([row], "recorded"),
    ]:
        view = build_mission_runtime_evidence_projection(**kwargs, queue_publications=rows)
        publication = view.task_flows[0]["queue_publication"]
        assert publication["status"] == status
        if status == "recorded":
            assert publication["dispatch_status"] == "pending" and publication["published_at"] is None
    published = QueuePublicationObservation(row.id, "tenant", mission_id, task_id, "cancelled", 1, now, now, now)
    view = build_mission_runtime_evidence_projection(**kwargs, queue_publications=[published])
    assert view.task_flows[0]["queue_publication"]["published_at"] == now.isoformat()
    assert view.task_flows[0]["queue_publication"]["scope"] == "latest_dispatch_row"


def test_publication_query_respects_existing_privileges():
    session = MagicMock()
    mission_id = uuid.uuid4()
    repo = RuntimeQueueDispatchRepository(session)
    connection = session.connection.return_value
    connection.scalar.return_value = False
    assert repo.observe_mission_publication(tenant_id="tenant", mission_id=mission_id) is None
    connection.execute.assert_not_called()
    connection.scalar.return_value = True
    connection.execute.return_value.tuples.return_value = []
    assert repo.observe_mission_publication(tenant_id="tenant", mission_id=mission_id) == []
    statement = connection.execute.call_args.args[0]
    sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert "payload_json" not in sql and "last_error" not in sql
    assert "tenant" in sql and mission_id.hex in sql.replace("-", "") and "FOR UPDATE" not in sql
    session.commit.assert_not_called()
    session.flush.assert_not_called()
    session.begin_nested.assert_not_called()
    connection.scalar.side_effect = SQLAlchemyError("unavailable")
    assert repo.observe_mission_publication(tenant_id="tenant", mission_id=mission_id) is None


def test_shadow_flag_configuration(monkeypatch):
    monkeypatch.setenv("AJENDA_SHADOW_GRAFT_ENABLED", "false")
    assert Settings(_env_file=None).shadow_graft_enabled is False
    monkeypatch.setenv("AJENDA_SHADOW_GRAFT_ENABLED", "true")
    assert Settings(_env_file=None).shadow_graft_enabled is True


def test_invalid_shadow_payload_cannot_invalidate_completion(monkeypatch):
    monkeypatch.setattr(refresh_module, "shadow_graft_enabled", lambda: True)
    request = extract_deliverable_request("Return drafts.")
    assert request is not None
    state = build_deliverable_runtime_state(request)
    assert state is not None
    state["shadow_preview"] = {"grants_execution_authority": True}
    metadata = {"mission_intake": {"context": {"composition": {DELIVERABLE_RUNTIME_STATE_METADATA_KEY: state}}}}
    task = ExecutionTask(
        id=uuid.uuid4(),
        tenant_id="tenant",
        mission_id=uuid.uuid4(),
        title="drafts",
        description="test",
        status="completed",
        metadata_json={
            "expected_output_contract": {"artifact": "introduction_drafts"},
            "handler_result": {"output": {"introduction_drafts": [{"company": "Acme", "subject": "Hello"}]}},
        },
    )
    updated, completion = refresh_module.refresh_deliverable_completion_metadata(metadata, [task])
    assert completion is not None and completion.complete
    raw = updated["mission_intake"]["context"]["composition"][DELIVERABLE_RUNTIME_STATE_METADATA_KEY]
    assert raw["shadow_preview"] == state["shadow_preview"]
    assert raw["shadow_observation_status"] == "unavailable"
    view = build_deliverable_runtime_state_read(updated)
    assert view is not None and view.complete
    assert view.shadow_preview is None and view.runtime_reconciliation is None
    # Canonical forged authority is still rejected, not treated as an observer gap.
    raw["grants_execution_authority"] = True
    unchanged, denied = refresh_module.refresh_deliverable_completion_metadata(updated, [task])
    assert denied is None and unchanged == updated
