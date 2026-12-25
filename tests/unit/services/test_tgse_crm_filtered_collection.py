"""Native predicate, negative-result proof and acceptance-path qualification."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.artifact_schemas import (
    CRM_RECORDS_SCHEMA,
    crm_filtered_collection_evidence,
    validate_artifact_payload,
)
from backend.services.mission_composition.deliverable_completion import (
    MaterializedArtifact,
    evaluate_deliverable_completion,
)
from backend.services.mission_composition.deliverable_contract import DeliverableFieldRequirement, DeliverableRequest
from backend.services.mission_composition.deliverable_projection import project_deliverable_request
from backend.services.mission_composition.deliverable_runtime_artifacts import collect_materialized_artifacts
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.plugins.contracts import partition_company_attribute_matches
from backend.services.plugins.crm_client import CrmSearchResult
from backend.services.tools.sales_actions import sales_research
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation
from backend.services.worker_runtime_service import _validate_declared_output_contract


def predicate() -> dict:
    return {"field": "industry", "operator": "equals", "value": "HVAC"}


def rows() -> list[dict]:
    return [
        {"id": "101", "properties": {"name": "Unknown", "industry": None}, "observed_attribute_fields": ["industry"]},
        {
            "id": "102",
            "properties": {"name": "Other", "industry": "SOFTWARE"},
            "observed_attribute_fields": ["industry"],
        },
    ]


def metadata(output: dict) -> dict:
    return {
        "expected_output_contract": {"artifact": "crm_records"},
        "tool_invocation": {
            "action": "sales.research",
            "input": {
                "lead": {},
                "context": {
                    "require_external_crm": True,
                    "crm_match_mode": "all_companies",
                    "company_attribute_filter": predicate(),
                },
            },
        },
        "handler_result": {"output": output},
    }


def empty_output() -> dict:
    return {
        "crm_records": [],
        "crm_matches": [],
        "crm_scan_records": rows(),
        "source": "hubspot",
        "plugin_required": True,
        "real_response": {"status_code": 200},
        "crm_collection": {
            "scope": "all_companies",
            "complete": True,
            "page_count": 1,
            "count": 0,
            "scanned_count": 2,
            "attribute_filter": predicate(),
            "unknown_record_ids": ["101"],
            "unknown_count": 1,
            "result_status": "no_stored_matches",
        },
    }


@pytest.mark.parametrize(
    ("instruction", "field", "value"),
    [
        ("List all HubSpot companies with industry recorded as HVAC.", "industry", "HVAC"),
        ("List all HubSpot companies with city equal to Dallas.", "city", "Dallas"),
    ],
)
def test_filter_compiles_without_market_discovery(instruction: str, field: str, value: str) -> None:
    intent = interpret_instruction(instruction)
    assert intent.interpretation_ready, intent.ambiguity
    assert intent.requested_outcomes == ["read_crm"]
    assert intent.requested_quantity is None
    compiled = build_action_input(action_name="sales.research", intent=intent)
    assert compiled["lead"] == {}
    assert compiled["context"]["company_attribute_filter"] == {"field": field, "operator": "equals", "value": value}


def test_partition_keeps_unknown_distinct_from_nonmatch() -> None:
    items = rows()
    assert partition_company_attribute_matches(items, predicate()) == ([], ["101"])
    items.append(
        {"id": "103", "properties": {"name": "Matching", "industry": "hvac"}, "observed_attribute_fields": ["industry"]}
    )
    assert partition_company_attribute_matches(items, predicate()) == ([items[-1]], ["101"])
    items[0]["properties"].pop("industry")
    with pytest.raises(ValueError, match="not returned"):
        partition_company_attribute_matches(items, predicate())


def test_producer_emits_no_placeholder_and_no_unrelated_records() -> None:
    ctx = ActionRuntimeContext(
        tenant_id=str(uuid.uuid4()),
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="tgse",
        lease_id=str(uuid.uuid4()),
    )
    # Fixture credential is never transmitted: client is mocked at its existing boundary.
    ctx.runtime_credentials["sales.research"] = {"secret_value": "fixture-only"}
    client = MagicMock()
    client.list_companies.return_value = CrmSearchResult(
        rows(), 2, "hubspot", True, 200, collection_complete=True, page_count=1
    )
    invocation = ToolInvocation(**metadata({})["tool_invocation"])
    with patch("backend.services.tools.sales_actions.default_crm_client", return_value=client):
        result = sales_research(invocation, ctx)
        assert client.list_companies.call_args.kwargs["attribute_fields"] == ("industry",)
        assert (
            result.output["crm_records"] == result.output["crm_matches"] == result.output["prospect_candidates"] == []
        )
        assert result.output["crm_collection"]["unknown_record_ids"] == ["101"]
        proof = crm_filtered_collection_evidence(metadata(result.output), result.output)
        assert not validate_artifact_payload(CRM_RECORDS_SCHEMA, [], crm_collection_evidence=proof)
        client.list_companies.return_value.collection_complete = False
        with pytest.raises(ValueError, match="incomplete"):
            sales_research(invocation, ctx)


def test_runtime_requires_proof_and_revalidates_it_at_completion() -> None:
    output = empty_output()
    task = SimpleNamespace(id=uuid.uuid4(), status="completed", metadata_json=metadata(output))
    _validate_declared_output_contract(task, {"output": output})
    artifacts = collect_materialized_artifacts([task])
    assert len(artifacts) == 1 and artifacts[0].payload == []
    request = DeliverableRequest(
        scope="per_prospect",
        fields=(DeliverableFieldRequirement(field_key="company_name", source_text="company name"),),
    )
    projection = project_deliverable_request(request, minimum_rows=0)
    assert evaluate_deliverable_completion(projection, artifacts).complete
    strict = project_deliverable_request(request, minimum_rows=3)
    assert not evaluate_deliverable_completion(strict, artifacts).complete
    assert not evaluate_deliverable_completion(
        projection,
        [
            MaterializedArtifact(artifact_key="crm_records", payload=[]),
        ],
    ).complete
    assert validate_artifact_payload(CRM_RECORDS_SCHEMA, [])
    output["crm_collection"]["complete"] = False
    with pytest.raises(ValueError, match="completeness"):
        _validate_declared_output_contract(task, {"output": output})
    assert not evaluate_deliverable_completion(projection, collect_materialized_artifacts([task])).complete


def test_match_and_unknown_evidence_cannot_be_forged_by_count() -> None:
    output = empty_output()
    output["crm_scan_records"][1]["properties"]["industry"] = "HVAC"
    proof = crm_filtered_collection_evidence(metadata(output), output)
    assert validate_artifact_payload(CRM_RECORDS_SCHEMA, [], crm_collection_evidence=proof)
    output = empty_output()
    output["crm_scan_records"][0]["properties"].pop("industry")
    proof = crm_filtered_collection_evidence(metadata(output), output)
    assert validate_artifact_payload(CRM_RECORDS_SCHEMA, [], crm_collection_evidence=proof)
