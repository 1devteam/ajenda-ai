"""Production-path company/contact relation qualification."""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from unittest.mock import MagicMock, patch

import pytest

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.artifact_schemas import ARTIFACT_SCHEMAS_BY_KEY, validate_artifact_payload
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.service import _runtime_deliverable_request
from backend.services.network_egress import NetworkEgressResponse
from backend.services.plugins.crm_client import CrmSearchResult, StandardCrmClient, company_contacts_observed
from backend.services.tools.sales_actions import sales_research
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation


def context() -> ActionRuntimeContext:
    return ActionRuntimeContext(
        tenant_id=str(uuid.uuid4()),
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="tgse",
        lease_id=str(uuid.uuid4()),
    )


def row() -> dict:
    return {
        "id": "101",
        "properties": {"name": "Example"},
        "contacts": [{"id": "201", "properties": {"email": "a@example.com"}}],
        "contact_association": {
            "source": "hubspot",
            "from_object_type": "company",
            "from_id": "101",
            "to_object_type": "contact",
            "complete": True,
            "page_count": 1,
            "provider_path": "/crm/objects/2026-09/companies/101/associations/contacts",
            "edges": [{"toObjectId": 201, "associationTypes": [{"category": "HUBSPOT_DEFINED", "typeId": 280}]}],
        },
    }


@pytest.mark.parametrize(
    "instruction",
    [
        "List all HubSpot companies and retrieve the contacts associated with those companies.",
        "List all HubSpot companies and retrieve their associated contacts.",
        "List all HubSpot companies and retrieve contacts associated with them.",
    ],
)
def test_associated_contact_antecedent_compiles(instruction: str) -> None:
    intent = interpret_instruction(instruction)
    assert intent.interpretation_ready, intent.ambiguity
    assert intent.requested_outcomes == ["read_crm"]
    assert intent.target_entities[0].attributes["related_object"] == "contact"
    compiled = build_action_input(action_name="sales.research", intent=intent)
    assert compiled["context"]["crm_match_mode"] == "all_companies"
    assert compiled["context"]["include_associated_contacts"] is True
    request = _runtime_deliverable_request(intent)
    assert request is not None and any(field.field_key == "contacts" for field in request.fields)


def test_relation_observation_identity_and_empty_edges() -> None:
    original = row()
    assert company_contacts_observed(original)
    mismatch = deepcopy(original)
    mismatch["contacts"][0]["id"] = "202"
    assert not company_contacts_observed(mismatch)
    mismatch = deepcopy(original)
    mismatch["contact_association"]["complete"] = False
    assert not company_contacts_observed(mismatch)
    original["contacts"] = []
    original["contact_association"]["edges"] = []
    assert company_contacts_observed(original)


def test_native_collection_producer_preserves_association_evidence() -> None:
    client = MagicMock()
    original = row()
    client.list_companies.return_value = CrmSearchResult(
        [original], 1, "hubspot", True, 200, collection_complete=True, page_count=1
    )
    invocation = ToolInvocation(
        action="sales.research",
        input={
            "lead": {},
            "context": {
                "require_external_crm": True,
                "crm_match_mode": "all_companies",
                "include_associated_contacts": True,
            },
        },
    )
    with patch("backend.services.tools.sales_actions.default_crm_client", return_value=client):
        result = sales_research(invocation, context())
        assert client.list_companies.call_args.kwargs["include_associated_contacts"] is True
        record = result.output["crm_records"][0]
        assert record["contacts"] == original["contacts"]
        assert record["contact_association"] == original["contact_association"]
        assert result.output["crm_collection"]["associated_contacts_complete"] is True
        assert not validate_artifact_payload(ARTIFACT_SCHEMAS_BY_KEY["crm_records"], [record])
        original["contacts"] = []
        with pytest.raises(ValueError, match=r"association|associated"):
            sales_research(invocation, context())


def test_client_refuses_missing_native_edge_evidence() -> None:
    client = StandardCrmClient()
    authority = MagicMock()
    credential = {"secret_value": "fixture-only", "trusted_destination_hosts": ["api.crm.example.com"]}
    original = row()

    def response(record: dict) -> tuple:
        return (
            None,
            NetworkEgressResponse(
                status_code=200,
                headers={},
                body_truncated=False,
                body_text=json.dumps(
                    {
                        "results": [record],
                        "count": 1,
                        "source": "hubspot",
                        "object_type": "companies",
                        "collection_page": True,
                        "next_cursor": None,
                    }
                ),
            ),
        )

    with patch("backend.services.plugins.crm_client.get_default_network_egress_authority", return_value=authority):
        authority.request.return_value = response(original)
        result = client.list_companies(context=context(), credential=credential, include_associated_contacts=True)
        assert result.real and result.collection_complete
        assert "include_associated_contacts=true" in authority.request.call_args.kwargs["url"]
        original.pop("contact_association")
        authority.request.return_value = response(original)
        result = client.list_companies(context=context(), credential=credential, include_associated_contacts=True)
        assert not result.real and result.collection_complete is False
