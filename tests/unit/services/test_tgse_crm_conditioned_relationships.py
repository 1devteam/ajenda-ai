"""Qualify predicate-scoped CRM relationships and truthful dependent completion."""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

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
from backend.services.mission_composition.deliverable_projection import project_deliverable_request
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.service import _runtime_deliverable_request
from backend.services.network_egress import NetworkEgressResponse
from backend.services.plugins.crm_client import CrmSearchResult, StandardCrmClient
from backend.services.tools.sales_actions import sales_research
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation

PREDICATE = {"field": "industry", "operator": "equals", "value": "HVAC"}
FIELDS = ["website", "phone"]
SCOPE = ("website", "phone", "industry")
INSTRUCTION = (
    "List all HubSpot companies with industry recorded as HVAC and retrieve the contacts "
    "associated with those companies and identify missing website, phone."
)


def context() -> ActionRuntimeContext:
    ctx = ActionRuntimeContext(
        tenant_id=str(uuid.uuid4()),
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="tgse",
        lease_id=str(uuid.uuid4()),
    )
    ctx.runtime_credentials["sales.research"] = {
        "secret_value": "fixture-only",
        "trusted_destination_hosts": ["api.crm.example.com"],
    }
    return ctx


def rows() -> list[dict]:
    return [
        {
            "id": rid,
            "properties": {"name": f"Company {rid}", "industry": value, "website": None, "phone": "123"},
            "observed_attribute_fields": list(SCOPE),
        }
        for rid, value in (("101", "HVAC"), ("102", "SOFTWARE"), ("103", None))
    ]


def association(cid: str) -> dict:
    return {
        "contacts": [{"id": "201", "properties": {"email": "fixture@example.com"}}],
        "contact_association": {
            "source": "hubspot",
            "from_object_type": "company",
            "from_id": cid,
            "to_object_type": "contact",
            "complete": True,
            "page_count": 1,
            "provider_path": f"/crm/objects/2026-09/companies/{cid}/associations/contacts",
            "edges": [{"toObjectId": 201, "associationTypes": [{"typeId": 280}]}],
        },
    }


def response(data: dict) -> tuple:
    return (None, NetworkEgressResponse(status_code=200, headers={}, body_truncated=False, body_text=json.dumps(data)))


def page(items: list[dict], cursor: str | None = None) -> tuple:
    return response(
        {
            "results": items,
            "count": len(items),
            "source": "hubspot",
            "object_type": "companies",
            "collection_page": True,
            "next_cursor": cursor,
        }
    )


@pytest.mark.parametrize(
    "instruction",
    [
        INSTRUCTION,
        "List all HubSpot companies with industry equal to HVAC and identify missing website and phone and retrieve their contacts.",
        "List all HubSpot companies with industry set to HVAC; retrieve contacts associated with them; check missing website; inspect missing phone.",
    ],
)
def test_conditioned_relationships_bind_together(instruction: str) -> None:
    intent = interpret_instruction(instruction)
    assert intent.interpretation_ready, intent.ambiguity
    assert intent.requested_outcomes == ["read_crm"]
    bound = build_action_input(action_name="sales.research", intent=intent)
    assert bound["lead"] == {}
    assert bound["context"]["company_attribute_filter"] == PREDICATE
    assert bound["context"]["include_associated_contacts"] is True
    assert bound["context"]["missing_attribute_fields"] == FIELDS


@pytest.mark.parametrize("mode", ["positive", "empty", "partial", "wrong_identity"])
def test_client_only_hydrates_proven_filtered_antecedents(mode: str) -> None:
    items = rows()
    if mode == "empty":
        items[0]["properties"]["industry"] = None
    authority = MagicMock()
    reply = {
        "source": "hubspot",
        "record_type": "company",
        "hubspot_object_type": "companies",
        "id": "999" if mode == "wrong_identity" else "101",
        **association("101"),
    }
    authority.request.side_effect = [
        page(items[:1], "next"),
        page(items[1:], "next" if mode == "partial" else None),
        response(reply),
    ]
    with patch("backend.services.plugins.crm_client.get_default_network_egress_authority", return_value=authority):
        ctx = context()
        result = StandardCrmClient().list_companies(
            context=ctx,
            credential=ctx.runtime_credentials["sales.research"],
            attribute_fields=SCOPE,
            include_associated_contacts=True,
            association_predicate=PREDICATE,
        )
    paths = [urlsplit(c.kwargs["url"]) for c in authority.request.call_args_list]
    assert all("include_associated_contacts" not in parse_qs(p.query) for p in paths[:2])
    if mode in {"partial", "empty"}:
        assert len(paths) == 2
    else:
        assert len(paths) == 3 and paths[2].path == "/v1/records/company/101"
        assert parse_qs(paths[2].query) == {"include_associated_contacts": ["true"]}
    assert result.collection_complete is (mode in {"positive", "empty"})
    if mode == "positive":
        assert result.results[0]["contacts"][0]["id"] == "201"
        assert all("contacts" not in item for item in result.results[1:])


@pytest.mark.parametrize("empty", [False, True])
def test_completion_requires_all_conditioned_evidence(empty: bool) -> None:
    intent = interpret_instruction(INSTRUCTION)
    bound = build_action_input(action_name="sales.research", intent=intent)
    invocation = ToolInvocation(action="sales.research", input=bound)
    items = rows()
    if empty:
        items[0]["properties"]["industry"] = None
    else:
        items[0].update(association("101"))
    client = MagicMock()
    client.list_companies.return_value = CrmSearchResult(
        items, 3, "hubspot", True, 200, collection_complete=True, page_count=2
    )
    with patch("backend.services.tools.sales_actions.default_crm_client", return_value=client):
        output = sales_research(invocation, context()).output
    assert client.list_companies.call_args.kwargs["attribute_fields"] == SCOPE
    assert client.list_companies.call_args.kwargs["association_predicate"] == PREDICATE
    assert len(output["crm_records"]) == int(not empty)
    request = _runtime_deliverable_request(intent)
    assert request is not None

    def check(data: dict, *, strict: bool = False) -> bool:
        proof = crm_filtered_collection_evidence(
            {"tool_invocation": {"action": "sales.research", "input": bound}}, data
        )
        projection = project_deliverable_request(request, minimum_rows=3 if strict else 0)
        materialized = MaterializedArtifact(
            artifact_key="crm_records", payload=data["crm_records"], crm_collection_evidence=proof
        )
        return evaluate_deliverable_completion(projection, [materialized]).complete

    assert check(output)
    assert not check(output, strict=True)
    invalid = deepcopy(output)
    invalid["crm_collection"]["associated_contacts_complete"] = False
    assert not check(invalid)
    invalid = deepcopy(output)
    invalid["crm_collection"]["attribute_observations_complete"] = False
    assert not check(invalid)
    invalid = deepcopy(output)
    invalid["crm_scan_records"][1].update(association("102"))
    assert not check(invalid)
    invalid = deepcopy(output)
    invalid["crm_scan_records"][0]["properties"].pop("industry")
    assert not check(invalid)
    if empty:
        assert validate_artifact_payload(CRM_RECORDS_SCHEMA, [])
    else:
        invalid = deepcopy(output)
        invalid["crm_records"][0]["contacts"] = []
        assert not check(invalid)
        invalid = deepcopy(output)
        invalid["crm_records"][0]["missing_information"]["website"]["status"] = "present"
        assert not check(invalid)
