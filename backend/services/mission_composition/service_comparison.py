"""Bounded service comparison semantics and evidence-based recommendation."""

import re
from typing import Any

_SERVICE_COMPARISON = re.compile(r"(?:please\s+)?compare\s+(?:their|the)\s+(?:verified\s+)?services[.!?]?", re.I)
_RECOMMENDATION = re.compile(
    r"(?:please\s+)?recommend\s+the\s+strongest\s+match"
    r"(?:\s+(?:by|using|based\s+on)\s+(?P<criterion>breadth\s+of\s+verified\s+services))?[.!?]?",
    re.I,
)


def comparison_clause(text: str) -> bool:
    return bool(_SERVICE_COMPARISON.fullmatch(text.strip()))


def recommendation_clause(text: str) -> bool:
    return bool(_RECOMMENDATION.fullmatch(text.strip()))


def _comparison_parts(positive: str) -> list[str]:
    return re.split(r"[,;.]|\band\b", positive, flags=re.I)


def service_comparison_requested(positive: str) -> bool:
    return any(comparison_clause(part) for part in _comparison_parts(positive))


def strongest_match_requested(positive: str) -> bool:
    return any(recommendation_clause(part) for part in _comparison_parts(positive))


def requested_service_report(positive: str) -> bool:
    """Recognize an explicit service result or an affirmative service comparison."""
    return service_comparison_requested(positive) or bool(
        re.search(
            r"\b(?:verify|including|with)\s+(?:(?:their|the)\s+)?"
            r"(?:websites?\s+and\s+services|services\s+and\s+websites?)\b",
            positive,
            re.I,
        )
    )


def explicit_service_labels(value: Any) -> list[str]:
    """Preserve observed service labels; never infer labels from summaries."""
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        return []
    return list(dict.fromkeys(item.strip() for item in value))


def verified_service_labels(row: dict[str, Any]) -> list[str]:
    """The present verifier has attributed service labels only in fixture evidence."""
    if row.get("source") != "local_fixture" or row.get("identity_status") != "verified":
        return []
    return explicit_service_labels(row.get("services"))


def recommend_service_breadth(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare distinct observed service labels, not quality, price or suitability."""
    criterion = "distinct_observed_service_count"
    scores = []
    for row in rows:
        services = row.get("services")
        if (
            row.get("identity_status") != "verified"
            or not row.get("website")
            or not isinstance(services, list)
            or not services
            or not all(isinstance(s, str) and s.strip() for s in services)
        ):
            return {"status": "insufficient_evidence", "criterion": criterion, "website": None, "scores": []}
        scores.append({"website": row["website"], "count": len({s.strip().casefold() for s in services})})
    if len(scores) < 2 or len({s["website"] for s in scores}) != len(scores):
        return {"status": "insufficient_evidence", "criterion": criterion, "website": None, "scores": scores}
    winners = [s for s in scores if s["count"] == max(x["count"] for x in scores)]
    return {
        "status": "conditional" if len(winners) == 1 else "tie",
        "criterion": criterion,
        "website": winners[0]["website"] if len(winners) == 1 else None,
        "scores": scores,
        "limitation": "Service breadth is a provisional comparison criterion, not proof of quality or overall suitability.",
    }


def explicit_service_breadth_requested(positive: str) -> bool:
    """Recognize only an affirmative, explicitly scoped recommendation criterion."""
    return any(
        match is not None and match["criterion"] is not None
        for part in _comparison_parts(positive)
        for match in [_RECOMMENDATION.fullmatch(part.strip())]
    )
