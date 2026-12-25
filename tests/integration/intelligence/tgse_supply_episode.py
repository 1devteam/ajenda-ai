"""Simulation-only variation of native canonical episode builder.
All changes are fixture inputs; runtime actions and owners are unchanged."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from backend.domain.mission import Mission
from backend.repositories.tenant_internal_record_repository import TenantInternalRecordRepository
from backend.services.ontology.decision_feedback import DecisionLearningSignal
from tests.integration.intelligence.canonical_decision_runtime import (
    EXECUTION_ACTION,
    MATERIALIZATION_ACTION,
    CanonicalDecisionEpisode,
    execute_canonical_action,
    observe_fixture_measurement,
    seed_execution_authority,
)


def materialize_supply_episode(
    *,
    factory: Any,
    queue_adapter: Any,
    tenant_id: str,
    index: int,
    objective_key: str,
    observed_value: float,
) -> CanonicalDecisionEpisode:
    """Produce observation, Decision, execution, Outcome, and learning evidence canonically."""

    mission_id = uuid.uuid4()
    subject_id = f"opp-history-{index}"
    subject_ref = {"object_type": "opportunity", "object_id": subject_id}
    goal_id = f"goal-{objective_key}"
    with factory() as setup:
        setup.add(Mission(id=mission_id, tenant_id=tenant_id, objective=f"Canonical episode {index}"))
        setup.flush()
        TenantInternalRecordRepository(setup).write_record(
            tenant_id=tenant_id,
            record_type="opportunity",
            record_id=subject_id,
            data={"name": f"Qualified opportunity {index}", "qualified": True},
        )
        setup.commit()

    supporting = execute_canonical_action(
        factory=factory,
        queue_adapter=queue_adapter,
        tenant_id=tenant_id,
        mission_id=mission_id,
        action="record.read",
        action_input={"record_type": "opportunity", "record_id": subject_id},
        worker_label=f"source-{index}",
    )
    supporting_lineage = supporting.provenance_metadata["evidence_lineage"]
    recommendation_input: dict[str, object] = {
        "goal": objective_key.replace("_", " ").title(),
        "goal_ref": {
            "goal_id": goal_id,
            "objective_key": objective_key,
            "name": objective_key.replace("_", " ").title(),
            "subject_refs": [subject_ref],
        },
        "subject_refs": [subject_ref],
        "options": [
            {
                "option_id": "followup",
                "label": "Recommend sales follow-up",
                "intervention_key": EXECUTION_ACTION,
            },
            {"option_id": "research", "label": "Research more", "intervention_key": "record.search"},
        ],
        "criteria": [{"criterion_id": "fulfillment_accuracy", "label": "Fulfillment accuracy", "required": False}],
        "evidence": [
            {
                "evidence_id": str(supporting.id),
                "claim": "Observed eligible fulfillment opportunity supports follow-up",
                "status": "known",
                "confidence": 0.9,
                "supports_option_ids": ["followup"],
                "supports_criterion_ids": ["fulfillment_accuracy"],
                "lineage": supporting_lineage,
            }
        ],
    }
    recommendation = execute_canonical_action(
        factory=factory,
        queue_adapter=queue_adapter,
        tenant_id=tenant_id,
        mission_id=mission_id,
        action="decision.recommend_next_action",
        action_input=recommendation_input,
        worker_label=f"decision-{index}",
    )
    execution_authority = seed_execution_authority(factory=factory, tenant_id=tenant_id)
    execution = execute_canonical_action(
        factory=factory,
        queue_adapter=queue_adapter,
        tenant_id=tenant_id,
        mission_id=mission_id,
        action=EXECUTION_ACTION,
        action_input={
            "record_type": "activity",
            "record_id": f"decision-execution-{index}",
            "data": {"status": "completed", "subject_id": subject_id},
        },
        worker_label=f"execution-{index}",
        runtime_authority_metadata=execution_authority,
    )
    executed_at = datetime.fromisoformat(str(execution.structured_payload["executed_at"]))
    observed_at, observation = observe_fixture_measurement(
        factory=factory,
        queue_adapter=queue_adapter,
        tenant_id=tenant_id,
        mission_id=mission_id,
        subject_id=subject_id,
        metric="fulfillment_accuracy",
        value=observed_value,
        label=str(index),
    )
    outcome = execute_canonical_action(
        factory=factory,
        queue_adapter=queue_adapter,
        tenant_id=tenant_id,
        mission_id=mission_id,
        action="analysis.evaluate_outcome",
        action_input={
            "goal": {
                "goal_id": goal_id,
                "objective_key": objective_key,
                "name": objective_key.replace("_", " ").title(),
                "subject_refs": [subject_ref],
            },
            "subject_refs": [subject_ref],
            "baseline_kpis": [
                {
                    "kpi_id": "fulfillment_accuracy",
                    "goal_id": goal_id,
                    "name": "Fulfillment accuracy",
                    "metric": "fulfillment_accuracy",
                    "current_value": 0.5,
                    "target_value": 1.0,
                }
            ],
            "observed_kpis": [
                {
                    "kpi_id": "fulfillment_accuracy",
                    "goal_id": goal_id,
                    "name": "Fulfillment accuracy",
                    "metric": "fulfillment_accuracy",
                    "current_value": observed_value,
                    "target_value": 1.0,
                }
            ],
            "source_observed_at": observed_at.isoformat(),
            "evidence_ids": [str(execution.id), str(observation.id)],
            "attribution_evidence": {
                "executed_at": executed_at.isoformat(),
                "execution_evidence_ids": [str(execution.id)],
                "expected_change_dimensions": ["fulfillment_accuracy"],
                "observed_change_dimensions": ["fulfillment_accuracy"],
                "confidence": 0.9,
            },
        },
        worker_label=f"outcome-{index}",
    )
    materialized = execute_canonical_action(
        factory=factory,
        queue_adapter=queue_adapter,
        tenant_id=tenant_id,
        mission_id=mission_id,
        action=MATERIALIZATION_ACTION,
        action_input={
            "recommendation_evidence_id": str(recommendation.id),
            "outcome_evaluation_evidence_id": str(outcome.id),
            "execution_evidence_ids": [str(execution.id)],
        },
        worker_label=f"materialization-{index}",
    )
    signal = DecisionLearningSignal.model_validate(materialized.structured_payload)
    assert signal.episode_reference is not None
    assert recommendation.execution_task_id is not None
    return CanonicalDecisionEpisode(
        mission_id=mission_id,
        supporting_evidence_id=supporting.id,
        recommendation_evidence_id=recommendation.id,
        outcome_evidence_id=outcome.id,
        execution_evidence_id=execution.id,
        learning_signal_evidence_id=materialized.id,
        recommendation_task_id=recommendation.execution_task_id,
        learning_signal=signal,
    )
