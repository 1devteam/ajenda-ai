"""Evidence-first audit of PR569 interpreter clause-to-action scope continuity.

This observer performs no persistence, network requests, worker dispatch, or
mutation of application code. It inventories AST consumers and exercises the
real interpreter, feedback, resolver and proposal composition in-process.
Failing semantics are reported as findings, never silently counted as proofs.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
OBSERVED_FIELDS = frozenset(
    {
        "requested_outcomes",
        "target_entities",
        "interpreted_clauses",
        "semantic_units",
        "forbidden_actions",
        "forbidden_canonical_outcomes",
        "interpretation_evidence",
        "interpretation_passes",
        "constraints",
        "requested_quantity",
        "qualification_quantity",
        "send_policy",
        "write_policy",
        "approval_preference",
        "context_requirements",
        "interpretation_ready",
    }
)
CRITICAL_FUNCTIONS = frozenset(
    {
        "interpret_instruction",
        "interpret_instruction_with_profile",
        "interpret_with_semantic_feedback",
        "validated_hints",
        "route_jobs_for_intent",
        "resolve_jobs",
        "compile_planned_steps",
        "build_semantic_selection",
        "assess_coverage",
        "build_epistemic_context",
        "build_intelligence_envelope",
        "evaluate_interpretation_readiness",
    }
)
SCENARIOS: tuple[tuple[str, str], ...] = (
    ("affirmative_qualification", "Assess lead quality for roofing companies in Austin."),
    (
        "negative_then_positive_entity",
        "Do not assess lead quality for roofing companies. Assess lead quality for plumbers in Austin.",
    ),
    (
        "positive_then_negative_entity",
        "Assess lead quality for plumbers in Austin. Do not assess lead quality for roofing companies.",
    ),
    (
        "two_complete_entity_scopes",
        "Do not assess lead quality for roofing companies in Dallas. Assess lead quality for plumbers in Austin.",
    ),
    (
        "inverse_complete_entity_scopes",
        "Assess lead quality for plumbers in Austin. Do not assess lead quality for roofing companies in Dallas.",
    ),
    (
        "both_targets_positive",
        "Assess lead quality for roofing companies in Dallas. Assess lead quality for plumbers in Austin.",
    ),
    (
        "same_entity_conflict",
        "Assess lead quality for plumbers in Austin. Do not assess lead quality for plumbers in Austin.",
    ),
    ("negation_only", "Do not assess lead quality for roofing companies in Austin."),
    ("affirmative_only", "Assess lead quality for plumbers in Austin."),
    ("two_market_discoveries", "Find three roofing companies in Dallas and five plumbers in Austin."),
    ("scope_with_exception", "Research roofing companies in Dallas but only plumbers in Austin."),
    ("draft_without_send", "Draft emails for three prospects in Austin. Do not send them."),
    ("send_conflict", "Send the emails. Do not send emails."),
    ("approval_conditional", "Prepare outreach drafts. Send only after I approve."),
    ("crm_read_only", "Review CRM records but do not modify or save them."),
    ("crm_write_with_read", "Read approved internal CRM records and save approved changes; do not send emails."),
    ("comparison", "Compare three project management software products and provide a sourced report."),
    (
        "explicit_report",
        "Find five roofing companies in Austin, assess lead quality, and produce an evidence-backed report.",
    ),
    ("explicit_quantity", "Find three plumbers in Austin and score the strongest two prospects."),
    ("public_contacts", "Research companies in Austin and observe public contact details; do not contact anyone."),
)


def _static_inventory() -> dict[str, Any]:
    """Extract exact AST field references and named call sites from production code."""
    files: list[str] = []
    field_uses: dict[str, list[dict[str, Any]]] = defaultdict(list)
    function_calls: dict[str, list[dict[str, Any]]] = defaultdict(list)
    parse_errors: list[dict[str, str]] = []
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        try:
            root = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        except (UnicodeError, SyntaxError) as exc:
            parse_errors.append({"file": relative, "error": type(exc).__name__})
            continue
        files.append(relative)
        for node in ast.walk(root):
            if isinstance(node, ast.Attribute) and node.attr in OBSERVED_FIELDS:
                usage = "write" if isinstance(node.ctx, (ast.Store, ast.Del)) else "read"
                field_uses[node.attr].append({"file": relative, "line": node.lineno, "usage": usage})
            if isinstance(node, ast.Call):
                method = (
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else (node.func.attr if isinstance(node.func, ast.Attribute) else None)
                )
                if method in CRITICAL_FUNCTIONS:
                    function_calls[method].append({"file": relative, "line": node.lineno})
    return {
        "production_python_modules": len(files),
        "syntax_parse_errors": parse_errors,
        "field_references": {
            key: {"total": len(values), "files": sorted({item["file"] for item in values}), "sites": values}
            for key, values in sorted(field_uses.items())
        },
        "named_calls": {key: {"total": len(values), "sites": values} for key, values in sorted(function_calls.items())},
    }


def _case(name: str, instruction: str) -> dict[str, Any]:
    """Record real typed source, feedback, composition and read models."""
    from backend.services.mission_composition.contracts import MissionIntent
    from backend.services.mission_composition.intent_interpreter import (
        _extract_target_entities,
        _segment_clauses,
        interpret_instruction,
    )
    from backend.services.mission_composition.service import MissionCompositionService

    intent = interpret_instruction(instruction)
    replay = interpret_instruction(instruction)
    record = MissionCompositionService(db=None).compose(
        tenant_id="11111111-1111-1111-1111-111111111111",
        instruction=instruction,
        interpretation_thread_id="pr569-relational-observer",
    )
    clauses = _segment_clauses(instruction)
    per_clause = []
    for index, clause in enumerate(clauses):
        entities = _extract_target_entities(clause)
        per_clause.append(
            {
                "clause_id": f"c{index}",
                "text": clause,
                "extractable_entities": [item.model_dump(mode="json") for item in entities],
            }
        )
    return {
        "id": name,
        "status": "observed",
        "input": instruction,
        "clauses": [item.model_dump(mode="json") for item in intent.interpreted_clauses],
        "source_clauses": per_clause,
        "target_entities": [item.model_dump(mode="json") for item in intent.target_entities],
        "requested_outcomes": list(intent.requested_outcomes),
        "forbidden_canonical_outcomes": list(intent.forbidden_canonical_outcomes),
        "forbidden_actions": list(intent.effective_forbidden_actions()),
        "interpretation_ready": intent.interpretation_ready,
        "interpretation_readiness_reasons": list(intent.interpretation_readiness_reasons),
        "pass_trace": [item.model_dump(mode="json") for item in intent.interpretation_passes],
        "selected_jobs": sorted(item.job_key for item in record.job_assignments),
        "selected_actions": sorted(record.allowed_actions),
        "ready_to_start": record.ready_to_start,
        "proposal_status": record.proposal_status,
        "typed_roundtrip": MissionIntent.model_validate(intent.model_dump(mode="json")) == intent,
        "deterministic": replay == intent,
        "no_diagnostic_authority": record.intelligence_envelope.authority_class == "read_model"
        if record.intelligence_envelope is not None
        else True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    from backend.services.mission_composition.contracts import InterpretedClause, MissionIntent
    from backend.services.mission_composition.interpretation.feedback_contract import FeedbackProposal

    data: dict[str, Any] = {
        "schema": {
            "MissionIntent_fields": sorted(MissionIntent.model_fields),
            "InterpretedClause_fields": sorted(InterpretedClause.model_fields),
            "FeedbackProposal_fields": sorted(FeedbackProposal.model_fields),
            "source_relationship_binding_present": any(
                name in MissionIntent.model_fields
                for name in ("outcome_scope_bindings", "scoped_actions", "clause_entity_bindings")
            ),
            "clause_target_binding_present": any(
                name in InterpretedClause.model_fields
                for name in ("target_entity_ids", "target_entity_indices", "target_bindings", "scope_reference")
            ),
        },
        "inventory": _static_inventory(),
        "cases": [],
    }
    for name, instruction in SCENARIOS:
        try:
            result = _case(name, instruction)
        except Exception as exc:
            result = {"id": name, "status": "error", "error_type": type(exc).__name__, "error": str(exc)[:500]}
        data["cases"].append(result)
        print(
            "RELATION_CASE",
            json.dumps(
                {
                    "id": name,
                    "status": result["status"],
                    "outcomes": result.get("requested_outcomes"),
                    "entities": result.get("target_entities"),
                    "ready": result.get("interpretation_ready"),
                    "jobs": result.get("selected_jobs"),
                },
                sort_keys=True,
            ),
            flush=True,
        )
    errors = [case for case in data["cases"] if case["status"] == "error"]
    invariants_failed = [
        case["id"]
        for case in data["cases"]
        if case["status"] != "error"
        and not (case["typed_roundtrip"] and case["deterministic"] and case["no_diagnostic_authority"])
    ]
    data["summary"] = {
        "case_count": len(data["cases"]),
        "runtime_errors": [{"id": c["id"], "error": c["error"]} for c in errors],
        "invariant_failures": invariants_failed,
        "known_structural_gap": (
            not data["schema"]["source_relationship_binding_present"]
            and not data["schema"]["clause_target_binding_present"]
        ),
        "audit_exercises_external_runtime": False,
        "interpretation_composition_parity_proven": False,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    print("RELATION_SUMMARY", json.dumps(data["summary"], sort_keys=True), flush=True)
    print(
        "FIELD_CONSUMERS",
        json.dumps(
            {
                k: {"total": v["total"], "files": len(v["files"])}
                for k, v in data["inventory"]["field_references"].items()
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return 1 if errors or invariants_failed or data["inventory"]["syntax_parse_errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
