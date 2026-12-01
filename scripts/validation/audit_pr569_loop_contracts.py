"""Source-backed interpreter integration and extension-boundary audit.

Runs actual PR569 modules, checks upstream/downstream call ownership, and
exercises existing feedback guards through controlled, typed candidate inputs.
The synthetic candidates are explicitly marked as guard probes, not missions.
No execution actions, database access, credentials, or network calls.
"""
from __future__ import annotations

import ast
import json
import runpy
from pathlib import Path
from unittest.mock import patch

from backend.services.mission_composition import intent_interpreter
from backend.services.mission_composition.interpretation import feedback_loop
from backend.services.mission_composition.semantic_lattice.resolver import build_semantic_selection

ROOT = Path(__file__).resolve().parents[2]
OWNERS = {
    "feedback": "backend/services/mission_composition/interpretation/feedback_loop.py",
    "entrypoint": "backend/services/mission_composition/interpretation/entrypoint.py",
    "interpreter": "backend/services/mission_composition/intent_interpreter.py",
    "lattice": "backend/services/mission_composition/semantic_lattice/resolver.py",
    "composition": "backend/services/mission_composition/service.py",
    "jobs": "backend/services/mission_composition/capability_resolver.py",
    "planner": "backend/services/mission_composition/plan_compiler.py",
    "coverage": "backend/services/mission_composition/coverage.py",
    "epistemic": "backend/services/mission_composition/epistemic.py",
    "mission_route": "backend/api/routes/mission.py",
    "vertical_route": "backend/api/routes/vertical_ops.py",
    "ability_route": "backend/api/routes/ability_runtime.py",
}
REQUIRED_DEFINITIONS = {
    "feedback": {"interpret_with_semantic_feedback", "_semantic_outcome_feedback"},
    "entrypoint": {"interpret_instruction_with_profile", "build_objective_interpretation_snapshot"},
    "interpreter": {"interpret_instruction", "_interpret_instruction_pass"},
    "lattice": {"build_semantic_selection", "compose_components"},
    "composition": {"MissionCompositionService"},
    "jobs": {"route_jobs_for_intent", "resolve_jobs"},
    "planner": {"compile_planned_steps", "compile_job_assignments"},
    "coverage": {"assess_coverage"},
    "epistemic": {"build_epistemic_context"},
}
REQUIRED_CALLS = {
    "feedback": {"build_semantic_selection"},
    "entrypoint": {"interpret_instruction", "build_semantic_selection", "interpret_instruction_with_profile"},
    "interpreter": {"interpret_with_semantic_feedback"},
    "composition": {
        "interpret_instruction_with_profile", "assess_coverage",
        "build_epistemic_context", "route_jobs_for_intent",
        "resolve_jobs", "build_semantic_selection",
    },
    "mission_route": {"build_objective_interpretation_snapshot"},
    "vertical_route": {"build_objective_interpretation_snapshot"},
    "ability_route": {"build_objective_interpretation_snapshot"},
}
FORBIDDEN_DIRECT_IMPORT_ROOTS = (
    "backend.repositories.",
    "backend.services.mission_composition.capability_resolver",
    "backend.services.mission_composition.plan_compiler",
    "backend.services.mission_composition.service",
    "backend.services.execution",
    "backend.services.worker",
)


def source_audit() -> dict:
    findings = {}
    for owner, relative in OWNERS.items():
        path = ROOT / relative
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=relative)
        declared = {
            node.name for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        called = {
            node.func.id if isinstance(node.func, ast.Name) else node.func.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, (ast.Name, ast.Attribute))
        }
        imports = {
            node.module for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        } | {
            alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
            for alias in node.names
        }
        required_def = REQUIRED_DEFINITIONS.get(owner, set())
        required_calls = REQUIRED_CALLS.get(owner, set())
        forbidden = sorted(
            imp for imp in imports
            if owner in {"feedback", "entrypoint"} and imp.startswith(FORBIDDEN_DIRECT_IMPORT_ROOTS)
        )
        findings[owner] = {
            "path": relative,
            "total_lines": source.count("\n") + 1,
            "required_definitions_present": sorted(required_def & declared),
            "missing_definitions": sorted(required_def - declared),
            "required_calls_present": sorted(required_calls & called),
            "missing_calls": sorted(required_calls - called),
            "forbidden_direct_imports": forbidden,
            "success": not (required_def - declared or required_calls - called or forbidden),
        }
    return findings


