"""Experimental grouping of existing canonical evidence; no execution authority."""

from collections.abc import Iterable
from typing import Protocol


class Evidence(Protocol):
    field_path: str
    normalized_value: str | None


Groups = dict[str, dict[str, dict[str, str]]]
KINDS = ("semantic_events", "semantic_edges", "comparison_relations")


def observations(evidence: Iterable[Evidence]) -> Iterable[tuple[str, str, str, str]]:
    for row in evidence:
        parts = row.field_path.split(".")
        if len(parts) == 3 and parts[0] in KINDS and row.normalized_value is not None:
            yield parts[0], parts[1], parts[2], row.normalized_value


def empty() -> Groups:
    return {kind: {} for kind in KINDS}


def group_evidence(evidence: Iterable[Evidence]) -> Groups | None:
    """Sequential reciprocal assembly; reject conflicting slot values."""
    groups = empty()
    for kind, identity, field, value in observations(evidence):
        fields = groups[kind].setdefault(identity, {})
        if field in fields and fields[field] != value:
            return None
        fields[field] = value
    return groups
