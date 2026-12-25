"""Native regression for the observed TGSE-014D confirmation failure."""

from __future__ import annotations

import pytest

from backend.api.routes.mission_composition import _map_error
from backend.services.mission_composition.coverage import assess_coverage, crm_collection_scope_key
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.service import MissionCompositionError
from backend.services.mission_intake_quality import (
    MissionIntakeQualityDeniedError,
    validate_mission_intake_prompt,
)


@pytest.mark.parametrize(
    "instruction",
    [
        "List all HubSpot companies.",
        "Read all HubSpot companies.",
        "Show every HubSpot company.",
        "Retrieve all companies currently stored in HubSpot.",
    ],
)
def test_collection_objective_passes_native_intake(instruction: str) -> None:
    validate_mission_intake_prompt(
        objective=instruction,
        success_criteria=[{"description": "Requested CRM records are returned with source evidence"}],
        scope_limits=["All company records in hubspot only"],
        allowed_actions=["sales.research"],
    )


def test_universal_quantity_preserved_through_coverage() -> None:
    intent = interpret_instruction("List all HubSpot companies.")
    assert intent.requested_quantity is None
    assert intent.interpretation_ready
    assert crm_collection_scope_key(intent.target_entities[0]) == "hubspot:company:all"
    coverage = assess_coverage(intent)
    assert coverage.requested_quantity is None
    assert coverage.available_quantity is None
    assert coverage.scope_key == "hubspot:company:all"
    assert coverage.status == "unknown"
    assert coverage.ready
    assert not coverage.grants_execution_authority


def test_explicit_prospect_quantity_preserved() -> None:
    coverage = assess_coverage(interpret_instruction("Find five HVAC companies in Dallas."))
    assert coverage.requested_quantity == 5
    assert coverage.status == "unknown"


@pytest.mark.parametrize("instruction", ["List all companies.", "List HubSpot companies.", "List all HubSpot."])
def test_intake_does_not_exempt_unresolved_short_objectives(instruction: str) -> None:
    with pytest.raises(MissionIntakeQualityDeniedError):
        validate_mission_intake_prompt(
            objective=instruction,
            success_criteria=[{"description": "Requested CRM records are returned with source evidence"}],
        )


def test_intake_denial_diagnostics_survive_http_mapping() -> None:
    with pytest.raises(MissionIntakeQualityDeniedError) as caught:
        validate_mission_intake_prompt(
            objective="List all HubSpot companies.",
            success_criteria=[{"description": "success"}],
            allowed_actions=["whatever"],
        )
    violations = [item.model_dump(mode="json") for item in caught.value.violations]
    exc = _map_error(MissionCompositionError(code="INTAKE_QUALITY", message="Rejected", violations=violations))
    assert exc.status_code == 422
    assert exc.detail["code"] == "INTAKE_QUALITY"
    assert {v["code"] for v in exc.detail["violations"]} == {
        "success_criterion_too_vague",
        "allowed_action_placeholder",
    }
    ordinary = _map_error(MissionCompositionError(code="PROPOSAL_NOT_READY", message="Not ready"))
    assert ordinary.detail == {"code": "PROPOSAL_NOT_READY", "message": "Not ready"}
