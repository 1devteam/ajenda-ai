"""Learning through immutable relational observations, not rewritten algorithms."""

from __future__ import annotations

import random
from copy import deepcopy
from typing import Any

import pytest

from backend.services.mission_composition.interpretation.entrypoint import (
    reciprocal_material,
    reproduce_understanding,
)
from backend.services.mission_composition.semantic_lattice.tenant_overlays import (
    TerminologyObservation,
)
from backend.services.ontology.evidence_lineage import derive_evidence_lineage_from_parents
from tests.unit.services.test_tgse_collective_relationships import (
    _compose,
    _observation,
    _profile,
    _project,
)

RELATIONS = (
    ("north lantern", "inbox"),
    ("blue tray", "north lantern"),
    ("silver dash", "blue tray"),
    ("dawn compass", "silver dash"),
    ("east beacon", "calendar"),
    ("copper index", "qualification"),
    ("jade rating", "copper index"),
    ("violet mark", "jade rating"),
    ("amber scale", "violet mark"),
)
READ_ALIASES = ("blue tray", "silver dash", "dawn compass")
QUALIFICATION_ALIASES = ("jade rating", "violet mark", "amber scale")


def lessons(count: int = 3) -> tuple[TerminologyObservation, ...]:
    return tuple(
        _observation(f"{alias}-{i}", f"teacher-{i}", f"{alias} means {target}.")
        for alias, target in RELATIONS
        for i in range(count)
    )


def relation_map(rows: tuple[TerminologyObservation, ...], minimum: int = 3) -> dict:
    return {r.alias: r for r in _project(*rows, minimum=minimum).relations}


def updates(target: str, count: int) -> tuple[TerminologyObservation, ...]:
    return tuple(
        _observation(
            f"north-revised-{i}",
            f"teacher-{i}",
            f"north lantern means {target}.",
            supersedes=(f"north lantern-{i}",),
        )
        for i in range(count)
    )


def heldout_cases() -> list[tuple[str, str]]:
    forms = (
        "Read {mail}; then inspect {calendar}.",
        "Inspect {calendar} before read {mail}.",
        "After reading {mail}, inspect {calendar}.",
        "Read {mail} then inspect {calendar}.",
        "Inspect {calendar}; next read {mail}.",
        "First read {mail} from auditor@example.com last week; then check {calendar} on 2027-02-18.",
    )
    cases = [
        (
            form.format(mail=alias, calendar="east beacon"),
            (
                "First read inbox; then inspect calendar."
                if form.startswith("After reading")
                else form.format(mail="inbox", calendar="calendar")
            ),
        )
        for alias in READ_ALIASES
        for form in forms
    ]
    markets = (
        ("3", "HVAC", "Phoenix"),
        ("4", "roofing", "Denver"),
        ("5", "plumbing", "Boston"),
        ("2", "electrical", "Dallas"),
    )
    for alias in QUALIFICATION_ALIASES:
        for i, (quantity, industry, location) in enumerate(markets):
            subject = f"Find {quantity} {industry} companies in {location}; "
            polarity = "do not " if i % 2 else ""
            cases.append(
                (
                    subject + f"{polarity}assess {alias}; do not send messages.",
                    subject + f"{polarity}qualify prospects; do not send messages.",
                )
            )
    return cases


def material(record: Any) -> dict:
    result = reciprocal_material(record.intent)
    # Learned provenance is intentionally distinct from canonical vocabulary.
    # Verify it separately; all remaining material must match exactly.
    result.pop("temporal_source_overrides", None)
    return result


def plan(record: Any) -> dict:
    steps = []
    for step in record.planned_steps:
        row = deepcopy(step.model_dump(mode="json"))
        context = row["tool_input"].get("context")
        if isinstance(context, dict):
            context.pop("objective", None)  # raw display copy, not structured scope
        steps.append(row)
    return {
        "ready": record.ready_to_start,
        "steps": steps,
        "jobs": record.job_assignments,
        "allowed": record.allowed_actions,
        "forbidden": record.forbidden_actions,
        "edges": record.task_graph_preview["edges"],
        "graph_status": record.task_graph_preview["graph_status"],
        "confirmed": record.confirm_receipt is not None,
    }


