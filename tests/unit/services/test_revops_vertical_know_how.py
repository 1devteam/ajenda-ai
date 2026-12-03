from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.services.mission_composition.contracts import CompositionProvenance
from backend.services.mission_composition.vertical_know_how import (
    REVOPS_V1_KNOW_HOW,
    REVOPS_V2_KNOW_HOW,
    REVOPS_V1_PUBLIC_VERIFICATION_KNOW_HOW,
    REVOPS_V2_PUBLIC_VERIFICATION_KNOW_HOW,
    DeliverableField,
    KnowHowBudget,
    KnowHowStage,
    VerticalKnowHowContract,
    get_vertical_know_how,
    select_vertical_know_how,
    validate_know_how_runtime_references,
)
from backend.services.tools.action_registry import ActionRegistry


def _payload() -> dict[str, object]:
    return REVOPS_V1_KNOW_HOW.model_dump(mode="python")


def test_revops_know_how_is_declarative_versioned_and_promotion_blocked() -> None:
    assert REVOPS_V1_KNOW_HOW.authority_class == "declarative"
    assert REVOPS_V1_KNOW_HOW.grants_execution_authority is False
    assert REVOPS_V1_KNOW_HOW.know_how_version == "1.0.0"
    assert REVOPS_V1_KNOW_HOW.promotion_status == "blocked_pending_owner_thresholds"
    assert REVOPS_V1_KNOW_HOW.budget is None


def test_revops_know_how_resolves_runtime_actions_and_schemas() -> None:
    validate_know_how_runtime_references(REVOPS_V1_KNOW_HOW)
    validate_know_how_runtime_references(REVOPS_V2_KNOW_HOW)


def test_revops_v2_is_linked_to_frozen_graft1st_contract_and_report() -> None:
    assert REVOPS_V2_KNOW_HOW.authority_class == "declarative"
    assert REVOPS_V2_KNOW_HOW.grants_execution_authority is False
    assert REVOPS_V2_KNOW_HOW.promotion_status == "eligible"
    assert REVOPS_V2_KNOW_HOW.graft1st_contract_package_id == "revops.gtm-crm-communications"
    assert REVOPS_V2_KNOW_HOW.graft1st_contract_package_version == "2.0.0"
    assert "synthesize_research_report" in REVOPS_V2_KNOW_HOW.supported_outcomes
    assert any(field.field_key == "research_report" for field in REVOPS_V2_KNOW_HOW.deliverable_fields)


def test_revops_know_how_fails_closed_when_runtime_action_is_unavailable() -> None:
    registry = ActionRegistry()
    registry.freeze()
    with pytest.raises(ValueError, match="unknown action"):
        validate_know_how_runtime_references(REVOPS_V1_KNOW_HOW, registry=registry)


def test_know_how_version_lookup_fails_closed() -> None:
    assert (
        get_vertical_know_how(
            know_how_id=REVOPS_V1_KNOW_HOW.know_how_id,
            know_how_version=REVOPS_V1_KNOW_HOW.know_how_version,
        )
        is REVOPS_V1_KNOW_HOW
    )
    assert (
        get_vertical_know_how(
            know_how_id=REVOPS_V2_KNOW_HOW.know_how_id,
            know_how_version=REVOPS_V2_KNOW_HOW.know_how_version,
        )
        is REVOPS_V2_KNOW_HOW
    )
    with pytest.raises(ValueError, match="unknown or unavailable"):
        get_vertical_know_how(know_how_id=REVOPS_V1_KNOW_HOW.know_how_id, know_how_version="2.0.0")


def test_composition_provenance_rejects_partial_know_how_reference() -> None:
    with pytest.raises(ValidationError, match="requires both id and version"):
        CompositionProvenance(know_how_id=REVOPS_V1_KNOW_HOW.know_how_id)


def test_know_how_selection_is_bounded_to_revops_outcomes() -> None:
    assert select_vertical_know_how(["research_prospects", "prepare_outreach"]) is REVOPS_V1_KNOW_HOW
    assert select_vertical_know_how(["research_prospects", "synthesize_research_report"]) is REVOPS_V2_KNOW_HOW
    assert select_vertical_know_how(["observe_web_page"]) is REVOPS_V2_KNOW_HOW
    assert select_vertical_know_how(["research_prospects", "observe_web_page"]) is REVOPS_V2_KNOW_HOW
    assert select_vertical_know_how(["publish_content"]) is None
    assert select_vertical_know_how(["research_prospects", "publish_content"]) is None


def test_graft1st_package_reference_must_be_complete() -> None:
    payload = REVOPS_V2_KNOW_HOW.model_dump(mode="python")
    payload["graft1st_contract_package_version"] = None
    with pytest.raises(ValidationError, match="requires both id and version"):
        VerticalKnowHowContract.model_validate(payload)


