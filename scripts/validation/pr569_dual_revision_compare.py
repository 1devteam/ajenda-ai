"""Summarize measured PR569 frozen/current behavior without hiding differences."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

CONTRACT_FIELDS = (
    "status",
    "policies",
    "prohibitions",
    "allowed_actions",
    "approval_gates",
    "job_assignments",
    "ready_to_start",
    "proposal_status",
    "in_memory_roundtrip",
    "schema_roundtrip",
)
INTERPRETATION_FIELDS = ("outcomes", "readiness", "readiness_reasons", "targets", "quantity")


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifact-dir", type=Path, required=True)
    args = parser.parse_args()
    d = args.artifact_dir
    frozen = _load(d / "frozen.json")
    current = _load(d / "current.json")
    frozen_reads_current = _load(d / "frozen_reads_current.json")
    current_reads_frozen = _load(d / "current_reads_frozen.json")
    names = sorted(set(frozen["cases"]) | set(current["cases"]))
    scenarios: list[dict[str, Any]] = []
    for name in names:
        before, after = frozen["cases"].get(name, {}), current["cases"].get(name, {})
        changes = {
            field: {"frozen": before.get(field), "current": after.get(field)}
            for field in (*CONTRACT_FIELDS, *INTERPRETATION_FIELDS)
            if before.get(field) != after.get(field)
        }
        scenarios.append(
            {
                "name": name,
                "frozen_status": before.get("status"),
                "current_status": after.get("status"),
                "changed_fields": changes,
                "stable_contract": not any(field in changes for field in CONTRACT_FIELDS),
            }
        )
    lattice = {
        name: {
            "frozen_internal_equivalence": frozen["lattices"].get(name, {}).get("legacy_matches_canonical"),
            "current_internal_equivalence": current["lattices"].get(name, {}).get("legacy_matches_canonical"),
            "changed": frozen["lattices"].get(name) != current["lattices"].get(name),
            "frozen_error": frozen["lattices"].get(name, {}).get("status") == "error",
            "current_error": current["lattices"].get(name, {}).get("status") == "error",
        }
        for name in sorted(set(frozen["lattices"]) | set(current["lattices"]))
    }
    added_intent_fields = sorted(set(current["intent_fields"]) - set(frozen["intent_fields"]))
    removed_intent_fields = sorted(set(frozen["intent_fields"]) - set(current["intent_fields"]))
    output = {
        "frozen_ref": "f995ab9098b6837ac38978ffb0ae1a37a43ab9b8",
        "current_ref": "4727f4ead0b72debc7de9a08f41a855bae99a6c5",
        "scope": frozen["measurement_scope"],
        "scenarios": scenarios,
        "semantic_resolver": lattice,
        "schema": {
            "added_intent_fields": added_intent_fields,
            "removed_intent_fields": removed_intent_fields,
            "frozen_reads_current": frozen_reads_current,
            "current_reads_frozen": current_reads_frozen,
        },
        "summary": {
            "scenario_count": len(scenarios),
            "frozen_case_errors": [x["name"] for x in scenarios if x["frozen_status"] != "ok"],
            "current_case_errors": [x["name"] for x in scenarios if x["current_status"] != "ok"],
            "changed_contract_cases": [x["name"] for x in scenarios if not x["stable_contract"]],
            "changed_interpretation_cases": [
                x["name"] for x in scenarios if any(field in x["changed_fields"] for field in INTERPRETATION_FIELDS)
            ],
            "frozen_cannot_read_current": [name for name, item in frozen_reads_current.items() if not item["readable"]],
            "current_cannot_read_frozen": [name for name, item in current_reads_frozen.items() if not item["readable"]],
        },
        "not_verified": [
            "real_db_write_readback",
            "confirmed_mission_db_transaction",
            "live_graph_materialization_and_queue",
            "external_provider_execution",
            "tenant_auth_middleware_in_production",
            "user_visible_result_quality",
        ],
    }
    out = d / "comparison.json"
    out.write_text(json.dumps(output, indent=2, sort_keys=True), encoding="utf-8")
    print("PARITY_SUMMARY", json.dumps(output["summary"], sort_keys=True), flush=True)
    print("SCHEMA", json.dumps(output["schema"], sort_keys=True)[:3200], flush=True)
    for case in scenarios:
        if case["changed_fields"]:
            print("DIFF", case["name"], ",".join(case["changed_fields"]), flush=True)
            print(
                "DIFF_DETAIL",
                json.dumps({"scenario": case["name"], "fields": case["changed_fields"]}, sort_keys=True)[:10000],
                flush=True,
            )
    print("LATTICE_PARITY", json.dumps(lattice, sort_keys=True), flush=True)
    # Unexpected inability to run probes should fail CI; intended behavior
    # differences are evidence for architectural adjudication, not concealed.
    if output["summary"]["frozen_case_errors"] or output["summary"]["current_case_errors"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
