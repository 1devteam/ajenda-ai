"""Reciprocal qualification through the real interpreter and existing consumers."""

from __future__ import annotations

import pytest

from backend.services.mission_composition.action_inputs import build_action_input
from backend.services.mission_composition.coverage import assess_coverage
from backend.services.mission_composition.interpretation.entrypoint import (
    interpret_instruction_with_profile,
    reciprocal_material,
    reproduce_understanding,
)
from backend.services.mission_composition.service import _runtime_deliverable_request


@pytest.mark.parametrize(
    "instruction",
    [
        "List all HubSpot companies.",
        "List all HubSpot companies and retrieve the contacts associated with those companies.",
        "List all HubSpot companies and identify missing websites, phone numbers, and industry information.",
        "List all HubSpot companies and identify missing industry and domain and retrieve their contacts.",
        "List all HubSpot companies with industry equal to HVAC; retrieve contacts associated with them; inspect missing phone.",
        'List all HubSpot companies with name recorded as "Ajenda Test \u2013 Pixel Ridge Technologies" and retrieve the contacts associated with those companies and identify missing website, phone, industry.',
        'List all HubSpot companies with name recorded as "companys  reseach" and retrieve their contacts and identify missing domain.',
    ],
)
def test_reciprocal_collection_preserves_contracts(instruction: str) -> None:
    original, _, _ = interpret_instruction_with_profile(instruction, profile=None)
    assert original.interpretation_ready, original.ambiguity
    assert original.requested_outcomes == ["read_crm"]
    rendered = reproduce_understanding(original)
    assert rendered is not None, original.model_dump()
    assert rendered != original.normalized_instruction
    replay, _, _ = interpret_instruction_with_profile(rendered, profile=None)
    assert replay.interpretation_ready
    assert reciprocal_material(replay) == reciprocal_material(original)
    assert replay.target_entities == original.target_entities
    assert assess_coverage(replay) == assess_coverage(original)
    assert _runtime_deliverable_request(replay) == _runtime_deliverable_request(original)
    original_input = build_action_input(action_name="sales.research", intent=original)
    replay_input = build_action_input(action_name="sales.research", intent=replay)
    original_input["context"].pop("objective")
    replay_input["context"].pop("objective")
    assert replay_input == original_input


@pytest.mark.parametrize("mutation", ["identity", "predicate", "relation", "policy", "quantity"])
def test_reciprocal_collection_rejects_unproven_mutations(mutation: str) -> None:
    original, _, _ = interpret_instruction_with_profile(
        'List all HubSpot companies with name recorded as "Pixel Ridge" and retrieve their contacts and identify missing website.',
        profile=None,
    )
    assert original.interpretation_ready
    altered = original.model_copy(deep=True)
    attributes = altered.target_entities[0].attributes
    if mutation == "identity":
        attributes["selection"] = "first"
    elif mutation == "predicate":
        attributes["company_attribute_filter"]["value"] = "Copper Circuit"
    elif mutation == "relation":
        attributes.pop("related_object")
    elif mutation == "policy":
        altered.forbidden_actions.append("sales.research")
    else:
        altered.requested_quantity = 2
    assert reproduce_understanding(altered) is None
    assert original.target_entities[0].attributes["company_attribute_filter"]["value"] == "Pixel Ridge"


@pytest.mark.parametrize(
    "instruction",
    [
        "List all HubSpot companies and update them.",
        'List all HubSpot companies with name recorded as "Pixel Ridge" or "Copper Circuit".',
        "List all HubSpot companies and identify missing unknown data.",
    ],
)
def test_reciprocal_abstains_on_unrepresented_scope(instruction: str) -> None:
    original, _, _ = interpret_instruction_with_profile(instruction, profile=None)
    assert reproduce_understanding(original) is None
