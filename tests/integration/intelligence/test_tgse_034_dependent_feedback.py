"""New operational goal, canonical learned recommendation, execution and feedback.

All inputs are synthetic; source records are not claims about real business outcomes.
"""

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from backend.domain.evidence import EvidenceRecord
from backend.domain.execution_task import ExecutionTask
from backend.domain.mission import Mission
from backend.domain.tenant import Tenant
from backend.repositories.tenant_internal_record_repository import TenantInternalRecordRepository
from backend.services.tools.action_registry import get_default_action_registry
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation
from tests.integration.intelligence.canonical_decision_runtime import (
    EXECUTION_ACTION,
    MATERIALIZATION_ACTION,
    execute_canonical_action,
    seed_execution_authority,
)
from tests.integration.intelligence.tgse_supply_episode import materialize_supply_episode


def test_feedback_from_actual_retained_recommendation(pg_engine, queue_adapter, redis_client, tmp_path):
    factory = sessionmaker(bind=pg_engine, expire_on_commit=False)
    tenant = str(uuid.uuid4())
    foreign = str(uuid.uuid4())
    goal_key = "improve_fulfillment_accuracy"
    goal_id = f"goal-{goal_key}"
    metric = "fulfillment_accuracy"
    with factory() as setup:
        setup.add(
            Tenant(id=uuid.UUID(tenant), name="Fulfillment fixture", slug=f"fulfillment-{tenant[:8]}", plan="free")
        )
        setup.add(
            Tenant(
                id=uuid.UUID(foreign), name="Foreign measurement fixture", slug=f"foreign-{foreign[:8]}", plan="free"
            )
        )
        setup.commit()
    reg = get_default_action_registry(rebuild=True)
    stages = []
    receipt = Path(os.environ.get("TGSE_FEEDBACK_EVIDENCE", str(tmp_path / "dependent-feedback.json")))

    def invoke(action, data):
        return reg.invoke(
            ToolInvocation(action=action, input=data),
            ActionRuntimeContext(
                tenant_id=tenant,
                task_id=uuid.uuid4(),
                worker_id="tgse-feedback",
                lease_id="tgse-feedback",
                session_factory=factory,
            ),
        ).output

    def capture(stage, new=None):
        consolidated = invoke("knowledge.consolidate_learning_history", {})
        row = {"stage": stage, "new": new, "consolidated": consolidated}
        stages.append(row)
        receipt.write_text(json.dumps(stages, indent=2, default=str))
        return row

    capture("cold")
    for idx, val in ((1, 0.92), (2, 0.97), (3, 1.0)):
        episode = materialize_supply_episode(
            factory=factory,
            queue_adapter=queue_adapter,
            tenant_id=tenant,
            index=idx,
            objective_key=goal_key,
            observed_value=val,
        )
        capture(
            f"seed_{idx}",
            {"id": str(episode.learning_signal_evidence_id), "signal": episode.learning_signal.model_dump(mode="json")},
        )
    candidates = stages[-1]["consolidated"]["qualifications"]
    prop = next(q["qualification"]["proposition"] for q in candidates if q["qualification"].get("proposition"))
    state_before = invoke("knowledge.resolve_current_state", {"proposition_key": prop["proposition_key"]})
    assert state_before["lifecycle_status"] == "active"
    keys = {
        "repeated counterexamples under comparable conditions": "learning:repeated_comparable_counterexamples",
        "evidence that attribution was mis-specified": "learning:attribution_misspecified",
        "material change in decision algorithm or criteria weights": "learning:decision_algorithm_or_weights_changed",
    }

    def feedback(index, observed_value, *, rejection=None):
        missing_observation = rejection == "missing"
        mission = uuid.uuid4()
        subject = f"fulfillment-opportunity-{index}"
        refs = [{"object_type": "opportunity", "object_id": subject}]
        now = datetime.now(UTC).isoformat()
        conditions = [
            {
                "condition_key": keys.get(key, key),
                "state": state,
                "subject_refs": refs,
                "observed_at": now,
                "verification_basis": "source_supplied_under_contract",
            }
            for state, values in (("active", prop["scope_conditions"]), ("inactive", prop["invalidation_conditions"]))
            for key in values
        ]
        goal = {
            "goal_id": goal_id,
            "objective_key": goal_key,
            "name": "Improve fulfillment accuracy",
            "subject_refs": refs,
        }
        with factory() as setup:
            setup.add(Mission(id=mission, tenant_id=tenant, objective=f"Fulfillment accuracy follow-up {index}"))
            setup.flush()
            TenantInternalRecordRepository(setup).write_record(
                tenant_id=tenant,
                record_type="opportunity",
                record_id=subject,
                data={"condition_observations": conditions},
            )
            setup.commit()

        def run(action, data, **kwargs):
            return execute_canonical_action(
                factory=factory,
                queue_adapter=queue_adapter,
                tenant_id=tenant,
                mission_id=mission,
                action=action,
                action_input=data,
                worker_label=f"tgse-{index}",
                **kwargs,
            )

        source = run("record.read", {"record_type": "opportunity", "record_id": subject})
        options = [
            {"option_id": "followup", "label": "Recommend fulfillment follow-up", "intervention_key": EXECUTION_ACTION},
            {"option_id": "research", "label": "Research more", "intervention_key": "record.search"},
        ]
        criteria = [{"criterion_id": metric, "label": "Fulfillment accuracy", "weight": 1.0, "required": False}]
        query = {
            "subject_semantic_signatures": [{"object_type": "opportunity"}],
            "goal_semantic_signature": {"objective_key": goal_key},
        }
        rec = run(
            "knowledge.inform_decision",
            {
                "decision_id": f"holdout-{index}",
                "decision": {
                    "goal": "Improve fulfillment accuracy",
                    "goal_ref": goal,
                    "subject_refs": refs,
                    "options": options,
                    "criteria": criteria,
                },
                "options": options,
                "criteria": [{**criteria[0], "objective_key": goal_key}],
                "query": query,
                "applicability_context": {
                    "subject_refs": refs,
                    **query,
                    "condition_assertions": [],
                    "evaluated_at": datetime.now(UTC).isoformat(),
                },
                "condition_source_evidence_ids": [str(source.id)],
            },
        )
        snapshot = {
            "mission_id": str(mission),
            "decision": rec.structured_payload,
            "recommendation_evidence_id": str(rec.id),
            "condition_source_evidence_id": str(source.id),
            "conditions": conditions,
            "observed_fixture_value": observed_value,
        }
        # Save immediately, even if recurrence unexpectedly changes recommendation.
        stages.append({"stage": f"recommendation_{index}", "new": snapshot})
        receipt.write_text(json.dumps(stages, indent=2, default=str))
        assert rec.structured_payload["decision_result"]["recommendation"] == "followup"
        execution = run(
            EXECUTION_ACTION,
            {
                "record_type": "activity",
                "record_id": f"fulfillment-action-{index}",
                "data": {"status": "completed", "subject_id": subject},
            },
            runtime_authority_metadata=seed_execution_authority(factory=factory, tenant_id=tenant),
        )
        executed_at = datetime.fromisoformat(execution.structured_payload["executed_at"])
        # Observe a separately seeded measurement AFTER the execution.
        observation_time = datetime.now(UTC)
        if not missing_observation:
            observation_tenant = foreign if rejection == "foreign" else tenant
            observation_mission = uuid.uuid4() if rejection in {"foreign", "other_mission"} else mission
            with factory() as setup:
                if observation_mission != mission:
                    setup.add(
                        Mission(
                            id=observation_mission, tenant_id=observation_tenant, objective="Other measurement mission"
                        )
                    )
                    setup.flush()
                TenantInternalRecordRepository(setup).write_record(
                    tenant_id=observation_tenant,
                    record_type="document",
                    record_id=f"fulfillment-measurement-{index}",
                    data={
                        "subject_type": "opportunity",
                        "subject_id": "unrelated-subject" if rejection == "subject" else subject,
                        "metric": metric,
                        "observed_value": observed_value + 0.1 if rejection == "value" else observed_value,
                        "observed_at": observation_time.isoformat(),
                    },
                )
                setup.commit()
            observation = execute_canonical_action(
                factory=factory,
                queue_adapter=queue_adapter,
                tenant_id=observation_tenant,
                mission_id=observation_mission,
                action="record.read",
                action_input={"record_type": "document", "record_id": f"fulfillment-measurement-{index}"},
                worker_label=f"separate-measurement-{index}",
            )
            observation_id = str(observation.id)
            observation_payload = observation.structured_payload
        else:
            # Adversarial control: deliberately provide a nonexistent evidence ID.
            observation_id = str(uuid.uuid4())
            observation_payload = None
            with factory() as verify:
                assert verify.get(EvidenceRecord, uuid.UUID(observation_id)) is None
        kpi = {
            "kpi_id": metric,
            "goal_id": goal_id,
            "name": "Fulfillment accuracy",
            "metric": metric,
            "target_value": 1.0,
        }
        outcome = run(
            "analysis.evaluate_outcome",
            {
                "goal": goal,
                "subject_refs": refs,
                "baseline_kpis": [{**kpi, "current_value": 0.5}],
                "observed_kpis": [{**kpi, "current_value": observed_value}],
                "source_observed_at": observation_time.isoformat(),
                "evidence_ids": [str(execution.id), observation_id],
                "attribution_evidence": {
                    "executed_at": executed_at.isoformat(),
                    "execution_evidence_ids": [str(execution.id)],
                    "expected_change_dimensions": [metric],
                    "observed_change_dimensions": [metric],
                    "confidence": 0.9,
                },
            },
        )
        materialization_input = {
            "recommendation_evidence_id": str(rec.id),
            "outcome_evaluation_evidence_id": str(outcome.id),
            "execution_evidence_ids": [str(execution.id)],
        }
        if rejection:
            try:
                run(MATERIALIZATION_ACTION, materialization_input)
            except AssertionError:
                with factory() as verify:
                    task = next(
                        t
                        for t in verify.scalars(select(ExecutionTask).where(ExecutionTask.mission_id == mission))
                        if t.metadata_json.get("tool_invocation", {}).get("action") == MATERIALIZATION_ACTION
                    )
                    assert task.status == "failed"
                    reason = task.metadata_json["failure"]["message"]
                    expected_reason = {
                        "missing": "outcome observation artifact is inaccessible",
                        "foreign": "outcome observation artifact is inaccessible",
                        "other_mission": "outcome observation mission provenance disagrees",
                        "value": "outcome observation contradicts subject or measured value",
                        "subject": "outcome observation contradicts subject or measured value",
                    }[rejection]
                    assert expected_reason in reason
                    evidence = list(
                        verify.scalars(select(EvidenceRecord).where(EvidenceRecord.execution_task_id == task.id))
                    )
                    assert evidence and all(
                        e.provenance_metadata.get("evidence_role") != "decision_learning_signal" for e in evidence
                    )
                capture(
                    f"rejected_{index}",
                    {
                        "reason": reason,
                        "observation_evidence_id": observation_id,
                        "control": rejection,
                        "mission_id": str(mission),
                        "no_signal": True,
                    },
                )
                return None
            raise AssertionError("invalid outcome measurement was accepted")
        signal = run(MATERIALIZATION_ACTION, materialization_input)
        result = {
            **snapshot,
            "execution_evidence_id": str(execution.id),
            "observation_evidence_id": observation_id,
            "observation": observation_payload,
            "missing_observation_control": missing_observation,
            "missing_record_verified": missing_observation,
            "outcome_evidence_id": str(outcome.id),
            "outcome": outcome.structured_payload,
            "signal_evidence_id": str(signal.id),
            "signal": signal.structured_payload,
        }
        capture(f"feedback_{index}", result)
        return result

    first = feedback(4, 1.0)
    feedback(6, 1.0, rejection="missing")
    feedback(7, 1.0, rejection="value")
    feedback(8, 1.0, rejection="foreign")
    feedback(9, 1.0, rejection="other_mission")
    feedback(10, 1.0, rejection="subject")
    # Distinct genuine negative after the adversarial controls: shared recommendation
    # ancestry must not erase the newly observed counterexample.
    second = feedback(5, 0.15)
    end = stages[-1]["consolidated"]
    replay = invoke("knowledge.consolidate_learning_history", {})
    stages.append({"stage": "replay", "consolidated": replay})
    receipt.write_text(json.dumps(stages, indent=2, default=str))
    assert first["signal"]["episode_reference"] and second["signal"]["episode_reference"]
    assert (
        first["signal"]["outcome_observation_lineages"][0]["artifact_evidence_id"] == first["observation_evidence_id"]
    )
    assert (
        second["signal"]["outcome_observation_lineages"][0]["artifact_evidence_id"] == second["observation_evidence_id"]
    )
    assert len(end["authoritative_episode_ids"]) == 5
    assert end["authoritative_episode_ids"] == replay["authoritative_episode_ids"]
    assert all(q["ledger_write"]["status"] == "already_recorded" for q in replay["qualifications"])
    summary = end["qualifications"][0]["qualification"]["evidence_summary"]
    assert summary["independent_support_count"] == 4
    assert summary["strong_independent_contradiction_count"] == 1
    assert summary["ambiguous_unit_count"] == 0
    state = invoke("knowledge.resolve_current_state", {"proposition_key": prop["proposition_key"]})
    assert state["lifecycle_status"] == "contested"
