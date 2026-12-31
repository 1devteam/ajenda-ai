from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.domain.mission import MISSION_TASK_GRAPH_METADATA_KEY
from backend.services.mission_acceptance import _evaluate_scoped_requirements
from backend.services.mission_composition.acceptance_contract import composition_acceptance_contract
from backend.services.mission_composition.service import MissionCompositionService

INSTRUCTION = (
    "Review three existing CRM companies and identify missing information. Read Ajenda's approved business profile."
)


def _connected_inventory():
    return ({"hubspot-crm"}, {"hubspot"}, {"hubspot": ("hubspot-crm", "api_key")}, {"hubspot-crm": "api_key"})


def test_unsupported_verifier_does_not_veto_ready_governed_scope() -> None:
    # Same provider inventory seam as existing reciprocal composition tests.
    # No credentials are retrieved or provider requests sent.
    with patch("backend.services.mission_composition.service._connected_sets", return_value=_connected_inventory()):
        record = MissionCompositionService().compose(tenant_id="scope-execution-fixture", instruction=INSTRUCTION)
    assert record.intent.objective_scope_status == "complete"
    assert all(preview.local_plan_ready for preview in record.scoped_previews)
    assert record.ready_to_start
    assert len(record.planned_steps) == 2
    assert set(record.allowed_actions) == {"sales.research", "retrieval.hybrid_search"}
    requirements = composition_acceptance_contract(record, score_threshold_10=7)["scope_requirements"]
    unqualified = next(item for item in requirements if item.get("verification_status") == "unqualified")
    assert unqualified["nodes"][0]["action"] == "sales.research"
    assert any(field["field_key"] == "missing_information" for field in unqualified["deliverable"]["fields"])
    assert any(item.get("artifact") == "business_profile_facts" for item in requirements)


def test_governance_still_denies_unselected_action() -> None:
    with patch("backend.services.mission_composition.service._connected_sets", return_value=_connected_inventory()):
        record = MissionCompositionService().compose(
            tenant_id="scope-execution-fixture",
            instruction=INSTRUCTION,
            requested_allowed_actions=["retrieval.hybrid_search"],
        )
    assert not record.ready_to_start
    assert not record.planned_steps


def test_missing_connection_remains_a_real_execution_hold() -> None:
    record = MissionCompositionService().compose(tenant_id="scope-execution-fixture", instruction=INSTRUCTION)
    assert not record.ready_to_start
    assert not record.planned_steps


def test_completed_unqualified_task_never_becomes_verified() -> None:
    req = {
        "scope_id": "scope-1",
        "verification_status": "unqualified",
        "nodes": [{"node_key": "scope-1:record", "action": "record.search", "artifact": "crm_records"}],
    }
    graph = {
        "nodes": [
            {
                "key": "scope-1:record",
                "output_contract": {"artifact": "crm_records", "objective_scope_id": "scope-1"},
                "input_contract": {"tool_invocation": {"action": "record.search", "input": {}}},
            }
        ]
    }
    mission = SimpleNamespace(id="mission", tenant_id="tenant", metadata_json={MISSION_TASK_GRAPH_METADATA_KEY: graph})
    task = SimpleNamespace(
        id="task",
        status="completed",
        tenant_id="tenant",
        mission_id="mission",
        metadata_json={"graph_node_key": "scope-1:record"},
    )
    scope_results = []
    met, reasons = _evaluate_scoped_requirements(
        [task], [req], session=MagicMock(), mission=mission, scope_results=scope_results
    )
    assert not met
    assert reasons
    assert scope_results[0]["status"] == "unfulfilled"
    assert scope_results[0]["observed_tasks"][0]["status"] == "completed"
    assert scope_results[0]["verification_status"] == "unqualified"

    task.tenant_id = "other-tenant"
    met, reasons = _evaluate_scoped_requirements([task], [req], session=MagicMock(), mission=mission, scope_results=[])
    assert not met
    assert any("foreign" in reason for reason in reasons)
