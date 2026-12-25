"""Resolve current condition assertions from canonical source observations, not guesses."""

from collections import defaultdict
from collections.abc import Iterable
from uuid import UUID

from sqlalchemy.orm import Session

from backend.services.knowledge.knowledge_applicability import (
    ContextConditionAssertion,
    ContextConditionState,
    KnowledgeApplicabilityContext,
    SourceConditionObservation,
    proposition_condition_key,
)


def resolve_source_conditions(
    *,
    context: KnowledgeApplicabilityContext,
    required_keys: Iterable[str],
    observations: Iterable[tuple[str, SourceConditionObservation]],
) -> KnowledgeApplicabilityContext:
    """Project verified owner observations; caller must authenticate durable evidence.

    Require exact current subject coverage. Conflicting latest observations remain
    unresolved. Never translate historical execution fidelity into future truth.
    """
    required = {proposition_condition_key(key) for key in required_keys}
    grouped = defaultdict(list)
    for evidence_id, observation in observations:
        if (
            observation.condition_key in required
            and observation.subject_refs == context.subject_refs
            and observation.observed_at <= context.evaluated_at
        ):
            grouped[observation.condition_key].append((evidence_id, observation))
    resolved = []
    for key, entries in sorted(grouped.items()):
        latest = max(obs.observed_at for _, obs in entries)
        current = [(eid, obs) for eid, obs in entries if obs.observed_at == latest]
        states = {obs.state for _, obs in current}
        if len(states) != 1 or ContextConditionState.UNKNOWN in states:
            continue
        observation = current[0][1]
        resolved.append(
            ContextConditionAssertion(
                condition_key=key,
                state=observation.state,
                subject_refs=observation.subject_refs,
                evidence_ids=tuple(eid for eid, _ in current),
                observed_at=latest,
                verification_basis=observation.verification_basis,
            )
        )
    return context.model_copy(update={"condition_assertions": tuple(resolved)})


def resolve_durable_conditions(
    *,
    session: Session,
    tenant_id: str,
    mission_id: UUID | None,
    context: KnowledgeApplicabilityContext,
    required_keys: Iterable[str],
    evidence_ids: Iterable[str],
) -> KnowledgeApplicabilityContext:
    """Read existing canonical evidence; no provider calls or authority grants."""
    import uuid

    from backend.repositories.evidence_repository import EvidenceRepository
    from backend.services.tools.evidence_bridge import require_canonical_source_observation_evidence

    if mission_id is None:
        raise ValueError("Current mission identity is required")
    repository = EvidenceRepository(session)
    observations = []
    for identity in sorted(set(evidence_ids)):
        record = repository.get_for_tenant(evidence_id=uuid.UUID(identity), tenant_id=tenant_id)
        if record is None or record.mission_id != mission_id:
            raise ValueError("Source evidence is outside current mission authority")
        item = require_canonical_source_observation_evidence(session=session, record=record)
        for raw in item.structured_payload.get("condition_observations", []):
            observations.append((identity, SourceConditionObservation.model_validate(raw)))
    return resolve_source_conditions(context=context, required_keys=required_keys, observations=observations)
