"""Run independent queue/lease/dispatcher experiences against a single tenant history."""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from backend.domain.mission import Mission
from backend.domain.tenant import Tenant
from backend.repositories.tenant_internal_record_repository import TenantInternalRecordRepository
from backend.services.tools.action_registry import get_default_action_registry
from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation
from tests.integration.intelligence.canonical_decision_runtime import execute_canonical_action
from tests.integration.intelligence.test_durable_experience_consolidation_real import _ledger_counts
from tests.integration.intelligence.tgse_varied_episode import materialize_varied_episode


def test_actual_learned_proposition_decision_transfer(pg_engine, queue_adapter, redis_client, tmp_path):
    factory = sessionmaker(bind=pg_engine, expire_on_commit=False)
    tenant, foreign = str(uuid.uuid4()), str(uuid.uuid4())
    with factory() as session:
        for tid in (tenant, foreign):
            session.add(Tenant(id=uuid.UUID(tid), name=f"TGSE {tid[:8]}", slug=f"tgse-{tid[:8]}", plan="free"))
        session.commit()
    reg = get_default_action_registry(rebuild=True)
    stages = []
    receipt = Path(os.environ.get("TGSE_EXPERIENCE_EVIDENCE", str(tmp_path / "outcome-progression.json")))
    ids = {}
    propositions = {}

    def invoke(action, input, tid=tenant):
        return reg.invoke(
            ToolInvocation(action=action, input=input),
            ActionRuntimeContext(
                tenant_id=tid, task_id=uuid.uuid4(), worker_id="tgse-032", lease_id="tgse-032", session_factory=factory
            ),
        ).output

    def retrieve(key, tid=tenant):
        return invoke(
            "knowledge.retrieve_current",
            {
                "query": {
                    "subject_semantic_signatures": [{"object_type": "opportunity"}],
                    "goal_semantic_signature": {"objective_key": key},
                }
            },
            tid,
        )

    # Use the real retained proposition without replacing its scope or evidence.
    # Source conditions are explicitly simulated, never claims about production.
    def decision_transfer(stage, proposition, key="increase_conversion", *, condition_mode="complete"):
        mid = uuid.uuid4()
        subject = f"holdout-{stage}-{key}"
        now = datetime.now(UTC).isoformat()
        refs = [{"object_type": "opportunity", "object_id": subject}]
        conditions = []
        if proposition:
            expected_keys = {
                "repeated counterexamples under comparable conditions": "learning:repeated_comparable_counterexamples",
                "evidence that attribution was mis-specified": "learning:attribution_misspecified",
                "material change in decision algorithm or criteria weights": "learning:decision_algorithm_or_weights_changed",
            }
            conditions = [
                {
                    "condition_key": expected_keys.get(condition, condition),
                    "state": state,
                    "subject_refs": refs,
                    "observed_at": now,
                    "verification_basis": "source_supplied_under_contract",
                }
                for state, keys in (
                    ("active", proposition["scope_conditions"]),
                    ("inactive", proposition["invalidation_conditions"]),
                )
                for condition in keys
            ]
        if condition_mode == "active_invalidation":
            for condition in conditions:
                if condition["condition_key"] == "learning:attribution_misspecified":
                    condition["state"] = "active"
        elif condition_mode == "missing_fidelity":
            conditions = [row for row in conditions if not row["condition_key"].startswith("fidelity=")]
        with factory() as session:
            session.add(Mission(id=mid, tenant_id=tenant, objective=f"TGSE held-out decision {stage}"))
            session.flush()
            TenantInternalRecordRepository(session).write_record(
                tenant_id=tenant,
                record_type="opportunity",
                record_id=subject,
                data={"condition_observations": conditions},
            )
            session.commit()
        source = execute_canonical_action(
            factory=factory,
            queue_adapter=queue_adapter,
            tenant_id=tenant,
            mission_id=mid,
            action="record.read",
            action_input={"record_type": "opportunity", "record_id": subject},
            worker_label="tgse-transfer-source",
        )
        options = [
            {"option_id": "followup", "label": "Recommend follow-up", "intervention_key": "record.write"},
            {"option_id": "research", "label": "Research more", "intervention_key": "record.search"},
        ]
        criteria = [{"criterion_id": "conversion", "label": "Conversion", "weight": 1.0, "required": False}]
        query = {
            "subject_semantic_signatures": [{"object_type": "opportunity"}],
            "goal_semantic_signature": {"objective_key": key},
        }
        data = {
            "decision_id": f"heldout-{stage}-{key}",
            "decision": {"goal": key.replace("_", " "), "options": options, "criteria": criteria},
            "options": options,
            "criteria": [{**criteria[0], "objective_key": key}],
            "query": query,
            "applicability_context": {
                "subject_refs": refs,
                **query,
                "condition_assertions": [],
                "evaluated_at": datetime.now(UTC).isoformat(),
            },
        }
        # The context-free control checks that knowledge retrieval alone is not
        # enough to change an unbounded decision. Both use real dispatcher.
        context_free = execute_canonical_action(
            factory=factory,
            queue_adapter=queue_adapter,
            tenant_id=tenant,
            mission_id=mid,
            action="knowledge.inform_decision",
            action_input=data,
            worker_label="tgse-transfer-no-context",
        )
        informed = execute_canonical_action(
            factory=factory,
            queue_adapter=queue_adapter,
            tenant_id=tenant,
            mission_id=mid,
            action="knowledge.inform_decision",
            action_input={**data, "condition_source_evidence_ids": [str(source.id)]},
            worker_label="tgse-transfer-informed",
        )
        return {
            "source_evidence_id": str(source.id),
            "mission_id": str(mid),
            "conditions": conditions,
            "context_free": context_free.structured_payload,
            "informed": informed.structured_payload,
        }

    def capture(stage, new):
        out = invoke("knowledge.consolidate_learning_history", {})
        for q in out["qualifications"]:
            qualification = q["qualification"]
            if qualification.get("proposition"):
                prop = qualification["proposition"]
                ids[prop["objective_key"]] = prop["proposition_key"]
                propositions[prop["objective_key"]] = prop
        states = {k: invoke("knowledge.resolve_current_state", {"proposition_key": v}) for k, v in ids.items()}
        replays = invoke("knowledge.consolidate_learning_history", {})
        contexts = {k: retrieve(k) for k in ("increase_conversion", "improve_retention")}
        result = {
            "stage": stage,
            "new_episode": new,
            "consolidation": out,
            "states": states,
            "replay": replays,
            "retrieval": contexts,
            "ledger_counts": _ledger_counts(factory, tenant),
            "foreign_retrieval": retrieve("increase_conversion", foreign),
        }
        if stage in ("cold", "episode_3", "episode_7", "episode_9"):
            result["decision_transfer"] = decision_transfer(stage, propositions.get("increase_conversion"))
        if stage == "episode_3":
            result["active_invalidation_control"] = decision_transfer(
                "active_invalidation", propositions["increase_conversion"], condition_mode="active_invalidation"
            )
            result["missing_fidelity_control"] = decision_transfer(
                "missing_fidelity", propositions["increase_conversion"], condition_mode="missing_fidelity"
            )
        if stage in ("episode_6", "episode_9", "episode_10"):
            result["retention_transfer"] = decision_transfer(
                stage, propositions.get("improve_retention"), "improve_retention"
            )
        stages.append(result)
        receipt.write_text(json.dumps({"tenant": tenant, "foreign": foreign, "stages": stages}, indent=2, default=str))
        return result

    def episode(i, key, value, tid=tenant):
        ep = materialize_varied_episode(
            factory=factory,
            queue_adapter=queue_adapter,
            tenant_id=tid,
            index=i,
            objective_key=key,
            observed_value=value,
        )
        return {
            "index": i,
            "objective": key,
            "observed_value": value,
            "mission_id": str(ep.mission_id),
            "supporting_evidence_id": str(ep.supporting_evidence_id),
            "recommendation_evidence_id": str(ep.recommendation_evidence_id),
            "execution_evidence_id": str(ep.execution_evidence_id),
            "outcome_evidence_id": str(ep.outcome_evidence_id),
            "signal_evidence_id": str(ep.learning_signal_evidence_id),
            "signal": ep.learning_signal.model_dump(mode="json"),
        }

    capture("cold", None)
    for i, key, val in [
        (1, "increase_conversion", 1.0),
        (2, "increase_conversion", 0.95),
        (3, "increase_conversion", 1.0),
        (4, "improve_retention", 1.0),
        (5, "improve_retention", 0.95),
        (6, "improve_retention", 1.0),
        (7, "increase_conversion", 0.1),
        (8, "increase_conversion", 0.2),
        (9, "increase_conversion", 0.1),
        (10, "improve_retention", 0.5),
    ]:
        capture(f"episode_{i}", episode(i, key, val))
    capture("foreign_episode", episode(99, "increase_conversion", 0.1, foreign))
    # Independent expectations based on scenario inputs and native recurrence threshold.
    # Keep all evidence even if one gate fails; do not equate test green with learning.
    assert stages[0]["consolidation"]["qualifications"] == []
    assert not stages[0]["retrieval"]["increase_conversion"]["matches"]
    assert all(not row["foreign_retrieval"]["matches"] for row in stages)
    assert all(
        all(v["ledger_write"]["status"] == "already_recorded" for v in row["replay"]["qualifications"])
        for row in stages
    )
    assert stages[3]["states"]["increase_conversion"]["lifecycle_status"] == "active"
    assert stages[6]["states"]["improve_retention"]["lifecycle_status"] == "active"
    assert stages[7]["states"]["increase_conversion"]["lifecycle_status"] == "contested"
    assert stages[9]["states"]["increase_conversion"]["lifecycle_status"] == "invalidated"
    assert stages[9]["states"]["improve_retention"]["lifecycle_status"] == "active"
    assert stages[10]["states"]["improve_retention"]["lifecycle_status"] == "active"
    assert stages[10]["ledger_counts"] == stages[11]["ledger_counts"]

    for step in (0, 3, 7, 9):
        transfer = stages[step]["decision_transfer"]
        assert transfer["context_free"]["decision_result"]["recommendation"] == "gather_more_evidence"
        assert transfer["informed"]["decision_result"]["recommendation"] == (
            "followup" if step == 3 else "gather_more_evidence"
        )
    for step in (6, 9, 10):
        assert stages[step]["retention_transfer"]["informed"]["decision_result"]["recommendation"] == "followup"

    for control in ("active_invalidation_control", "missing_fidelity_control"):
        assert stages[3][control]["informed"]["decision_result"]["recommendation"] == "gather_more_evidence"
    support = stages[3]["decision_transfer"]["informed"]["support"]
    assert support["is_policy"] is False and support["is_execution_instruction"] is False
    assert len(stages[3]["decision_transfer"]["informed"]["decision_result"]["supporting_evidence_ids"]) == 3
