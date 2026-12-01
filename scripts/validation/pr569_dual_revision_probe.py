"""Dual-revision PR569 lifecycle probe; each revision runs in its own Python process.

This is an observation-only harness. It does not connect to a DB, confirm a
mission, queue a task, or invoke an external action. Reports measured contract
differences and explicitly labels unmeasured lifecycle boundaries.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

CASES: tuple[tuple[str, str], ...] = (
    ("discover", "Find three roofing companies in Austin, Texas. Read only; do not contact anyone."),
    ("qualification", "Assess lead quality for roofing companies in Austin."),
    ("forbidden_qualification", "Do not assess lead quality. Research roofing companies in Austin."),
    (
        "mixed_qualification",
        "Do not assess lead quality for roofing companies. Assess lead quality for plumbers in Austin.",
    ),
    ("crm_read", "Read and summarize internal CRM records without changing them."),
    ("crm_write", "Research three prospects and save approved records to CRM. Do not send emails."),
    ("draft", "Draft outreach emails for three prospects. Do not send them."),
    ("approval", "Prepare outreach drafts. Send only after my approval."),
    ("competitors", "Research competitors in Austin and provide a comparison report."),
    ("products", "Compare three project management software products with sources."),
    ("ambiguous", "Help my business."),
    ("contradiction", "Send emails. Do not send emails."),
    ("tenant_terms", "Research priority accounts in Austin."),
    ("calendar", "Check my calendar for meetings tomorrow."),
    ("gmail", "Read Gmail inbox and summarize unread messages."),
    ("quantity", "Find five software development companies in Austin, Texas, read-only."),
)

TENANT = "11111111-1111-1111-1111-111111111111"
THREAD = "pr569-dual-revision-observation"


def _dump(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _evaluate() -> dict[str, Any]:
    from backend.services.mission_composition.contracts import (
        MissionCompositionRecord,
        MissionIntent,
    )
    from backend.services.mission_composition.proposal_store import (
        clear_proposals_for_tests,
        get_proposal,
    )
    from backend.services.mission_composition.semantic_lattice.definitions import (
        build_semantic_selection as legacy_lattice_selection,
    )
    from backend.services.mission_composition.semantic_lattice.resolver import (
        build_semantic_selection as canonical_lattice_selection,
    )
    from backend.services.mission_composition.service import MissionCompositionService

    clear_proposals_for_tests()
    service = MissionCompositionService(db=None)
    cases: dict[str, Any] = {}
    records: dict[str, Any] = {}
    for label, instruction in CASES:
        try:
            record = service.compose(
                tenant_id=TENANT,
                instruction=instruction,
                interpretation_thread_id=THREAD,
            )
            back = get_proposal(tenant_id=TENANT, proposal_id=record.proposal_id)
            payload = record.model_dump(mode="json")
            restored = MissionCompositionRecord.model_validate(payload)
            intent = record.intent
            cases[label] = {
                "status": "ok",
                "outcomes": list(intent.requested_outcomes),
                "readiness": intent.interpretation_ready,
                "readiness_reasons": list(intent.interpretation_readiness_reasons),
                "prohibitions": sorted(intent.forbidden_actions),
                "policies": {
                    "send": intent.send_policy.mode,
                    "contact": intent.contact_policy.mode,
                    "write": intent.write_policy.mode,
                    "publish": intent.publish_policy.mode,
                },
                "targets": [_dump(entity) for entity in intent.target_entities],
                "quantity": intent.requested_quantity,
                "job_assignments": sorted(assignment.job_key for assignment in record.job_assignments),
                "selected_abilities": sorted(
                    (_dump(item) for item in record.ability_selections),
                    key=lambda item: json.dumps(item, sort_keys=True),
                ),
                "allowed_actions": sorted(record.allowed_actions),
                "approval_gates": sorted(record.approval_gates),
                "proposal_status": record.proposal_status,
                "ready_to_start": record.ready_to_start,
                "missing_connections": list(record.missing_connections),
                "planned_steps": len(record.planned_steps),
                "graph_preview_present": record.task_graph_preview is not None,
                "in_memory_roundtrip": back is not None
                and back.proposal_id == record.proposal_id
                and back.model_dump(mode="json") == payload,
                "schema_roundtrip": restored.model_dump(mode="json") == payload,
            }
            if label in ("discover", "qualification", "approval", "crm_write"):
                records[label] = payload
        except Exception as exc:
            cases[label] = {"status": "error", "type": type(exc).__name__, "message": str(exc)[:400]}
    lattices: dict[str, Any] = {}
    for name, instruction, requested, selected in (
        ("prospect", "Find roofing companies in Austin", ("research_prospects",), ()),
        ("qualify", "Assess lead quality for prospects", ("qualify_prospects",), ()),
        ("tenant", "Research priority accounts in Austin", (), ()),
        ("no_job", "Research prospects", ("research_prospects",), ()),
        ("unknown", "Nonsensical spacetime entity", (), ()),
    ):
        args = {
            "instruction": instruction,
            "requested_outcomes": requested,
            "selected_job_keys": selected,
        }
        try:
            legacy = legacy_lattice_selection(**args).model_dump(mode="json")
            canonical = canonical_lattice_selection(**args).model_dump(mode="json")
            lattices[name] = {
                "status": "ok",
                "legacy_matches_canonical": legacy == canonical,
                "legacy": legacy,
                "canonical": canonical,
            }
        except Exception as exc:
            lattices[name] = {"status": "error", "type": type(exc).__name__, "message": str(exc)[:400]}
    return {
        "cases": cases,
        "records": records,
        "lattices": lattices,
        "intent_fields": sorted(MissionIntent.model_fields),
        "record_fields": sorted(MissionCompositionRecord.model_fields),
        "measurement_scope": "read_only_no_db_confirmation_or_queue",
    }


def _read_record(payload: Path) -> dict[str, Any]:
    from backend.services.mission_composition.contracts import MissionCompositionRecord

    raw = json.loads(payload.read_text(encoding="utf-8"))
    results: dict[str, Any] = {}
    for label, record in raw.items():
        try:
            restored = MissionCompositionRecord.model_validate(record)
            results[label] = {
                "readable": True,
                "proposal_status": restored.proposal_status,
                "requested_outcomes": list(restored.intent.requested_outcomes),
            }
        except Exception as exc:
            results[label] = {
                "readable": False,
                "exception": type(exc).__name__,
                "errors": [
                    {"loc": [str(segment) for segment in item["loc"]], "type": item["type"]}
                    for item in exc.errors()[:20]
                ]
                if hasattr(exc, "errors")
                else [],
            }
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("evaluate", "read"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--record-output", type=Path)
    parser.add_argument("--record-input", type=Path)
    args = parser.parse_args()
    if args.mode == "evaluate":
        report = _evaluate()
        if args.record_output is None:
            parser.error("--record-output is required for evaluate")
        args.record_output.parent.mkdir(parents=True, exist_ok=True)
        args.record_output.write_text(json.dumps(report["records"], indent=2), encoding="utf-8")
        report.pop("records")
    else:
        if args.record_input is None:
            parser.error("--record-input is required for read")
        report = _read_record(args.record_input)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    print(
        json.dumps(
            {
                "mode": args.mode,
                "output": str(args.output),
                "cases": len(report.get("cases", report)),
                "errors": [key for key, value in report.get("cases", {}).items() if value["status"] == "error"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
