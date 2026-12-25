"""Native composer, provider client and artifact qualification."""

from __future__ import annotations

import json
import uuid
from unittest.mock import MagicMock, patch

import pytest

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.artifact_schemas import ARTIFACT_SCHEMAS_BY_KEY, validate_artifact_payload
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.network_egress import NetworkEgressResponse
from backend.services.plugins.crm_client import CrmSearchResult, StandardCrmClient
from backend.services.tools.sales_actions import sales_research
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation


def context():
    return ActionRuntimeContext(
        tenant_id=str(uuid.uuid4()),
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="tgse",
        lease_id=str(uuid.uuid4()),
    )


@pytest.mark.parametrize(
    "instruction", ["List all HubSpot companies.", "Retrieve all companies currently stored in HubSpot."]
)
def test_collection_compiles_existing_read_job(instruction):
    intent = interpret_instruction(instruction)
    assert intent.interpretation_ready, intent.ambiguity
    assert intent.requested_outcomes == ["read_crm"]
    assert intent.target_entities[0].type == "company_collection"
    result = build_action_input(action_name="sales.research", intent=intent)
    assert result["lead"] == {}
    assert result["context"]["crm_match_mode"] == "all_companies"


@pytest.mark.parametrize(
    "instruction", ["List all HVAC companies in HubSpot.", "List all HubSpot companies except Acme."]
)
def test_filtered_request_not_broadened(instruction):
    intent = interpret_instruction(instruction)
    assert not any(e.type == "company_collection" for e in intent.target_entities)


def page(ids, cursor):
    return (
        None,
        NetworkEgressResponse(
            status_code=200,
            headers={},
            body_truncated=False,
            body_text=json.dumps(
                {
                    "results": [{"id": i, "properties": {"name": "Co " + i}} for i in ids],
                    "count": len(ids),
                    "source": "hubspot",
                    "object_type": "companies",
                    "collection_page": True,
                    "next_cursor": cursor,
                }
            ),
        ),
    )


def test_client_follows_cursor_and_refuses_partial_collection():
    client = StandardCrmClient()
    authority = MagicMock()
    credential = {"secret_value": "fixture-only", "trusted_destination_hosts": ["api.crm.example.com"]}
    with patch("backend.services.plugins.crm_client.get_default_network_egress_authority", return_value=authority):
        authority.request.side_effect = [page(["1"], "cursor-two"), page(["2"], None)]
        result = client.list_companies(context=context(), credential=credential)
        assert result.real and result.collection_complete and result.page_count == 2
        assert [r["id"] for r in result.results] == ["1", "2"]
        assert "after=cursor-two" in authority.request.call_args.kwargs["url"]
        authority.request.side_effect = [page(["1"], "more")]
        partial = client.list_companies(context=context(), credential=credential, max_records=1)
        assert not partial.real and partial.collection_complete is False
        authority.request.side_effect = [page(["1"], "same"), page(["2"], "same")]
        loop = client.list_companies(context=context(), credential=credential)
        assert not loop.real and loop.collection_complete is False


def test_collection_produces_same_crm_artifact():
    client = MagicMock()
    client.list_companies.return_value = CrmSearchResult(
        [{"id": "1", "properties": {"name": "One"}}, {"id": "2", "properties": {"name": "Two"}}],
        2,
        "hubspot",
        True,
        200,
        collection_complete=True,
        page_count=2,
    )
    invocation = ToolInvocation(
        action="sales.research",
        input={"lead": {}, "context": {"require_external_crm": True, "crm_match_mode": "all_companies"}},
    )
    with patch("backend.services.tools.sales_actions.default_crm_client", return_value=client):
        result = sales_research(invocation, context())
        assert [r["id"] for r in result.output["crm_records"]] == ["1", "2"]
        assert result.output["crm_collection"]["complete"] is True
        assert not validate_artifact_payload(ARTIFACT_SCHEMAS_BY_KEY["crm_records"], result.output["crm_records"])
        client.list_companies.return_value.collection_complete = False
        with pytest.raises(ValueError, match="incomplete"):
            sales_research(invocation, context())


def test_bounded_selection_distinguishes_exhaustion():
    client = StandardCrmClient()
    authority = MagicMock()
    credential = {"secret_value": "fixture-only", "trusted_destination_hosts": ["api.crm.example.com"]}
    with patch("backend.services.plugins.crm_client.get_default_network_egress_authority", return_value=authority):
        authority.request.side_effect = [page(["1", "2", "3"], "more")]
        result = client.list_companies(context=context(), credential=credential, requested_quantity=3)
        assert result.real and result.selection_complete and not result.collection_complete
        assert result.count == 3 and authority.request.call_count == 1
        authority.request.side_effect = [page(["1", "2"], None)]
        result = client.list_companies(context=context(), credential=credential, requested_quantity=3)
        assert result.real and result.collection_complete and result.selection_complete is False
        authority.request.side_effect = [page(["1", "1", "3"], "more")]
        result = client.list_companies(context=context(), credential=credential, requested_quantity=3)
        assert not result.real and not result.selection_complete
        with pytest.raises(ValueError, match="bounded"):
            client.list_companies(context=context(), credential=credential, requested_quantity=True)
