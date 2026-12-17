"""Source vocabulary stays declarative and preserves existing concepts."""

from backend.services.mission_composition.semantic_lattice.definitions import resolve_shared_concept


def test_shared_read_sources_resolve_without_authority() -> None:
    for term, concept_id in (
        ("inbox", "mailbox"),
        ("Gmail", "mailbox"),
        ("calendar", "calendar"),
        ("approved business profile", "business_profile"),
    ):
        concept = resolve_shared_concept(term)
        assert concept is not None
        assert concept.concept_id == concept_id
        assert concept.grants_execution_authority is False


def test_unrelated_vocabulary_and_unknown_terms_remain_distinct() -> None:
    assert resolve_shared_concept("lead quality").concept_id == "qualification"
    assert resolve_shared_concept("work order").concept_id == "job"
    assert resolve_shared_concept("unknown mailbox alias") is None