def test_incremental_chain_acquisition_does_not_count_echoes_or_path_depth() -> None:
    full = lessons()
    root = tuple(r for r in full if r.source_text.startswith("north lantern "))
    dependents = tuple(r for r in full if r not in root)
    cold = relation_map(dependents)
    assert all(cold[a].override_candidate is None for a in READ_ALIASES)
    stage = relation_map((*dependents, root[0]))
    assert stage["north lantern"].status == "provisional"
    assert all(stage[a].status == "provisional" for a in READ_ALIASES)
    echo = TerminologyObservation(
        tenant_id=root[0].tenant_id,
        source_text=root[0].source_text,
        lineage=derive_evidence_lineage_from_parents(artifact_evidence_id="generated-echo", parents=(root[0].lineage,)),
    )
    repeated = _observation("root-repeat", "teacher-0", root[0].source_text)
    weak = relation_map((*dependents, root[0], repeated, echo))
    assert weak["north lantern"].independent_sources == 1
    assert weak["dawn compass"].override_candidate is None
    qualified = relation_map(full)
    assert all(r.status == "candidate" and r.independent_sources == 3 for r in qualified.values())
    assert len(qualified["dawn compass"].dependency_evidence_ids) == 9
    assert qualified["dawn compass"].override_candidate.concept_id == "mailbox"
    assert qualified["dawn compass"].override_candidate.grants_execution_authority is False
    assert all(r.grants_execution_authority is False for r in qualified.values())


def test_revision_propagates_and_preserves_unrelated_relations() -> None:
    full = lessons()
    original = relation_map(full)
    contested = relation_map((*full, *updates("calendar", 1)))
    for alias in ("north lantern", *READ_ALIASES):
        assert contested[alias].status == "contested"
        assert contested[alias].override_candidate is None
    for alias in ("east beacon", "copper index", *QUALIFICATION_ALIASES):
        assert contested[alias] == original[alias]
    revised = relation_map((*full, *updates("calendar", 3)))
    for alias in ("north lantern", *READ_ALIASES):
        assert revised[alias].override_candidate.concept_id == "calendar"
        assert revised[alias].override_candidate.source_reference != original[alias].override_candidate.source_reference
        assert "north lantern-0" not in revised[alias].dependency_evidence_ids
    assert all(revised[a] == original[a] for a in QUALIFICATION_ALIASES)
    assert set(_project(*full, *updates("calendar", 3)).retired_evidence_ids) == {
        f"north lantern-{i}" for i in range(3)
    }


def test_competing_paths_agree_then_disagree_without_outvoting_contradiction() -> None:
    full = lessons()
    extra = tuple(_observation(f"mirror-{i}", f"extra-{i}", "silver dash means inbox.") for i in range(3))
    agreed = relation_map((*full, *extra))
    assert agreed["silver dash"].status == "candidate"
    assert agreed["silver dash"].independent_sources == 6
    contradicted = relation_map((*full, *extra, _observation("conflict", "one-more", "silver dash means calendar.")))
    assert contradicted["silver dash"].status == "contested"
    assert contradicted["dawn compass"].status == "contested"
    assert contradicted["blue tray"] == agreed["blue tray"]


def test_cycle_and_derived_only_endpoint_cannot_teach() -> None:
    full = lessons()
    cycle = (
        _observation("cycle-a", "a", "cycle alpha means cycle beta."),
        _observation("cycle-b", "b", "cycle beta means cycle alpha."),
        _observation("cycle-c", "c", "cycle gamma means cycle alpha."),
    )
    base = full[0]
    echo = TerminologyObservation(
        tenant_id=base.tenant_id,
        source_text="phantom node means inbox.",
        lineage=derive_evidence_lineage_from_parents(artifact_evidence_id="derived-phantom", parents=(base.lineage,)),
    )
    dangling = _observation("dangling", "d", "phantom child means phantom node.")
    p = relation_map((*full, *cycle, echo, dangling), minimum=1)
    assert all(
        p[a].status == "unresolved" and p[a].override_candidate is None
        for a in ("cycle alpha", "cycle beta", "cycle gamma", "phantom node", "phantom child")
    )
    assert p["dawn compass"].status == "candidate"


