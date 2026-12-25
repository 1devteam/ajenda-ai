"""Qualify CRM identity and production contracts in the real application environment."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.artifact_schemas import (
    ARTIFACT_SCHEMAS_BY_KEY,
    validate_artifact_payload,
)
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.plugins.crm_client import CrmSearchResult
from backend.services.tools.sales_actions import sales_research
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation


@pytest.mark.parametrize(
    "name",
    [
        "Ajenda Test \u2013 Pixel Ridge Technologies",
        "North Coast \u2014 Metal Works",
        "Baker - Hill Plumbing",
        "Élan Medical Systems",
        "Miller & Stone",
        "Acme Roofing",
    ],
)
def test_named_company_remains_literal(name: str) -> None:
    intent = interpret_instruction(f"Read the approved HubSpot CRM record for {name}.")
    assert "read_crm" in intent.requested_outcomes
    assert intent.target_entities[0].name == name
    assert build_action_input(action_name="sales.research", intent=intent)["lead"]["company"] == name


def test_unresolved_crm_company_is_not_placeholder() -> None:
    intent = interpret_instruction("Read HubSpot CRM records.")
    with pytest.raises(ValueError, match="scope"):
        build_action_input(action_name="sales.research", intent=intent)


def _context() -> ActionRuntimeContext:
    return ActionRuntimeContext(
        tenant_id=str(uuid.uuid4()),
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="tgse-unit",
        lease_id=str(uuid.uuid4()),
    )


def _invocation(name: str) -> ToolInvocation:
    return ToolInvocation(
        action="sales.research",
        input={"lead": {"company": name}, "context": {"require_external_crm": True, "crm_match_mode": "exact_name"}},
    )


def test_observed_records_are_bound_to_crm_output_without_profile_substitution() -> None:
    client = MagicMock()
    client.search.return_value = CrmSearchResult(
        results=[
            {"id": "222", "properties": {"name": "Other Ventures"}},
            {"id": "123", "properties": {"name": "Acme \u2013 Roofing", "website": None, "phone": None}},
            {"id": "123", "properties": {"name": "Acme \u2013 Roofing"}},
            {"properties": {"name": "Acme \u2013 Roofing"}},
        ],
        count=4,
        source="hubspot",
        real=True,
        status_code=200,
    )
    with (
        patch("backend.services.tools.sales_actions.default_crm_client", return_value=client),
        patch(
            "backend.services.tools.sales_actions.default_company_and_domain",
            side_effect=AssertionError("profile must not override explicit target"),
        ),
    ):
        result = sales_research(_invocation("Acme \u2013 Roofing"), _context())
    assert client.search.call_args.kwargs["company"] == "Acme \u2013 Roofing"
    assert client.search.call_args.kwargs["domain"] == ""
    rows = result.output["crm_records"]
    assert [row["id"] for row in rows] == ["123"]
    assert rows[0]["company"] == "Acme \u2013 Roofing"
    assert rows[0]["website"] is None
    assert rows[0]["source"] == "hubspot"
    assert rows[0]["provider_properties"]["phone"] is None
    assert result.output["prospect_candidates"] == rows
    assert len(result.output["crm_matches"]) == 4
    assert not validate_artifact_payload(ARTIFACT_SCHEMAS_BY_KEY["crm_records"], rows)


def test_empty_external_match_does_not_create_company() -> None:
    client = MagicMock()
    client.search.return_value = CrmSearchResult(results=[], count=0, source="hubspot", real=True, status_code=200)
    with patch("backend.services.tools.sales_actions.default_crm_client", return_value=client):
        result = sales_research(_invocation("No Such Company"), _context())
    assert result.output["crm_matches"] == []
    assert result.output["crm_records"] == []
    assert result.output["prospect_candidates"] == []
