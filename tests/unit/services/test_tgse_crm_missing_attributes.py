"""Native CRM attribute evidence qualification."""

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
from backend.services.plugins.crm_client import CrmSearchResult, StandardCrmClient, company_attribute_observations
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


@pytest.mark.parametrize(
    ("instruction", "fields"),
    [
        ("List all HubSpot companies and identify missing website, phone, industry.", ["website", "phone", "industry"]),
        (
            "Review all HubSpot companies and identify which are missing websites, phone numbers, and industry information.",
            ["website", "phone", "industry"],
        ),
        ("List all HubSpot companies and check missing domain and city.", ["domain", "city"]),
    ],
)
def test_missing_attribute_predicate_bound(instruction: str, fields: list[str]) -> None:
    intent = interpret_instruction(instruction)
    assert intent.interpretation_ready, intent.ambiguity
    assert intent.requested_outcomes == ["read_crm"]
    assert intent.target_entities[0].attributes["missing_attribute_fields"] == fields
    compiled = build_action_input(action_name="sales.research", intent=intent)
    assert compiled["context"]["missing_attribute_fields"] == fields
    assert compiled["context"]["crm_match_mode"] == "all_companies"
    request = _runtime_deliverable_request(intent)
    assert request is not None and any(field.field_key == "missing_information" for field in request.fields)


def test_attribute_values_preserve_provider_distinctions() -> None:
    row = {
        "id": "101",
        "observed_attribute_fields": ["website", "phone", "industry"],
        "properties": {"name": "Example", "website": None, "phone": "", "industry": "TECHNOLOGY"},
    }
    expected = {
        "website": {"status": "missing", "value": None},
        "phone": {"status": "missing", "value": ""},
        "industry": {"status": "present", "value": "TECHNOLOGY"},
    }
    assert company_attribute_observations(row, ["website", "phone", "industry"]) == expected
    omitted = deepcopy(row)
    omitted["properties"].pop("industry")
    with pytest.raises(ValueError, match="not returned"):
        company_attribute_observations(omitted, ["website", "phone", "industry"])
    with pytest.raises(ValueError, match="scope"):
        company_attribute_observations(row, ["website"])


def test_producer_binds_missing_information_to_existing_artifact() -> None:
    client = MagicMock()
    row = {
        "id": "101",
        "observed_attribute_fields": ["website", "industry"],
        "properties": {"name": "Example", "website": None, "industry": "TECHNOLOGY"},
    }
    client.list_companies.return_value = CrmSearchResult(
        [row], 1, "hubspot", True, 200, collection_complete=True, page_count=1
    )
    invocation = ToolInvocation(
        action="sales.research",
        input={
            "lead": {},
            "context": {
                "require_external_crm": True,
                "crm_match_mode": "all_companies",
                "missing_attribute_fields": ["website", "industry"],
            },
        },
    )
    with patch("backend.services.tools.sales_actions.default_crm_client", return_value=client):
        result = sales_research(invocation, context())
        assert client.list_companies.call_args.kwargs["attribute_fields"] == ("website", "industry")
        record = result.output["crm_records"][0]
        assert record["missing_information"]["website"] == {"status": "missing", "value": None}
        assert record["missing_information"]["industry"] == {"status": "present", "value": "TECHNOLOGY"}
        assert record["provider_properties"] == row["properties"]
        assert result.output["crm_collection"]["attribute_observations_complete"] is True
        assert not validate_artifact_payload(ARTIFACT_SCHEMAS_BY_KEY["crm_records"], [record])
        row["properties"].pop("industry")
        with pytest.raises(ValueError, match="not returned"):
            sales_research(invocation, context())


def test_network_collection_refuses_unreturned_requested_property() -> None:
    client = StandardCrmClient()
    authority = MagicMock()
    credential = {"secret_value": "fixture-only", "trusted_destination_hosts": ["api.crm.example.com"]}
    row = {"id": "101", "observed_attribute_fields": ["industry"], "properties": {"name": "Example", "industry": None}}

    def page(record: dict) -> tuple:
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
        authority.request.return_value = page(row)
        result = client.list_companies(context=context(), credential=credential, attribute_fields=("industry",))
        assert result.real and result.collection_complete
        assert "attribute_fields=industry" in authority.request.call_args.kwargs["url"]
        row["properties"].pop("industry")
        authority.request.return_value = page(row)
        result = client.list_companies(context=context(), credential=credential, attribute_fields=("industry",))
        assert not result.real and result.collection_complete is False
