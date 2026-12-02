#!/usr/bin/env python3
"""Audit-only source census for Ajenda runtime-control candidates.

Does not import application modules, mutate runtime state, or establish runtime
reachability. All findings are source-level candidates requiring owner review.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Final, Iterable

SCHEMA_VERSION: Final[int] = 1
CALL_CATEGORIES: Final[dict[str, frozenset[str]]] = {
    "task_transition": frozenset({"transition_task", "transition_lease", "transition_mission"}),
    "admission_decision": frozenset({
        "queue_task", "approve_review_and_queue", "mission_requires_clarification",
        "contains_composition_clarification", "evaluate_task", "evaluate_mission",
        "evaluate", "admit", "runtime_queue_admission_blocker",
    }),
    "queue_effect": frozenset({
        "enqueue_task", "enqueue_task_idempotent", "retry_dead_letter", "claim_task",
        "claim_existing_task", "complete_task", "cancel_task", "release_lease",
        "publish_due", "release_review_hold", "reconcile_cancelled",
    }),
    "runtime_execution": frozenset({
        "claim_next_task", "start_execution", "heartbeat", "execute", "invoke",
        "tool_invoke_handler", "complete", "mark_dead_letter", "retry_task",
    }),
    "approval_change": frozenset({
        "revoke_side_effect_approval", "ability_authorized", "side_effect_authorized",
        "manifest_governance_snapshot", "approve_task_review",
    }),
    "provider_authority": frozenset({
        "authorize", "validate_capability_action_authority", "assert_action_allowed",
        "reject_raw_secret_metadata", "resolve_runtime_credential", "_resolve_runtime_credential",
    }),
    "acceptance_evaluation": frozenset({
        "evaluate_mission_acceptance", "evaluate_deliverable_completion",
        "evaluate_runtime_artifact_completeness", "_observe_acceptance_reasons",
        "_mission_acceptance_contract", "maybe_rollup_mission_status",
        "_maybe_rollup_mission_status",
    }),
    "recovery_or_compensation": frozenset({
        "recover_expired_leases", "_reconcile_queue_processing_payloads",
        "reconcile_claimed_terminal_queue_artifact", "_reconcile_claimed_terminal_queue_artifact",
        "publish_runtime_queue_dispatches", "queue_dispatch_after_commit",
        "_schedule_after_commit", "retry", "release", "fail",
    }),
    "observer": frozenset({
        "build_mission_runtime_evidence_projection", "inspect_runtime_security",
        "observe_after_commit", "create_draft_outcome_review",
    }),
}
WRITE_FIELDS: Final[frozenset[str]] = frozenset({
    "status", "state", "requires_human_review", "metadata_json", "approval_required",
    "execution_constraints", "last_error", "next_attempt_at", "published_at",
    "cancelled_at", "attempt_count", "heartbeat_at", "holder_identity",
    "artifact_references", "completed_at", "failed_at", "revoked_at",
})
CONTRACT_KEYS: Final[frozenset[str]] = frozenset({
    "acceptance", "side_effect_authorization", "ability_authorization",
    "mission_intake", "composition", "deliverable_runtime_state",
})


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    scope: str
    category: str
    evidence_kind: str
    expression: str


class ControlVisitor(ast.NodeVisitor):
    """Record candidates with precise lexical scope; never execute the source."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.scope: list[str] = []
        self.findings: set[Finding] = set()

    def _emit(self, node: ast.AST, category: str, kind: str, expression: str) -> None:
        self.findings.add(Finding(
            self.path, getattr(node, "lineno", 0), ".".join(self.scope) or "<module>",
            category, kind, expression,
        ))

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, (ast.Attribute, ast.Name)):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
            for category, targets in CALL_CATEGORIES.items():
                if name in targets:
                    self._emit(node, category, "call", ast.unparse(node.func))
        self.generic_visit(node)

    def _write_target(self, node: ast.AST, source: ast.AST) -> None:
        if isinstance(node, ast.Attribute) and node.attr in WRITE_FIELDS:
            self._emit(source, "persistent_state_candidate", "attribute_write", ast.unparse(node))
        elif isinstance(node, ast.Subscript):
            index = node.slice
            if isinstance(index, ast.Constant) and isinstance(index.value, str):
                if index.value in WRITE_FIELDS or index.value in CONTRACT_KEYS:
                    self._emit(source, "metadata_contract_candidate", "subscript_write", ast.unparse(node))
        elif isinstance(node, (ast.Tuple, ast.List)):
            for item in node.elts:
                self._write_target(item, source)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._write_target(target, node)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._write_target(node.target, node)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self._write_target(node.target, node)
        self.generic_visit(node)


