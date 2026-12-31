from backend.services.mission_composition.interpretation import feedback_loop
from backend.services.mission_composition.interpretation.entrypoint import (
    interpret_instruction_with_profile,
    reciprocal_material,
)


def test_scoped_source_remains_material_but_local_telemetry_does_not():
    instruction = "Review two existing HubSpot CRM companies and identify missing website. Review five existing HubSpot CRM companies and identify missing phone."
    original, _, _ = interpret_instruction_with_profile(instruction, profile=None)
    assert original.objective_scope_status == "complete"
    assert [scope.intent.requested_quantity for scope in original.objective_scopes] == [2, 5]
    modified = original.model_copy(deep=True)
    modified.objective_scopes[0].intent.components_active = ["telemetry"]
    assert reciprocal_material(modified) == reciprocal_material(original)
    assert feedback_loop._material_intent_signature(modified) == feedback_loop._material_intent_signature(original)
    modified.objective_scopes[0].intent.requested_quantity = 9
    assert reciprocal_material(modified) != reciprocal_material(original)
    assert feedback_loop._source_contract_changed(original, modified)
