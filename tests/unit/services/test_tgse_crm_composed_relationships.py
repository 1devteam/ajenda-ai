"""Native compositional relationship and evidence-driven artifact checks."""

from __future__ import annotations

import uuid
from copy import deepcopy
from unittest.mock import MagicMock, patch

import pytest

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.artifact_schemas import CRM_RECORDS_SCHEMA, validate_artifact_payload
from backend.services.mission_composition.deliverable_completion import (
    MaterializedArtifact,
    evaluate_deliverable_completion,
)
from backend.services.mission_composition.deliverable_projection import project_deliverable_request
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.service import _runtime_deliverable_request
from backend.services.plugins.crm_client import CrmSearchResult
from backend.services.tools.sales_actions import sales_research
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation

FIELDS = ["website", "phone", "industry"]
INSTRUCTION = "List all HubSpot companies and retrieve the contacts associated with those companies and identify missing website, phone, industry."


def context() -> ActionRuntimeContext:
    return ActionRuntimeContext(
        tenant_id=str(uuid.uuid4()),
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="tgse",
        lease_id=str(uuid.uuid4()),
    )


def company(cid: str, contact: str | None) -> dict:
    return {
        "id": cid,
        "properties": {"name": f"Company {cid}", "website": None, "phone": "", "industry": "SOFTWARE"},
        "observed_attribute_fields": FIELDS,
        "contacts": [{"id": contact, "properties": {"email": "fixture@example.com"}}] if contact else [],
        "contact_association": {
            "source": "hubspot",
            "from_object_type": "company",
            "from_id": cid,
            "to_object_type": "contact",
            "complete": True,
            "page_count": 1,
            "provider_path": f"/crm/objects/2026-09/companies/{cid}/associations/contacts",
            "edges": [{"toObjectId": int(contact), "associationTypes": [{"typeId": 280}]}] if contact else [],
        },
    }


@pytest.mark.parametrize(
    "instruction",
    [
        INSTRUCTION,
        "List all HubSpot companies and identify missing websites, phone numbers, and industry information and retrieve their contacts.",
        "List all HubSpot companies; retrieve contacts associated with them; check missing website; inspect missing phone and industry.",
    ],
)
def test_composition_keeps_both_relationships(instruction: str) -> None:
    intent = interpret_instruction(instruction)
    assert intent.interpretation_ready, intent.ambiguity
    assert intent.requested_outcomes == ["read_crm"]
    assert len(intent.target_entities) == 1
    entity = intent.target_entities[0]
    assert entity.attributes["related_object"] == "contact"
    assert entity.attributes["missing_attribute_fields"] == FIELDS
    bound = build_action_input(action_name="sales.research", intent=intent)
    assert bound["lead"] == {}
    assert bound["context"]["include_associated_contacts"] is True
    assert bound["context"]["missing_attribute_fields"] == FIELDS
    request = _runtime_deliverable_request(intent)
    assert request is not None
    assert {"contacts", "missing_information", "company_name"} <= {field.field_key for field in request.fields}


def test_producer_and_completion_share_actual_relationship_evidence() -> None:
    intent = interpret_instruction(INSTRUCTION)
    bound = build_action_input(action_name="sales.research", intent=intent)
    request = _runtime_deliverable_request(intent)
    assert request is not None
    client = MagicMock()
    rows = [company("101", "201"), company("102", None)]
    client.list_companies.return_value = CrmSearchResult(
        rows, 2, "hubspot", True, 200, collection_complete=True, page_count=1
    )
    with patch("backend.services.tools.sales_actions.default_crm_client", return_value=client):
        result = sales_research(ToolInvocation(action="sales.research", input=bound), context())
        assert client.list_companies.call_args.kwargs["attribute_fields"] == tuple(FIELDS)
        assert client.list_companies.call_args.kwargs["include_associated_contacts"] is True
        records = result.output["crm_records"]
        assert records[0]["contacts"] == rows[0]["contacts"]
        assert records[1]["contacts"] == []
        assert records[1]["contact_association"]["complete"] is True
        assert records[1]["missing_information"]["industry"] == {"status": "present", "value": "SOFTWARE"}
        assert records[1]["missing_information"]["website"] == {"status": "missing", "value": None}
        assert not validate_artifact_payload(CRM_RECORDS_SCHEMA, records)
        projection = project_deliverable_request(request)
        assert evaluate_deliverable_completion(
            projection,
            [
                MaterializedArtifact(artifact_key="crm_records", payload=records),
            ],
        ).complete
        # Missing relation proof cannot be disguised as an empty contact result.
        no_proof = deepcopy(records)
        no_proof[1].pop("contact_association")
        assert not evaluate_deliverable_completion(
            projection,
            [
                MaterializedArtifact(artifact_key="crm_records", payload=no_proof),
            ],
        ).complete
        # Incorrect missing attributes invalidate the artifact.
        wrong = deepcopy(records)
        wrong[0]["missing_information"]["industry"]["status"] = "missing"
        assert validate_artifact_payload(CRM_RECORDS_SCHEMA, wrong)
        wrong = deepcopy(records)
        wrong[0]["contacts"] = []
        assert validate_artifact_payload(CRM_RECORDS_SCHEMA, wrong)
        rows[1]["properties"].pop("industry")
        with pytest.raises(ValueError, match="not returned"):
            sales_research(ToolInvocation(action="sales.research", input=bound), context())


def test_filtered_relation_retains_antecedent_and_predicate() -> None:
    intent = interpret_instruction(
        "List all HubSpot companies with industry recorded as HVAC and retrieve their contacts."
    )
    entity = intent.target_entities[0]
    assert entity.attributes["company_attribute_filter"]["value"] == "HVAC"
    assert entity.attributes["related_object"] == "contact"
    bound = build_action_input(action_name="sales.research", intent=intent)
    assert bound["context"]["company_attribute_filter"] == entity.attributes["company_attribute_filter"]
    assert bound["context"]["include_associated_contacts"] is True
