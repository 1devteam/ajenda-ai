"""Permanent behavior proofs for the S1c-20 collective relationship contracts."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from backend.services.mission_composition import MissionCompositionService
from backend.services.mission_composition.contracts import MissionCompositionRecord, MissionIntent
from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.entrypoint import (
    interpret_instruction_with_profile,
    reproduce_understanding,
)
from backend.services.mission_composition.plan_compiler import temporal_read_dependency
from backend.services.mission_composition.semantic_lattice.tenant_overlays import (
    TerminologyCandidateProjection,
    TerminologyObservation,
    project_terminology_candidates,
)
from backend.services.ontology.evidence_lineage import (
    EvidenceLineage,
    EvidenceOriginType,
    EvidenceSourceIdentity,
    derive_evidence_lineage_from_parents,
)

_TENANT = "synthetic-collective-tenant"
_MAIL = "email.read_messages"
_CALENDAR = "ops.calendar_briefing"


def _observation(
    ident: str,
    source: str,
    text: str,
    *,
    supersedes: tuple[str, ...] = (),
    tenant: str = _TENANT,
) -> TerminologyObservation:
    return TerminologyObservation(
        tenant_id=tenant,
        source_text=text,
        lineage=EvidenceLineage(
            artifact_evidence_id=ident,
            origin_type="source_observation",
            source_identity=EvidenceSourceIdentity(source_system="test-definition", source_record_id=source),
            resolution="known",
        ),
        supersedes=supersedes,
    )


def _project(*observations: TerminologyObservation, minimum: int = 3) -> TerminologyCandidateProjection:
    return project_terminology_candidates(observations, tenant_id=_TENANT, minimum_independent_sources=minimum)


def _profile(projection: TerminologyCandidateProjection) -> SimpleNamespace:
    # The test explicitly applies candidates as approved facts. Projection
    # itself is not evidence of an approved or durably acquired tenant profile.
    return SimpleNamespace(
        id=_TENANT,
        approved_facts={
            "semantic_terminology_overrides": [
                r.override_candidate.model_dump(mode="json")
                for r in projection.relations
                if r.override_candidate is not None
            ]
        },
        provenance={},
    )


def _teaching() -> tuple[TerminologyObservation, ...]:
    return tuple(
        _observation(f"{alias}-{index}", f"{alias}-teacher-{index}", f"{alias} means {concept}.")
        for alias, concept in (
            ("north lantern", "inbox"),
            ("east beacon", "calendar"),
            ("green ledger", "business profile"),
            ("copper index", "qualification"),
        )
        for index in range(3)
    )


def _compose(
    text: str, profile: SimpleNamespace, *, mail: bool = True, calendar: bool = True
) -> MissionCompositionRecord:
    connections = {}
    if mail:
        connections["gmail-email"] = "gmail"
    if calendar:
        connections["google-calendar-read"] = "google_calendar"
    inventory = (
        set(connections),
        set(connections.values()),
        {integration: (credential, "oauth2") for credential, integration in connections.items()},
        dict.fromkeys(connections, "oauth2"),
    )
    with (
        patch("backend.services.mission_composition.service._connected_sets", return_value=inventory),
        patch(
            "backend.services.mission_composition.service.interpret_instruction_with_profile",
            side_effect=lambda instruction, **_: interpret_instruction_with_profile(instruction, profile=profile),
        ),
    ):
        return MissionCompositionService(db=None).compose(tenant_id=_TENANT, instruction=text)


def _draft(record: MissionCompositionRecord) -> tuple:
    assert record.confirm_receipt is None
    assert record.task_graph_preview["graph_status"] == "draft"
    return (
        record.ready_to_start,
        record.planned_steps,
        record.job_assignments,
        record.allowed_actions,
        record.forbidden_actions,
        record.task_graph_preview["edges"],
    )


def test_independent_teaching_corrects_without_counting_echoes() -> None:
    first = _observation("a1", "teacher-1", "north lantern means inbox.")
    echo = TerminologyObservation(
        tenant_id=_TENANT,
        source_text=first.source_text,
        lineage=derive_evidence_lineage_from_parents(artifact_evidence_id="echo", parents=(first.lineage,)),
    )
    repeat = _observation("a1-repeat", "teacher-1", first.source_text)
    second = _observation("a2", "teacher-2", first.source_text)
    third = _observation("a3", "teacher-3", first.source_text)
    independent = _observation("b1", "teacher-4", "east beacon means calendar.")
    cold = _project(first, echo, repeat)
    assert cold.relations[0].status == "provisional"
    assert cold.relations[0].independent_sources == 1
    assert cold.relations[0].derived_evidence_ids == ("echo",)
    assert _project(first, second).relations[0].override_candidate is None
    learned = _project(first, second, third, echo, independent)
    assert learned.relations[1].status == "candidate"
    assert learned.relations[1].override_candidate.concept_id == "mailbox"
    corrected1 = _observation("a1-new", "teacher-1", "north lantern means calendar.", supersedes=("a1",))
    contested = _project(first, second, third, echo, independent, corrected1)
    assert contested.relations[1].status == "contested"
    assert contested.relations[1].derived_evidence_ids == ()
    assert contested.relations[0] == learned.relations[0]
    corrected2 = _observation("a2-new", "teacher-2", corrected1.source_text, supersedes=("a2",))
    corrected3 = _observation("a3-new", "teacher-3", corrected1.source_text, supersedes=("a3",))
    final = _project(first, second, third, independent, echo, corrected1, corrected2, corrected3)
    assert final.relations[1].override_candidate.concept_id == "calendar"
    assert final.retired_evidence_ids == ("a1", "a2", "a3")
    assert final.relations[0] == learned.relations[0]
    assert not final.grants_execution_authority
    assert first.source_text == "north lantern means inbox."


def test_projection_rejects_unknown_cross_tenant_and_cyclic_supersession() -> None:
    first = _observation("a", "teacher", "north lantern means inbox.")
    with pytest.raises(ValueError, match="another tenant"):
        _project(_observation("b", "teacher", first.source_text, tenant="other"))
    with pytest.raises(ValueError, match="positive source requirement"):
        _project(first, minimum=0)
    with pytest.raises(ValueError, match="conflicting terminology artifact"):
        _project(first, _observation("a", "teacher", "north lantern means calendar."))
    with pytest.raises(ValueError, match="same source and term"):
        _project(first, _observation("b", "other", first.source_text, supersedes=("a",)))
    with pytest.raises(ValueError, match="same source and term"):
        _project(first, _observation("b", "teacher", first.source_text, supersedes=("missing",)))
    with pytest.raises(ValueError, match="resolved primary definition"):
        _project(first, _observation("b", "teacher", "north lantern means mystery.", supersedes=("a",)))
    with pytest.raises(ValueError, match="cycle"):
        _project(
            _observation("a", "teacher", first.source_text, supersedes=("b",)),
            _observation("b", "teacher", first.source_text, supersedes=("a",)),
        )
    unresolved = _project(_observation("c", "teacher", "north lantern means mystery."))
    assert unresolved.relations[0].status == "unresolved"
    assert unresolved.unrecognized_evidence_ids == ("c",)
    nondefinition = _project(_observation("d", "teacher", "Read north lantern."))
    assert not nondefinition.relations
    assert nondefinition.unrecognized_evidence_ids == ("d",)


@pytest.mark.parametrize(
    ("instruction", "canonical", "order"),
    [
        ("Read north lantern; then inspect east beacon.", "Read inbox; then inspect calendar.", (_MAIL, _CALENDAR)),
        ("Inspect east beacon before read north lantern.", "Inspect calendar before read inbox.", (_CALENDAR, _MAIL)),
        (
            "After reading north lantern, inspect east beacon.",
            "First read inbox; then inspect calendar.",
            (_MAIL, _CALENDAR),
        ),
        ("Read north lantern then inspect calendar.", "Read inbox then inspect calendar.", (_MAIL, _CALENDAR)),
        ("Inspect east beacon; next read inbox.", "Inspect calendar; next read inbox.", (_CALENDAR, _MAIL)),
        (
            "First read north lantern from customer@example.com last week; then check east beacon on 2027-01-12.",
            "First read inbox from customer@example.com last week; then check calendar on 2027-01-12.",
            (_MAIL, _CALENDAR),
        ),
    ],
)
def test_ordered_learned_source_roundtrip_retains_actual_draft(
    instruction: str, canonical: str, order: tuple[str, str]
) -> None:
    profile = _profile(_project(*_teaching()))
    record = _compose(instruction, profile)
    assert record.ready_to_start
    assert temporal_read_dependency(record.intent) == order
    assert MissionCompositionRecord.model_validate_json(record.model_dump_json()) == record
    expected = _draft(_compose(canonical, profile))
    assert _draft(record) == expected
    current = record.intent
    for _ in range(3):
        generated = reproduce_understanding(current, profile=profile)
        assert generated
        next_record = _compose(generated, profile)
        assert _draft(next_record) == expected
        assert temporal_read_dependency(next_record.intent) == order
        current = next_record.intent
    assert reproduce_understanding(record.intent, profile=None) is None


@pytest.mark.parametrize(
    "instruction",
    [
        "Read north lantern; then inspect unfamiliar object.",
        "Read unfamiliar object; then inspect east beacon.",
        "Read north lantern from our most valuable customers; then inspect east beacon.",
        'Read north lantern "only urgent messages"; then inspect east beacon.',
        "If the balance is positive, read north lantern; then inspect east beacon.",
        "Read east beacon; then inspect east beacon.",
        "Read north lantern; then inspect east beacon; then check green ledger.",
    ],
)
def test_incomplete_order_does_not_create_an_executable_draft(instruction: str) -> None:
    profile = _profile(_project(*_teaching()))
    record = _compose(instruction, profile)
    assert not record.ready_to_start
    assert temporal_read_dependency(record.intent) is None
    _draft(record)


def test_stale_profile_and_tampered_relationships_fail_closed() -> None:
    teaching = _teaching()
    profile = _profile(_project(*teaching))
    intent = interpret_instruction_with_profile("Read north lantern; then inspect east beacon.", profile=profile)[0]
    assert temporal_read_dependency(intent) == (_MAIL, _CALENDAR)
    changed = _observation(
        "north-new", "north lantern-teacher-0", "north lantern means calendar.", supersedes=("north lantern-0",)
    )
    contested = _profile(_project(*teaching, changed))
    assert reproduce_understanding(intent, profile=contested) is None
    assert not _compose(intent.raw_instruction, contested).ready_to_start
    assert not _compose(intent.raw_instruction, profile, calendar=False).ready_to_start
    for field in ("before", "after", "before_source", "after_source"):
        raw = intent.model_dump(mode="json")
        row = next(e for e in raw["interpretation_evidence"] if e["field_path"] == f"temporal_relations.0.{field}")
        row["normalized_value"] = "altered"
        with pytest.raises(ValidationError):
            MissionIntent.model_validate(raw)
    raw = intent.model_dump(mode="json")
    raw["temporal_source_overrides"] = []
    with pytest.raises(ValidationError):
        MissionIntent.model_validate(raw)
    mutated = intent.model_copy(update={"temporal_source_overrides": ()})
    assert temporal_read_dependency(mutated) is None


@pytest.mark.parametrize(
    "instruction",
    [
        "Find 3 HVAC companies in Dallas; do not qualify prospects.",
        "Find 3 HVAC companies in Dallas; qualify prospects.",
        "Find 3 HVAC companies in Dallas; assess copper index; do not send messages.",
        "Read north lantern; inspect east beacon.",
        "Compare revenue across January and February.",
    ],
)
def test_bounded_reciprocal_expression(instruction: str) -> None:
    profile = _profile(_project(*_teaching()))
    original = interpret_instruction_with_profile(instruction, profile=profile)[0]
    rendered = reproduce_understanding(original, profile=profile)
    assert rendered
    replay = interpret_instruction_with_profile(rendered, profile=profile)[0]
    assert set(replay.requested_outcomes) == set(original.requested_outcomes)
    assert replay.requested_quantity == original.requested_quantity
    assert replay.forbidden_canonical_outcomes == original.forbidden_canonical_outcomes
    assert replay.send_policy == original.send_policy


def test_derived_observations_do_not_promote_source_independence() -> None:
    first, second, *_ = _teaching()
    derived = derive_evidence_lineage_from_parents(
        artifact_evidence_id="generated", parents=(first.lineage, second.lineage)
    )
    assert derived.origin_type == EvidenceOriginType.DERIVED_FACT
    assert set(derived.root_evidence_ids) == {first.lineage.artifact_evidence_id, second.lineage.artifact_evidence_id}
    assert derived.source_identity is None
    observation = TerminologyObservation(tenant_id=_TENANT, source_text=first.source_text, lineage=derived)
    assert _project(first, second, observation).relations[0].status == "provisional"
    with pytest.raises(ValueError, match="at least one parent"):
        derive_evidence_lineage_from_parents(artifact_evidence_id="generated", parents=())
    with pytest.raises(ValueError, match="own ancestor"):
        derive_evidence_lineage_from_parents(
            artifact_evidence_id=first.lineage.artifact_evidence_id, parents=(derived,)
        )
    assert reproduce_understanding(interpret_instruction("Research something unfamiliar.")) is None
