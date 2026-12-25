"""Bounded service comparison semantics and evidence-based recommendation."""

import re
from typing import Any


def comparison_clause(text: str) -> bool:
    return bool(re.fullmatch(r"(?:please\s+)?compare\s+(?:their|the)\s+services[.!?]?", text.strip(), re.I))


def recommendation_clause(text: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:please\s+)?recommend\s+the\s+strongest\s+match(?:\s+by\s+breadth\s+of\s+verified\s+services)?[.!?]?",
            text.strip(),
            re.I,
        )
    )


def service_comparison_requested(positive: str) -> bool:
    return any(comparison_clause(part) for part in re.split(r"[,;.]|\band\b", positive, flags=re.I))


def strongest_match_requested(positive: str) -> bool:
    return any(recommendation_clause(part) for part in re.split(r"[,;.]|\band\b", positive, flags=re.I))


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
        bool(
            re.fullmatch(
                r"(?:please\s+)?recommend\s+the\s+strongest\s+match\s+by\s+breadth\s+of\s+verified\s+services[.!?]?",
                part.strip(),
                re.I,
            )
        )
        for part in re.split(r"[,;.]|\band\b", positive, flags=re.I)
    )
