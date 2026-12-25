"""Literal normalization, conditional interpretation and shared expression qualification."""

from __future__ import annotations

import pytest

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.coverage import assess_coverage, crm_collection_scope_key
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.lexical import (
    crm_collection_observation,
    express_company_attribute_filter,
)
from backend.services.mission_composition.interpretation.normalize import normalize_instruction_text
from backend.services.plugins.contracts import company_collection_attribute_scope, partition_company_attribute_matches

NAME = "Ajenda Test \u2013 Pixel Ridge Technologies"


def test_literal_values_survive_shared_normalization() -> None:
    literal = '"companys  reseach & O\'Brien"'
    text = f"List all HubSpot companys with name recorded as {literal} and retrieve their contacts."
    result = normalize_instruction_text(text, spelling_enabled=True)
    assert result.normalized == text.replace("HubSpot companys", "HubSpot companies")
    assert [(change.original, change.replacement) for change in result.spelling_corrections] == [
        ("companys", "companies")
    ]
    observation = crm_collection_observation(result.normalized)
    assert observation is not None
    assert observation.attribute_filter == ("name", literal[1:-1])


@pytest.mark.parametrize("value", [NAME, "companys  reseach", "Acme: West", "Acme and Sons"])
def test_literal_predicate_survives_interpretation_and_compilation(value: str) -> None:
    predicate = {"field": "name", "operator": "equals", "value": value}
    phrase = express_company_attribute_filter(predicate)
    instruction = f"List all HubSpot companies {phrase} and retrieve their contacts and identify missing website, phone, industry."
    intent = interpret_instruction(instruction, spelling_enabled=True)
    assert intent.interpretation_ready, intent.ambiguity
    assert intent.requested_outcomes == ["read_crm"]
    assert len(intent.target_entities) == 1
    entity = intent.target_entities[0]
    assert entity.attributes["company_attribute_filter"] == predicate
    assert crm_collection_scope_key(entity) is not None
    bound = build_action_input(action_name="sales.research", intent=intent)
    assert bound["lead"] == {}
    assert bound["context"]["include_associated_contacts"] is True
    assert bound["context"]["company_attribute_filter"] == predicate
    assert bound["context"]["missing_attribute_fields"] == ["website", "phone", "industry"]


def test_literal_name_is_not_a_source_directive() -> None:
    intent = interpret_instruction('List all HubSpot companies with name recorded as "Local fixture".')
    assert intent.requested_outcomes == ["read_crm"]
    assert assess_coverage(intent).mode == "public_or_provider"


def test_exact_name_is_not_substring_or_missing_provider_evidence() -> None:
    predicate = {"field": "name", "operator": "equals", "value": NAME}
    scope = company_collection_attribute_scope(["website", "phone", "industry"], predicate)
    assert scope == ("website", "phone", "industry", "name")
    rows = [
        {
            "id": rid,
            "observed_attribute_fields": list(scope),
            "properties": {"name": name, "website": None, "phone": None, "industry": None},
        }
        for rid, name in (("101", NAME), ("102", NAME + " West"), ("103", None))
    ]
    assert partition_company_attribute_matches(rows, predicate, observation_scope=scope) == ([rows[0]], ["103"])
    rows[2]["properties"].pop("name")
    with pytest.raises(ValueError, match="not returned"):
        partition_company_attribute_matches(rows, predicate, observation_scope=scope)
