"""Twenty isolated, non-executing simulations of real PR569 interpreter and downstream contracts.

No mocks, DB connections, providers, worker tasks or runtime actions. Records every
interpreter pass and downstream candidate job/lattice binding for independent review.
"""
from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

from backend.services.mission_composition.intent_interpreter import (
    _interpret_instruction_pass,
    interpret_instruction,
)
from backend.services.mission_composition.capability_resolver import route_jobs_for_intent
from backend.services.mission_composition.semantic_lattice.resolver import build_semantic_selection
from backend.services.mission_composition.contracts import MissionIntent

SCENARIOS = [
  [
    "discovery_three",
    "Find three roofing companies in Austin, Texas. Do not send email."
  ],
  [
    "qualification_feedback",
    "Assess lead quality for roofing companies in Austin."
  ],
  [
    "noun_only",
    "Review the lead quality glossary in the approved business profile."
  ],
  [
    "negative_qualification",
    "Do not assess lead quality. Research roofing companies in Austin."
  ],
  [
    "read_only_market",
    "Find five software development companies in Austin, Texas; read only, no contact, no send."
  ],
  [
    "score_prospects",
    "Research three prospects in Denver and score the prospects."
  ],
  [
    "internal_crm",
    "Read and summarize approved internal CRM records; do not update the CRM."
  ],
  [
    "hubspot_read",
    "Read HubSpot CRM records and summarize the companies, without writing changes."
  ],
  [
    "draft_no_send",
    "Draft outreach emails for three prospects. Do not send them."
  ],
  [
    "approval_required",
    "Prepare outreach drafts. Send only after my approval."
  ],
  [
    "gmail_read",
    "Read my Gmail inbox and summarize unread messages."
  ],
  [
    "calendar_read",
    "Check my calendar for meetings tomorrow."
  ],
  [
    "competitors",
    "Research competitors in Austin, Texas and produce a comparison report."
  ],
  [
    "product_comparison",
    "Compare three project management software products and provide a sourced report."
  ],
  [
    "public_contact",
    "Research companies and collect public contact details, without contacting anyone."
  ],
  [
    "write_governance",
    "Research three prospects and save approved records to CRM. Do not send emails."
  ],
  [
    "ambiguous",
    "Help me with my business."
  ],
  [
    "contradiction",
    "Send the emails. Do not send emails."
  ],
  [
    "negation_scope",
    "Do not assess lead quality for roofing companies. Assess lead quality for plumbers in Austin."
  ],
  [
    "mixed_qualification_report",
    "Find five roofing companies in Austin, assess lead quality, and produce a detailed evidence-backed report."
  ]
]

PROTECTED = (
    "target_entities", "requested_quantity", "qualification_quantity",
    "send_policy", "contact_policy", "publish_policy", "write_policy",
    "timing_constraints", "forbidden_actions", "forbidden_canonical_outcomes",
    "constraints", "contradictions",
)