def dependency_graph() -> dict:
    """Map concrete Python import edges touching the interpretation subsystem.

    Static imports are graph-native evidence. Dynamic imports and runtime
    dispatch remain a separate execution finding, not falsely inferred edges.
    """

    root = ROOT / "backend"
    graph: dict[str, set[str]] = {}
    python_files = sorted(root.rglob("*.py"))
    for path in python_files:
        module = ".".join(path.relative_to(ROOT).with_suffix("").parts)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        dependencies: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                dependencies.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.level == 0:
                    dependencies.add(node.module)
        graph[module] = dependencies

    owners = {
        owner: ".".join(Path(relative).with_suffix("").parts)
        for owner, relative in OWNERS.items()
    }
    incoming: dict[str, list[str]] = {}
    outgoing: dict[str, list[str]] = {}
    for owner, module in owners.items():
        incoming[owner] = sorted(
            source for source, imports in graph.items()
            if source != module and (
                module in imports or any(imp.startswith(module + ".") for imp in imports)
            )
        )
        outgoing[owner] = sorted(
            imported for imported in graph.get(module, set())
            if imported.startswith("backend.")
        )
    return {
        "scanned_python_modules": len(python_files),
        "direct_import_consumers_by_owner": incoming,
        "direct_import_dependencies_by_owner": outgoing,
        "note": "Static import graph only; lazy interpreter-to-feedback import is captured in AST, not call order",
    }


def feedback_guard_probes() -> dict:
    instruction = "Find three roofing companies in Austin."
    initial = intent_interpreter._interpret_instruction_pass(instruction)
    seed = build_semantic_selection(
        instruction=instruction, requested_outcomes=(), selected_job_keys=(),
        validate_job_bindings=False,
    )
    altered = seed.model_copy(update={"concepts": ("synthetic_probe_concept",)})

    def probe(changes: dict) -> dict:
        candidate = initial.model_copy(update=changes)
        queue = [initial, candidate]

        def injected_pass(*args: object, **kwargs: object):
            return queue.pop(0)

        with (
            patch.object(intent_interpreter, "_interpret_instruction_pass", side_effect=injected_pass),
            patch.object(feedback_loop, "build_semantic_selection", return_value=altered),
            patch.object(feedback_loop, "_semantic_outcome_feedback", return_value=frozenset()),
        ):
            final = feedback_loop.interpret_with_semantic_feedback(
                instruction, semantic_selection=seed
            )
        return {
            "decision": final.interpretation_passes[-1].decision,
            "reason": final.interpretation_passes[-1].reason,
            "stop_reason": final.interpretation_stop_reason,
        }

    rejection = probe({"requested_quantity": 7})
    approval = probe({"approval_preference": "no_review"})
    changed_requirement = probe({"context_requirements": ["unexpected_external_source"]})
    return {
        "synthetic_guard_probes_not_real_missions": True,
        "quantity_mutation": rejection,
        "quantity_protected": rejection["decision"] == "rejected",
        "approval_preference_mutation": approval,
        "approval_preference_protected": approval["decision"] == "rejected",
        "context_requirements_mutation": changed_requirement,
        "context_requirements_protected": changed_requirement["decision"] == "rejected",
    }


def main() -> int:
    structural = source_audit()
    probes = feedback_guard_probes()
    simulator = runpy.run_path(str(ROOT / "scripts/validation/simulate_pr569_interpreter_20.py"))
    scenarios = []
    for name, instruction in simulator["SCENARIOS"]:
        try:
            scenarios.append(simulator["simulate"](name, instruction))
        except Exception as exc:
            scenarios.append({"id": name, "status": "error", "error": repr(exc)})
    report = {
        "audit_scope": "PR569 interpreter integration, architecture extension contracts",
        "source_branch": "recovery/pr569-base",
        "source_functions": structural,
        "source_import_graph": dependency_graph(),
        "guard_probes": probes,
        "simulations": {
            "count": len(scenarios),
            "passed": sum(x["status"] == "pass" for x in scenarios),
            "failed": [x for x in scenarios if x["status"] != "pass"],
            "scenario_summaries": [
                {
                    "id": x["id"],
                    "status": x["status"],
                    "outcomes": x.get("final_outcomes"),
                    "job_keys": x.get("job_keys"),
                    "passes": x.get("passes"),
                    "readiness": x.get("ready"),
                    "lattice_conflicts": x.get("lattice_conflicts"),
                    "checks": x.get("checks"),
                } for x in scenarios
            ],
        },
    }
    output = ROOT / "artifacts/PR569_LOOP_INTEGRATION_AUDIT.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    print("SOURCE_EDGES", json.dumps({k: v["success"] for k,v in structural.items()}, sort_keys=True))
    print("GUARD_PROBES", json.dumps(probes, sort_keys=True))
    print("SCENARIOS", report["simulations"]["count"], report["simulations"]["passed"],
          len(report["simulations"]["failed"]))
    print("FAILED", json.dumps([x["id"] for x in report["simulations"]["failed"]]))
    # Record substantive functional gaps without obscuring source wiring failures.
    essential_checks = (
        all(item["success"] for item in structural.values())
        and probes["quantity_protected"]
        and probes["approval_preference_protected"]
        and probes["context_requirements_protected"]
        and len(scenarios) == 20
        and all(item["status"] != "error" for item in scenarios)
    )
    return 0 if essential_checks else 1


if __name__ == "__main__":
    raise SystemExit(main())
