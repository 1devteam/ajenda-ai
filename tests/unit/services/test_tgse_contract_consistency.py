"""Regression for mission-specific CRM artifact contracts."""

from backend.services.mission_composition.service import MissionCompositionService


def test_verified_crm_save_does_not_require_qualification(monkeypatch) -> None:
    from backend.services.mission_composition import service

    monkeypatch.setattr(
        service,
        "_connected_sets",
        lambda *_: (
            {"hubspot-crm"},
            {"hubspot"},
            {"hubspot": ("hubspot-crm", "api_key")},
            {"hubspot-crm": "api_key"},
        ),
    )
    record = MissionCompositionService().compose(
        tenant_id="tenant",
        instruction="Find three roofing companies in Austin and save verified results to the CRM.",
    )
    assert "qualify_prospects" not in record.intent.requested_outcomes
    assert not any(gap.field == "qualified_prospects" for gap in record.intelligence_envelope.layer_gaps)
    assert record.ready_to_start, record.intelligence_envelope.layer_gaps
    step = next(step for step in record.planned_steps if step.action_name == "gtm.crm_upsert")
    assert any(binding["output_path"] == "$.verified_prospect_candidates" for binding in step.input_bindings)
    assert "review_before_external_side_effect" in record.approval_gates


def test_credential_bound_crm_selection_matches_registry() -> None:
    from backend.services.mission_composition.capability_resolver import evaluate_action_candidate
    from backend.services.mission_composition.job_catalog import BUSINESS_JOBS_BY_KEY
    from backend.services.operating_charter import default_operating_charter
    from backend.services.tools.action_registry import get_default_action_registry
    from backend.services.tools.schemas import SideEffectClass, ToolInvocation

    selection = evaluate_action_candidate(
        job=BUSINESS_JOBS_BY_KEY["crm.pipeline_maintenance"],
        action_name="gtm.crm_upsert",
        charter=default_operating_charter(),
        connected_credential_ids={"hubspot-crm"},
        connected_integrations={"hubspot"},
        forbid_actions=set(),
    )
    assert selection.readiness == "ready"
    definition = get_default_action_registry().get("gtm.crm_upsert")
    assert definition.side_effect_for(ToolInvocation(action="gtm.crm_upsert")) == SideEffectClass.INTERNAL_WRITE
    assert (
        selection.side_effect_class
        == definition.side_effect_for(
            ToolInvocation(action="gtm.crm_upsert", credential_reference=selection.credential_reference)
        )
        == SideEffectClass.EXTERNAL_WRITE
    )
