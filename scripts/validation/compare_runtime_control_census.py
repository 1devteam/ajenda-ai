#!/usr/bin/env python3
"""Compare two source census snapshots without implying runtime reachability.

Exact source and AST candidate identities are stable across line shifts.
A removed candidate may have moved or been renamed; outputs are review indices,
not conclusions about behavioral removal or decision ownership.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any


def _identity(finding: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return (
        str(finding["path"]),
        str(finding["scope"]),
        str(finding["category"]),
        str(finding["evidence_kind"]),
        str(finding["expression"]),
    )


def compare(recovery: dict[str, Any], later: dict[str, Any]) -> dict[str, Any]:
    """Compare exact module and candidate identities; never infer authority."""
    for name, payload in (("recovery", recovery), ("later", later)):
        if payload.get("schema_version") != 1:
            raise ValueError(f"{name} census schema version unsupported")
        if not isinstance(payload.get("source_digests"), dict):
            raise ValueError(f"{name} missing source digests")
        if not isinstance(payload.get("findings"), list):
            raise ValueError(f"{name} missing finding list")
    a = recovery["source_digests"]
    b = later["source_digests"]
    a_keys, b_keys = set(a), set(b)
    # A set loses repeated same-callee invocations in one function. Compare
    # multisets so occurrence totals remain internally consistent while line
    # number moves alone do not imply a changed operation.
    a_candidates = Counter(_identity(item) for item in recovery["findings"])
    b_candidates = Counter(_identity(item) for item in later["findings"])
    unchanged_candidates = a_candidates & b_candidates
    new_candidates = b_candidates - a_candidates
    missing_candidates = a_candidates - b_candidates
    review_paths = sorted({x[0] for x in new_candidates.keys() | missing_candidates.keys()})
    return {
        "schema_version": 1,
        "scope": "source_candidate_diff_not_runtime_reachability_or_authority_proof",
        "recovery_file_count": len(a),
        "later_file_count": len(b),
        "unchanged_source_paths": len({p for p in a_keys & b_keys if a[p] == b[p]}),
        "changed_source_paths": sorted(p for p in a_keys & b_keys if a[p] != b[p]),
        "later_added_source_paths": sorted(b_keys - a_keys),
        "later_removed_source_paths": sorted(a_keys - b_keys),
        "recovery_candidate_count": len(recovery["findings"]),
        "later_candidate_count": len(later["findings"]),
        "candidate_identities_unchanged_count": sum(unchanged_candidates.values()),
        "candidate_occurrences_added_count": sum(new_candidates.values()),
        "candidate_occurrences_removed_count": sum(missing_candidates.values()),
        "candidate_identities_added": [
            {"identity": list(x), "occurrence_count": new_candidates[x]} for x in sorted(new_candidates)
        ],
        "candidate_identities_removed": [
            {"identity": list(x), "occurrence_count": missing_candidates[x]} for x in sorted(missing_candidates)
        ],
        "candidate_diff_review_paths": review_paths,
        "added_candidate_categories": dict(sorted(
            Counter({category: sum(n for x, n in new_candidates.items() if x[2] == category)
                     for category in {x[2] for x in new_candidates}}).items()
        )),
        "removed_candidate_categories": dict(sorted(
            Counter({category: sum(n for x, n in missing_candidates.items() if x[2] == category)
                     for category in {x[2] for x in missing_candidates}}).items()
        )),
        "recovery_graph_parity": recovery.get("graph_parity"),
        "later_graph_parity": later.get("graph_parity"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recovery", type=Path, required=True)
    parser.add_argument("--later", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = compare(
        json.loads(args.recovery.read_text(encoding="utf-8")),
        json.loads(args.later.read_text(encoding="utf-8")),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Sources: {result['recovery_file_count']} recovery / {result['later_file_count']} later")
    print(f"Candidate sites: {result['recovery_candidate_count']} recovery / {result['later_candidate_count']} later")
    print(f"Unchanged candidate identities: {result['candidate_identities_unchanged_count']}")
    print(f"Added candidate occurrences: {result['candidate_occurrences_added_count']}")
    print(f"Removed candidate occurrences: {result['candidate_occurrences_removed_count']}")
    print(f"Changed candidate identity paths to review: {len(result['candidate_diff_review_paths'])}")
    print("Added categories: " + json.dumps(result["added_candidate_categories"], sort_keys=True))
    print("Removed categories: " + json.dumps(result["removed_candidate_categories"], sort_keys=True))
    for path in result["candidate_diff_review_paths"]:
        print(f"REVIEW PATH: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