def test_deep_chain_is_iterative_and_order_independent() -> None:
    depth = 140
    rows = tuple(
        _observation(f"deep-{i}", f"deep-source-{i}", f"lesson{i} means " + ("inbox." if i == 0 else f"lesson{i - 1}."))
        for i in range(depth)
    )
    original = _project(*rows, minimum=1)
    shuffled = list(rows)
    random.Random(312025).shuffle(shuffled)
    assert _project(*shuffled, minimum=1) == original
    deepest = next(r for r in original.relations if r.alias == f"lesson{depth - 1}")
    assert deepest.status == "candidate"
    assert deepest.independent_sources == 1
    assert len(deepest.dependency_evidence_ids) == depth - 1


@pytest.mark.parametrize(("instruction", "canonical"), heldout_cases())
def test_transfer_to_heldout_instruction_and_reciprocal_plan(instruction: str, canonical: str) -> None:
    # Teaching contains no missions, only relation definitions. Profile
    # application here is explicit simulation approval, not a new authority.
    profile = _profile(_project(*lessons()))
    candidate, expected = _compose(instruction, profile), _compose(canonical, profile)
    assert candidate.ready_to_start and expected.ready_to_start
    assert material(candidate) == material(expected)
    assert plan(candidate) == plan(expected)
    assert candidate.confirm_receipt is None
    if candidate.intent.temporal_source_overrides:
        assert all(
            r.source_reference.startswith("terminology_candidate:") for r in candidate.intent.temporal_source_overrides
        )
    rendered = reproduce_understanding(candidate.intent, profile=profile)
    assert rendered is not None
    replay = _compose(rendered, profile)
    assert material(replay) == material(expected)
    assert plan(replay) == plan(expected)


def test_stale_descendant_is_not_replayed_after_reapproved_revision() -> None:
    full = lessons()
    raw = "Read dawn compass; then inspect east beacon."
    original = _profile(_project(*full))
    record = _compose(raw, original)
    assert record.ready_to_start
    revised = _profile(_project(*full, *updates("calendar", 1)))
    assert reproduce_understanding(record.intent, profile=revised) is None
    assert not _compose(raw, revised).ready_to_start
    unrelated = "Find 3 HVAC companies in Phoenix; do not assess amber scale; do not send messages."
    assert plan(_compose(unrelated, revised)) == plan(_compose(unrelated, original))


def test_revised_chain_transfers_new_meaning_not_stale_endpoint() -> None:
    full = lessons()
    revised = _profile(_project(*full, *updates("calendar", 3)))
    candidate = _compose("Read dawn compass; then inspect inbox.", revised)
    expected = _compose("Read calendar; then inspect inbox.", revised)
    assert candidate.ready_to_start and expected.ready_to_start
    assert material(candidate) == material(expected)
    assert plan(candidate) == plan(expected)
    assert not _compose("Read dawn compass; then inspect east beacon.", revised).ready_to_start
    rendered = reproduce_understanding(candidate.intent, profile=revised)
    assert rendered and plan(_compose(rendered, revised)) == plan(expected)


def test_unknown_alternative_blocks_previously_qualified_relation() -> None:
    full = lessons()
    bad = _observation("new-unknown", "another-teacher", "blue tray means undefined concept.")
    current = relation_map((*full, bad))
    assert current["blue tray"].status == "unresolved"
    assert current["silver dash"].override_candidate is None
    assert current["north lantern"].status == "candidate"


@pytest.mark.parametrize("alias", QUALIFICATION_ALIASES)
def test_unknown_negative_evaluation_operand_never_silently_disappears(alias: str) -> None:
    raw = f"Find 3 HVAC companies in Dallas; do not assess {alias}; do not send messages."
    cold = _compose(raw, _profile(_project()))
    assert not cold.ready_to_start
    assert any(c.field == "prohibition_scope" for c in cold.clarifications)
    learned = _compose(raw, _profile(_project(*lessons())))
    assert learned.ready_to_start
    assert {"sales.qualify", "sales.score_lead", "gtm.email_send"} <= set(learned.forbidden_actions)
