"""Read-only information continuity diagnostics; no fulfillment or learning authority."""

from __future__ import annotations

import hashlib
from typing import Any


def mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def rows(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def observe_information(metadata: dict[str, Any], tasks: list[dict[str, Any]], status: str | None) -> dict[str, Any]:
    """Compare persisted declarations with receipts, never infer missing semantic facts."""
    intake = mapping(metadata.get("mission_intake"))
    composition = mapping(mapping(intake.get("context")).get("composition"))
    envelope = mapping(composition.get("intelligence_envelope"))
    instruction = composition.get("instruction")
    findings = []

    def finding(code: str, reference: str) -> None:
        findings.append({"code": code, "reference": reference})

    digest = hashlib.sha256(instruction.encode()).hexdigest() if isinstance(instruction, str) else None
    declared_digest = envelope.get("instruction_sha256")
    if digest and declared_digest and digest != declared_digest:
        finding("instruction_digest_mismatch", "mission_intake.context.composition")
    by_node: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        if task.get("node_key"):
            by_node.setdefault(task["node_key"], []).append(task)
    links = []
    for task in tasks:
        tid = task["task_id"]
        receipt = mapping(task.get("binding_observation"))
        for binding in rows(task.get("input_bindings")):
            if not isinstance(binding, dict):
                continue
            source = binding.get("from_step")
            path = binding.get("output_path")
            candidates = by_node.get(source, []) if isinstance(source, str) else []
            key = path[2:] if isinstance(path, str) and path.startswith("$.") else None
            # Only exact top-level output paths are resolved; nested paths remain unknown.
            if key and ("." in key or "[" in key):
                key = None
            applied = [
                r
                for r in rows(receipt.get("bindings_applied"))
                if isinstance(r, dict)
                and all(r.get(k) == binding.get(k) for k in ("from_step", "output_path", "input_path"))
            ]
            summaries = [
                {
                    "task_id": c["task_id"],
                    "status": c.get("status"),
                    "output": mapping(c.get("output_summaries")).get(key) if key is not None else None,
                }
                for c in candidates
            ]
            links.append(
                {
                    "consumer_task_id": tid,
                    "from_step": source,
                    "output_path": path,
                    "input_path": binding.get("input_path"),
                    "producer_candidates": summaries,
                    "receipt_status": receipt.get("status", "unavailable"),
                    "matching_receipts": applied,
                    "value_continuity": "unverified",
                }
            )
            if not candidates:
                finding("producer_not_observed", tid)
            elif len(candidates) > 1:
                finding("producer_attempt_ambiguous", tid)
            if (
                len(summaries) == 1
                and summaries[0].get("status") == "completed"
                and mapping(summaries[0].get("output")).get("count") == 0
            ):
                finding("empty_upstream_output", summaries[0]["task_id"])
            if task.get("status") == "completed" and not applied:
                finding("completed_binding_not_observed", tid)
        if task.get("status") == "failed":
            finding("task_failed", tid)
    acceptance = mapping(metadata.get("acceptance"))
    if acceptance.get("status") == "met" and (
        status in {"failed", "blocked"} or any(t.get("status") == "failed" for t in tasks)
    ):
        finding("acceptance_runtime_conflict", "mission.acceptance")
    return {
        "schema_version": 1,
        "read_only": True,
        "grants_execution_authority": False,
        "instruction_sha256": digest,
        "declared_instruction_sha256": declared_digest,
        "requested_outcomes": rows(envelope.get("requested_outcomes")),
        "material_clause_ids": rows(envelope.get("material_clause_ids")),
        "expected_outputs": rows(envelope.get("expected_outputs")),
        "interpretation_evidence_count": len(rows(envelope.get("interpretation_evidence"))),
        "binding_links": links,
        "findings": findings,
        "coverage": {
            "original_intent_independent": "unobserved",
            "internal_mechanism_transformations": "unobserved",
            "bound_value_identity": "unobserved",
            "deliverable_fulfillment": "unverified",
            "learning_utilization": "unobserved",
        },
        "mission_fulfillment": "unverified",
    }
