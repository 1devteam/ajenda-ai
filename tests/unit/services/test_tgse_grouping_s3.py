from dataclasses import dataclass

import pytest

from backend.services.mission_composition.interpretation.tgse_grouping import group_evidence


@dataclass(frozen=True)
class Row:
    field_path: str
    normalized_value: str | None


@pytest.mark.parametrize("reverse", [False, True])
def test_grouping(reverse):
    rows = [
        Row("semantic_events.e1.source", "mail"),
        Row("semantic_events.e1.span", "read mail"),
        Row("semantic_events.e1.source", "mail"),
        Row("ignored.x.y", "noise"),
    ]
    assert group_evidence(iter(rows[::-1] if reverse else rows)) == {
        "semantic_events": {"e1": {"source": "mail", "span": "read mail"}},
        "semantic_edges": {},
        "comparison_relations": {},
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_conflict(reverse):
    rows = [Row("semantic_events.e1.source", "mail"), Row("semantic_events.e1.source", "calendar")]
    assert group_evidence(iter(rows[::-1] if reverse else rows)) is None


def test_missing_values():
    assert group_evidence([Row("semantic_events.e1.source", None)]) == {
        "semantic_events": {},
        "semantic_edges": {},
        "comparison_relations": {},
    }