def test_eligible_know_how_requires_owner_approved_budget() -> None:
    payload = _payload()
    payload["promotion_status"] = "eligible"
    with pytest.raises(ValidationError, match="owner-approved budget"):
        VerticalKnowHowContract.model_validate(payload)

    payload["budget"] = KnowHowBudget(
        max_prospects=5,
        max_external_effects=5,
        max_wall_seconds=600,
        max_provider_calls=30,
        max_model_tokens=50_000,
        max_cost_usd=10,
    )
    assert VerticalKnowHowContract.model_validate(payload).promotion_status == "eligible"


def test_know_how_rejects_unknown_job() -> None:
    payload = _payload()
    stages = list(REVOPS_V1_KNOW_HOW.stages)
    stages[0] = stages[0].model_copy(update={"job_keys": ("research.unknown",)})
    payload["stages"] = stages
    with pytest.raises(ValidationError, match="unknown jobs"):
        VerticalKnowHowContract.model_validate(payload)


def test_know_how_rejects_cycle() -> None:
    payload = _payload()
    stages = list(REVOPS_V1_KNOW_HOW.stages)
    stages[0] = stages[0].model_copy(update={"depends_on": ("draft",)})
    payload["stages"] = stages
    with pytest.raises(ValidationError, match="cycle"):
        VerticalKnowHowContract.model_validate(payload)


def test_know_how_rejects_missing_deliverable_producer() -> None:
    payload = _payload()
    fields = list(REVOPS_V1_KNOW_HOW.deliverable_fields)
    fields.append(DeliverableField(field_key="unproduced", produced_by_jobs=("email.prepare_outreach",)))
    payload["deliverable_fields"] = fields
    with pytest.raises(ValidationError, match="no declared producer"):
        VerticalKnowHowContract.model_validate(payload)


def test_external_effect_stage_requires_review_boundary() -> None:
    payload = _payload()
    stages = [
        stage.model_copy(update={"review_boundary": "none"}) if stage.stage_key == "delivery" else stage
        for stage in REVOPS_V1_KNOW_HOW.stages
    ]
    payload["stages"] = stages
    contract = VerticalKnowHowContract.model_validate(payload)
    with pytest.raises(ValueError, match="lacks review boundary"):
        validate_know_how_runtime_references(contract)


def test_know_how_rejects_duplicate_job_ownership() -> None:
    payload = _payload()
    stages = list(REVOPS_V1_KNOW_HOW.stages)
    stages.append(KnowHowStage(stage_key="duplicate", job_keys=("email.prepare_outreach",), depends_on=("draft",)))
    payload["stages"] = stages
    with pytest.raises(ValidationError, match="exactly one stage"):
        VerticalKnowHowContract.model_validate(payload)


def test_public_identity_know_how_is_new_revision_and_legacy_contract_is_unchanged() -> None:
    old_v1_jobs = {
        key for stage in REVOPS_V1_KNOW_HOW.stages for key in stage.job_keys
    }
    old_v2_jobs = {
        key for stage in REVOPS_V2_KNOW_HOW.stages for key in stage.job_keys
    }
    assert "research.verify_public_candidates" not in old_v1_jobs
    assert "research.verify_public_candidates" not in old_v2_jobs
    assert REVOPS_V1_KNOW_HOW.know_how_version == "1.0.0"
    assert REVOPS_V2_KNOW_HOW.know_how_version == "2.0.0"
    for new, old_version in (
        (REVOPS_V1_PUBLIC_VERIFICATION_KNOW_HOW, "1.1.0"),
        (REVOPS_V2_PUBLIC_VERIFICATION_KNOW_HOW, "2.1.0"),
    ):
        assert new.know_how_version == old_version
        assert new.authority_class == "declarative"
        assert new.grants_execution_authority is False
        assert "research.verify_public_candidates" in {
            key for stage in new.stages for key in stage.job_keys
        }
        assert any(
            field.field_key == "verified_prospect_candidates"
            and field.produced_by_jobs == ("research.verify_public_candidates",)
            for field in new.deliverable_fields
        )
        assert get_vertical_know_how(
            know_how_id=new.know_how_id, know_how_version=new.know_how_version
        ) is new
        validate_know_how_runtime_references(new)


def test_public_source_chooses_new_revision_but_internal_source_preserves_legacy() -> None:
    outcomes = ["research_prospects", "synthesize_research_report"]
    assert select_vertical_know_how(
        outcomes, context_requirements=["local_fixture_only"]
    ) is REVOPS_V2_PUBLIC_VERIFICATION_KNOW_HOW
    assert select_vertical_know_how(
        outcomes, context_requirements=[]
    ) is REVOPS_V2_PUBLIC_VERIFICATION_KNOW_HOW
    assert select_vertical_know_how(
        outcomes, context_requirements=["internal_crm_source"]
    ) is REVOPS_V2_KNOW_HOW
    assert select_vertical_know_how(
        outcomes, context_requirements=["hubspot_source"]
    ) is REVOPS_V2_KNOW_HOW
    assert select_vertical_know_how(outcomes) is REVOPS_V2_KNOW_HOW
