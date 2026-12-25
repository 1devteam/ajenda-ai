from datetime import UTC, datetime, timedelta

import pytest

from backend.services.knowledge.context_resolution import resolve_source_conditions
from backend.services.knowledge.knowledge_applicability import KnowledgeApplicabilityContext, SourceConditionObservation

NOW = datetime.now(UTC)
SUBJECT = {"object_type": "opportunity", "object_id": "new"}


def context():
    return KnowledgeApplicabilityContext(
        subject_refs=[SUBJECT],
        subject_semantic_signatures=[{"object_type": "opportunity"}],
        goal_semantic_signature={"objective_key": "conversion"},
        evaluated_at=NOW,
    )


def obs(state="active", subject=SUBJECT, time=NOW, key="segment:smb"):
    return SourceConditionObservation(
        condition_key=key,
        state=state,
        subject_refs=[subject],
        observed_at=time,
        verification_basis="source_supplied_under_contract",
    )


@pytest.mark.parametrize(
    "entries,expected",
    [
        ([], None),
        ([("a", obs())], "active"),
        ([("a", obs()), ("b", obs("inactive"))], None),
        ([("a", obs(time=NOW - timedelta(seconds=1))), ("b", obs("inactive"))], "inactive"),
        ([("a", obs(time=NOW + timedelta(seconds=1)))], None),
        ([("a", obs(subject={"object_type": "opportunity", "object_id": "other"}))], None),
        ([("a", obs("unknown"))], None),
        ([("a", obs(key="unrelated"))], None),
    ],
)
def test_resolution(entries, expected):
    result = resolve_source_conditions(
        context=context(), required_keys=["segment:smb", "fidelity=executed_as_recommended"], observations=entries
    )
    assert len(result.condition_assertions) == int(expected is not None)
    if expected:
        assert result.condition_assertions[0].state.value == expected


def test_historical_invalidation_not_representable():
    with pytest.raises(ValueError):
        obs(key="Repeated counterexamples under comparable conditions")


def test_known_historical_predicate_resolves_without_rewriting_or_asserting_history():
    legacy = "evidence that attribution was mis-specified"
    token = "learning:attribution_misspecified"
    result = resolve_source_conditions(
        context=context(), required_keys=[legacy], observations=[("current", obs(key=token, state="inactive"))]
    )
    assert result.condition_assertions[0].condition_key == token
    assert result.condition_assertions[0].state.value == "inactive"
    assert result.condition_assertions[0].evidence_ids == ("current",)
    assert not resolve_source_conditions(
        context=context(), required_keys=[legacy], observations=[]
    ).condition_assertions
    assert not resolve_source_conditions(
        context=context(),
        required_keys=["arbitrary historical description"],
        observations=[("current", obs(key=token))],
    ).condition_assertions
    assert not resolve_source_conditions(
        context=context(),
        required_keys=[legacy],
        observations=[("a", obs(key=token)), ("b", obs(key=token, state="inactive"))],
    ).condition_assertions
