"""TGSE-015B: source-grounded relationships, existing plan/acceptance contracts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.services.mission_acceptance import (
    evaluate_mission_acceptance,
    validate_verified_fallback,
    verified_fallback_evidence,
)
from backend.services.mission_composition.acceptance_contract import build_mission_acceptance_contract
from backend.services.mission_composition.artifact_schemas import ARTIFACT_SCHEMAS_BY_KEY, validate_artifact_payload
from backend.services.mission_composition.contracts import MissionIntent
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.entrypoint import (
    interpret_instruction_with_profile,
    reciprocal_material,
    reproduce_understanding,
)
from backend.services.mission_composition.interpretation.lexical import conditional_predicate_evidence
from backend.services.mission_composition.service import MissionCompositionService

BASE = "Find three HVAC companies in Dallas."
FALLBACK = BASE + " If fewer than three companies can be verified, report only those verified."


@pytest.mark.parametrize(
    "industry,city,n", [("HVAC", "Dallas", 3), ("roofing", "Austin", 5), ("plumbing", "Houston", 2)]
)
def test_reusable_population_and_reciprocal(industry: str, city: str, n: int) -> None:
    instruction = (
        f"Find {n} {industry} companies in {city}. If fewer than {n} can be verified, return only those verified."
    )
    intent, _, _ = interpret_instruction_with_profile(instruction, profile=None)
    assert intent.verified_result_target == n
    assert intent.requested_quantity == n
    assert intent.deliverable_request is None
    rendered = reproduce_understanding(intent)
    assert rendered and rendered != instruction
    replay, _, _ = interpret_instruction_with_profile(rendered, profile=None)
    assert reciprocal_material(intent) == reciprocal_material(replay)


@pytest.mark.parametrize(
    "text",
    [
        BASE + " If fewer than two can be verified, report only those verified.",
        BASE + " If at least three can be verified, report only those verified.",
        BASE + " If fewer than three can be verified, return those verified contacts.",
        "Find 3 HVAC companies in Dallas and 3 roofing companies in Austin. If fewer than 3 can be verified, report only those verified.",
        "Find 3 HVAC companies in Dallas excluding residential businesses. If fewer than 3 can be verified, return only those verified.",
        BASE + " If approved, send messages.",
    ],
)
def test_unsupported_condition_no_terminal_binding(text: str) -> None:
    assert interpret_instruction(text).verified_result_target is None


def test_source_identity_and_historical_attribution() -> None:
    intent = interpret_instruction(FALLBACK)
    assert intent.interpreter_version == "50"
    data = intent.model_dump(mode="python")
    predicate = next(
        e for e in data["interpretation_evidence"] if e["field_path"] == "conditional_relations.0.threshold"
    )
    predicate["normalized_value"] = "2"
    with pytest.raises(ValueError):
        MissionIntent.model_validate(data)


def test_unrelated_work_retained_without_admission() -> None:
    record = MissionCompositionService().compose(
        tenant_id="tgse-condition", instruction=BASE + " If approved, send messages."
    )
    assert not record.ready_to_start
    assert any(step.action_name == "web.research" for step in record.planned_steps)
    assert all(step.compile_gap for step in record.planned_steps)
    assert not record.task_graph_preview.get("nodes")


def test_native_composition_binds_verifier_and_dependency() -> None:
    record = MissionCompositionService().compose(
        tenant_id="tgse-condition", instruction=FALLBACK + " Do not send messages or qualify prospects."
    )
    assert record.ready_to_start
    assert record.intent.verified_result_target == 3
    assert {s.action_name for s in record.planned_steps} == {"web.research", "research.verify_public_candidates"}
    verifier = next(s for s in record.planned_steps if s.action_name == "research.verify_public_candidates")
    assert verifier.tool_input["requested_quantity"] == 3
    assert verifier.tool_input["minimum_verified_quantity"] == 0
    assert verifier.depends_on and verifier.input_bindings
    assert len(record.task_graph_preview["nodes"]) == 2
    assert "sales.qualify" in record.forbidden_actions
    assert "gtm.email_send" in record.forbidden_actions


def test_distinct_conditions_have_distinct_source_identity() -> None:
    values = conditional_predicate_evidence(
        BASE + " If fewer than three can be verified, report only those verified. If approved, send messages."
    )
    assert values["conditional_relations.0.predicate_kind"][0] == "quantity"
    assert values["conditional_relations.1.predicate_kind"][0] == "operation"


def _task(n: int, *, minimum: int = 0, valid_empty: bool = True) -> SimpleNamespace:
    rows = [
        {
            "company": f"Company {j}",
            "website": f"https://company{j}.example",
            "identity_status": "verified",
            "real": True,
            "identity_evidence_urls": [f"https://company{j}.example"],
        }
        for j in range(n)
    ]
    output = {
        "verified_prospect_candidates": rows,
        "observed_count": n,
        "requested_quantity": 3,
        "minimum_verified_quantity": minimum,
        "accept_met": n >= minimum,
        "pages": [{"url": row["website"], "real": True} for row in rows],
        "valid_empty_result": {
            "classification": "valid_empty",
            "reason": "completed scan had no matches",
            "source_action": "web.research",
            "source_task_id": "discovery",
        }
        if valid_empty and n == 0
        else None,
    }
    return SimpleNamespace(
        status="completed",
        metadata_json={
            "tool_invocation": {
                "action": "research.verify_public_candidates",
                "input": {"requested_quantity": 3, "minimum_verified_quantity": minimum, "collect_contacts": False},
            },
            "handler_result": {"output": output},
        },
    )


@pytest.mark.parametrize(
    "n,strict,fallback", [(0, False, True), (1, False, True), (2, False, True), (3, True, True), (5, True, False)]
)
def test_acceptance_counts(n: int, strict: bool, fallback: bool) -> None:
    normal_contract = build_mission_acceptance_contract(interpret_instruction(BASE), score_threshold_10=7)
    fallback_contract = build_mission_acceptance_contract(interpret_instruction(FALLBACK), score_threshold_10=7)
    assert normal_contract["candidate_min"] == 3 and "verified_candidate_target" not in normal_contract
    assert fallback_contract["candidate_min"] == 0 and fallback_contract["verified_candidate_target"] == 3
    assert evaluate_mission_acceptance(tasks=[_task(n, minimum=3)], contract=normal_contract)[0] is strict
    assert evaluate_mission_acceptance(tasks=[_task(n)], contract=fallback_contract)[0] is fallback


def test_empty_and_unverified_fail_closed() -> None:
    contract = build_mission_acceptance_contract(interpret_instruction(FALLBACK), score_threshold_10=7)
    assert not evaluate_mission_acceptance(tasks=[], contract=contract)[0]
    task = _task(0, valid_empty=False)
    assert not evaluate_mission_acceptance(tasks=[task], contract=contract)[0]
    task = _task(0)
    task.metadata_json["handler_result"]["output"]["valid_empty_result"]["evidence_coverage"] = "incomplete"
    assert not evaluate_mission_acceptance(tasks=[task], contract=contract)[0]
    task = _task(1)
    output = task.metadata_json["handler_result"]["output"]
    output["verified_prospect_candidates"][0]["real"] = False
    assert validate_verified_fallback(
        output["verified_prospect_candidates"], verified_fallback_evidence(task.metadata_json, output)
    )


def test_empty_artifact_uses_existing_schema() -> None:
    task = _task(0)
    output = task.metadata_json["handler_result"]["output"]
    schema = ARTIFACT_SCHEMAS_BY_KEY["verified_prospect_candidates"]
    assert validate_artifact_payload(schema, [])
    assert not validate_artifact_payload(
        schema, [], verified_result_evidence=verified_fallback_evidence(task.metadata_json, output)
    )
