"""Bounded CRM review contract regression."""

from copy import deepcopy
from unittest.mock import MagicMock, patch

import pytest

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.artifact_schemas import (
    CRM_RECORDS_SCHEMA,
    crm_filtered_collection_evidence,
    validate_artifact_payload,
)
from backend.services.mission_composition.coverage import assess_coverage
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.lexical import (
    crm_collection_observation,
    express_crm_collection,
)
from backend.services.mission_composition.service import _runtime_deliverable_request
from backend.services.plugins.crm_client import CrmSearchResult, StandardCrmClient
from backend.services.tools.sales_actions import sales_research
from backend.services.tools.schemas import ToolInvocation
from tests.unit.services.test_tgse_crm_conditioned_relationships import context, page


@pytest.mark.parametrize("quantity", [1, 3, 7])
def test_bounded_review(quantity: int) -> None:
    instruction = f"Review {quantity} existing CRM companies and identify missing information."
    intent = interpret_instruction(instruction)
    assert intent.requested_quantity == quantity
    assert intent.interpretation_ready, intent.ambiguity
    coverage = assess_coverage(intent)
    assert coverage.requested_quantity == quantity
    assert coverage.scope_key == f"hubspot:company:bounded:{quantity}"
    compiled = build_action_input(action_name="sales.research", intent=intent)
    assert compiled["context"]["requested_quantity"] == quantity
    assert compiled["context"]["crm_match_mode"] == "bounded_companies"
    assert "missing_information" in {f.field_key for f in _runtime_deliverable_request(intent).fields}
    observation = crm_collection_observation(instruction)
    assert observation is not None
    rendered = express_crm_collection(observation.canonical_attributes())
    assert (
        rendered and crm_collection_observation(rendered).canonical_attributes() == observation.canonical_attributes()
    )


def _bounded_action():
    intent = interpret_instruction("Review three existing CRM companies and identify missing information.")
    bound = build_action_input(action_name="sales.research", intent=intent)
    fields = bound["context"]["missing_attribute_fields"]
    records = [
        {
            "id": str(i),
            "properties": {**{f: None for f in fields}, "name": f"Fixture {i}"},
            "observed_attribute_fields": fields,
        }
        for i in range(1, 4)
    ]
    return bound, records


@pytest.mark.parametrize(
    "variant", ["valid", "short", "omitted", "duplicate", "forged_missing", "bad_scope", "unrequested_contact"]
)
def test_bounded_evidence(variant):
    bound, records = _bounded_action()
    client = MagicMock()
    client.list_companies.return_value = CrmSearchResult(
        records,
        3,
        "hubspot",
        True,
        200,
        collection_complete=False,
        page_count=1,
        selection_complete=True,
    )
    with patch("backend.services.tools.sales_actions.default_crm_client", return_value=client):
        output = sales_research(ToolInvocation(action="sales.research", input=bound), context()).output
    assert client.list_companies.call_args.kwargs["requested_quantity"] == 3
    payload = deepcopy(output["crm_records"])
    proof = deepcopy(
        crm_filtered_collection_evidence({"tool_invocation": {"action": "sales.research", "input": bound}}, output)
    )
    if variant == "short":
        payload.pop()
    elif variant == "omitted":
        proof["matches"][0]["properties"].pop("website")
    elif variant == "duplicate":
        payload[1] = deepcopy(payload[0])
        proof["matches"][1] = deepcopy(proof["matches"][0])
    elif variant == "forged_missing":
        payload[0]["missing_information"]["website"]["status"] = "present"
    elif variant == "bad_scope":
        proof["collection"]["scope"] = "all_companies"
    elif variant == "unrequested_contact":
        payload[0]["contacts"] = []
    assert bool(validate_artifact_payload(CRM_RECORDS_SCHEMA, payload, crm_collection_evidence=proof)) == (
        variant != "valid"
    )


@pytest.mark.parametrize("variant", ["short", "omitted", "duplicate"])
def test_client_does_not_qualify_incomplete_selection(variant):
    bound, records = _bounded_action()
    if variant == "short":
        records.pop()
    elif variant == "omitted":
        records[0]["properties"].pop("website")
    else:
        records[1]["id"] = records[0]["id"]
    authority = MagicMock()
    authority.request.return_value = page(records)
    ctx = context()
    with patch("backend.services.plugins.crm_client.get_default_network_egress_authority", return_value=authority):
        result = StandardCrmClient().list_companies(
            context=ctx,
            credential=ctx.runtime_credentials["sales.research"],
            requested_quantity=3,
            attribute_fields=tuple(bound["context"]["missing_attribute_fields"]),
        )
    assert result.selection_complete is not True
