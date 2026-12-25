"""Source-preserving CRM relation and prohibition regression."""

import pytest

from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.entrypoint import reciprocal_material, reproduce_understanding


@pytest.mark.parametrize("name", ["Northstar Fabrication", "cedar retail", "Delta Logistics LLC", "Aster Dynamics"])
def test_named_provider_target_is_not_public_research(name):
    intent = interpret_instruction(f"Research the HubSpot company {name}.")
    assert intent.interpreter_version == "50"
    assert intent.requested_outcomes == ["read_crm"]
    assert intent.target_entities[0].name == name
    assert intent.requested_quantity is None
    assert intent.interpretation_ready
    rendered = reproduce_understanding(intent)
    assert rendered and reciprocal_material(interpret_instruction(rendered)) == reciprocal_material(intent)


@pytest.mark.parametrize(
    "suffix", ["in Dallas.", "Northstar Fabrication and send messages.", "all companies.", '"Northstar Fabrication".']
)
def test_unbound_named_provider_scope_does_not_default_to_public_discovery(suffix):
    intent = interpret_instruction(f"Research the HubSpot company {suffix}")
    assert "research_prospects" not in intent.requested_outcomes
    assert not intent.interpretation_ready
    assert any(c.field == "crm_named_record" for c in intent.ambiguity)


def test_composite_crm_read_and_policy_remain_separate():
    prompt = "List all HubSpot companies with industry recorded as RETAIL and retrieve their associated contacts and identify missing website and phone. Do not send messages."
    intent = interpret_instruction(prompt)
    assert intent.interpretation_ready
    assert intent.target_entities[0].attributes["related_object"] == "contact"
    assert intent.target_entities[0].attributes["missing_attribute_fields"] == ["website", "phone"]
    assert intent.forbidden_actions == ["gtm.email_send"]
    rendered = reproduce_understanding(intent)
    assert rendered and reciprocal_material(interpret_instruction(rendered)) == reciprocal_material(intent)


def test_nominal_collection_without_cardinality_clarifies():
    intent = interpret_instruction(
        "HubSpot companies, industry recorded as MANUFACTURING. Their associated contacts; identify missing website and phone. Do not send messages."
    )
    assert not intent.interpretation_ready
    assert any(c.field == "crm_collection_scope" for c in intent.ambiguity)
    assert intent.forbidden_actions == ["gtm.email_send"]
    assert not intent.target_entities