def census(root: Path, repository_root: Path | None = None) -> dict[str, object]:
    """Parse all Python sources, preserving deterministic provenance; fail on parse errors."""
    repo = repository_root or root
    if not root.is_dir():
        raise ValueError(f"source root does not exist: {root}")
    files = sorted(path for path in root.rglob("*.py") if path.is_file())
    findings: list[Finding] = []
    digests: dict[str, str] = {}
    for path in files:
        rel = path.relative_to(repo).as_posix()
        source = path.read_bytes()
        digests[rel] = hashlib.sha256(source).hexdigest()
        visitor = ControlVisitor(rel)
        visitor.visit(ast.parse(source, filename=str(path)))
        findings.extend(visitor.findings)
    findings.sort()
    categories = dict(sorted(Counter(f.category for f in findings).items()))
    return {
        "schema_version": SCHEMA_VERSION,
        "scope": "source_candidates_not_runtime_reachability_or_authority_proof",
        "file_count": len(files),
        "source_digests": dict(sorted(digests.items())),
        "finding_count": len(findings),
        "category_counts": categories,
        "category_paths": {
            category: sorted({f.path for f in findings if f.category == category})
            for category in categories
        },
        "findings": [asdict(f) for f in findings],
    }


def compare_graph_coverage(report: dict[str, object], graph: dict[str, object]) -> dict[str, object]:
    """Verify exact backend module presence, not graph-edge or runtime completeness."""
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        raise ValueError("graph must contain a nodes array")
    graph_paths = {
        node["source"]
        for node in nodes
        if isinstance(node, dict)
        and node.get("type") == "python_module"
        and isinstance(node.get("source"), str)
        and node["source"].startswith("backend/")
    }
    source_digests = report["source_digests"]
    if not isinstance(source_digests, dict):
        raise ValueError("census source_digests missing")
    scanned = set(source_digests)
    return {
        "method": "exact_backend_python_source_presence_only",
        "matched_count": len(scanned & graph_paths),
        "source_missing_in_graph": sorted(scanned - graph_paths),
        "graph_missing_in_source": sorted(graph_paths - scanned),
    }


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("backend"))
    parser.add_argument("--repository-root", type=Path, default=Path("."))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--graph", type=Path)
    parser.add_argument("--require-graph-parity", action="store_true")
    args = parser.parse_args(argv)
    if args.require_graph_parity and args.graph is None:
        parser.error("--require-graph-parity requires --graph")
    report = census(args.root.resolve(), args.repository_root.resolve())
    if args.graph is not None:
        graph = json.loads(args.graph.read_text(encoding="utf-8"))
        report["graph_parity"] = compare_graph_coverage(report, graph)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Parsed {report['file_count']} Python files; found {report['finding_count']} candidate sites")
    print(json.dumps(report["category_counts"], sort_keys=True))
    if args.graph is not None:
        parity = report["graph_parity"]
        assert isinstance(parity, dict)
        print(f"GRAFT module parity: {parity['matched_count']} matched; "
              f"{len(parity['source_missing_in_graph'])} source-only; "
              f"{len(parity['graph_missing_in_source'])} graph-only")
        if args.require_graph_parity and (
            parity["source_missing_in_graph"] or parity["graph_missing_in_source"]
        ):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