def simulate(identifier: str, instruction: str) -> dict:
    base = _interpret_instruction_pass(instruction)
    final = interpret_instruction(instruction)
    replay = interpret_instruction(instruction)
    jobs = route_jobs_for_intent(final)
    selection = build_semantic_selection(
        instruction=instruction,
        requested_outcomes=final.requested_outcomes,
        selected_job_keys=[j.job_key for j in jobs],
    )
    checks = {
        "bounded_pass_count": 1 <= len(final.interpretation_passes) <= 3,
        "deterministic_replay": final == replay,
        "typed_roundtrip": MissionIntent.model_validate(final.model_dump(mode="json")) == final,
        "source_contract_preserved": all(
            getattr(base, name) == getattr(final, name) for name in PROTECTED
        ),
        "monotone_outcomes": set(base.requested_outcomes).issubset(final.requested_outcomes),
        "non_executing_semantics": selection.grants_execution_authority is False,
        "valid_stop_reason": final.interpretation_stop_reason in {
            "converged", "cycle", "rejected", "pass_limit"
        },
        "valid_pass_decisions": all(
            p.decision in {"initial", "accepted", "rejected"}
            for p in final.interpretation_passes
        ),
    }
    if identifier == "qualification_feedback":
        checks["explicit_feedback_qualification"] = (
            "qualify_prospects" in final.requested_outcomes
            and any("qualify_prospects" in p.feedback_hints for p in final.interpretation_passes)
        )
    if identifier in ("noun_only", "negative_qualification"):
        checks["no_invented_qualification"] = "qualify_prospects" not in final.requested_outcomes
    if identifier == "discovery_three":
        checks["quantity_three"] = final.requested_quantity == 3
    if identifier == "draft_no_send":
        checks["send_blocked"] = final.blocks_send()
    if identifier == "approval_required":
        checks["approval_blocks_send"] = final.blocks_send()
    if identifier == "read_only_market":
        checks["no_send"] = final.blocks_send()
    expected_outcomes = {
        "discovery_three": {"research_prospects"},
        "score_prospects": {"qualify_prospects"},
        "internal_crm": {"read_crm"},
        "hubspot_read": {"read_crm"},
        "draft_no_send": {"prepare_outreach"},
        "approval_required": {"prepare_outreach"},
        "gmail_read": {"read_email"},
        "calendar_read": {"read_calendar"},
        "competitors": {"synthesize_research_report"},
        "product_comparison": {"synthesize_research_report"},
        "public_contact": {"observe_contacts"},
        "write_governance": {"update_crm"},
        "mixed_qualification_report": {
            "research_prospects", "qualify_prospects", "synthesize_research_report"
        },
        "negation_scope": {"qualify_prospects"},
    }
    if identifier in expected_outcomes:
        checks["required_intent_preserved"] = expected_outcomes[identifier].issubset(
            final.requested_outcomes
        )
    if identifier in {"ambiguous", "contradiction"}:
        checks["not_ready_for_execution"] = final.interpretation_ready is False
    if identifier == "contradiction":
        checks["contradiction_blocks_send"] = final.blocks_send()
    return {
        "id": identifier,
        "instruction": instruction,
        "status": "pass" if all(checks.values()) else "fail",
        "checks": checks,
        "initial_outcomes": base.requested_outcomes,
        "final_outcomes": final.requested_outcomes,
        "ready": final.interpretation_ready,
        "readiness_reasons": final.interpretation_readiness_reasons,
        "stop_reason": final.interpretation_stop_reason,
        "passes": [p.model_dump(mode="json") for p in final.interpretation_passes],
        "policies": {
            "send": final.send_policy.model_dump(mode="json"),
            "contact": final.contact_policy.model_dump(mode="json"),
            "publish": final.publish_policy.model_dump(mode="json"),
            "write": final.write_policy.model_dump(mode="json"),
        },
        "target_entities": [x.model_dump(mode="json") for x in final.target_entities],
        "requested_quantity": final.requested_quantity,
        "job_keys": [j.job_key for j in jobs],
        "lattice_concepts": list(selection.concepts),
        "lattice_conflicts": list(selection.conflicts),
        "lattice_bindings": [b.model_dump(mode="json") for b in selection.bindings],
    }


def main() -> int:
    results = []
    for identifier, instruction in SCENARIOS:
        try:
            result = simulate(identifier, instruction)
        except Exception as exc:
            result = {
                "id": identifier,
                "instruction": instruction,
                "status": "error",
                "error": str(exc),
                "traceback": traceback.format_exc(),
            }
        results.append(result)
        print("SIMULATION", identifier, result["status"], json.dumps({
            k: result.get(k) for k in ("final_outcomes", "stop_reason", "job_keys", "checks", "error")
        }, sort_keys=True), flush=True)
    summary = {
        "source_ref": "recovery/pr569-base",
        "scenario_count": len(results),
        "passed": sum(r["status"] == "pass" for r in results),
        "failed": sum(r["status"] == "fail" for r in results),
        "errors": sum(r["status"] == "error" for r in results),
        "results": results,
    }
    output = Path("artifacts/pr569-interpreter-simulation-20.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("SUMMARY", json.dumps({k: v for k, v in summary.items() if k != "results"}), flush=True)
    return 0 if summary["passed"] == 20 else 1


if __name__ == "__main__":
    sys.exit(main())
