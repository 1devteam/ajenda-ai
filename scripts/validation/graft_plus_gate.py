#!/usr/bin/env python3
"""Run Ajenda mission-contract and GRAFT+ architecture gates as one workflow."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ARTIFACT_DIR = REPO_ROOT / "artifacts"


def _save_report(report: dict[str, Any], output: Path) -> None:
    """Atomically checkpoint observed progress; never mark a running step passed."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=output.parent, prefix=f".{output.name}.", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)


def _tail(stream: Any, limit: int = 4000) -> str:
    stream.seek(0, os.SEEK_END)
    stream.seek(max(0, stream.tell() - limit))
    return stream.read().decode("utf-8", errors="replace")


def _terminate(process: subprocess.Popen[bytes]) -> None:
    """Terminate the running subprocess (its process group on POSIX)."""
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        process.wait()
    except ProcessLookupError:
        process.wait()


def _run(
    label: str,
    command: list[str],
    *,
    report: dict[str, Any],
    output: Path,
    heartbeat_seconds: float = 30.0,
) -> dict[str, Any]:
    """Persist the running step before spawn and preserve completion or interruption."""
    step: dict[str, Any] = {
        "label": label,
        "command": command,
        "status": "running",
        "returncode": None,
        "stdout_tail": "",
        "stderr_tail": "",
        "elapsed_seconds": 0.0,
    }
    report["steps"].append(step)
    report["status"] = "incomplete"
    _save_report(report, output)
    print(f"GRAFT+ starting {label}: {' '.join(command)}", flush=True)
    began = time.monotonic()
    try:
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            process: subprocess.Popen[bytes] | None = None
            try:
                process = subprocess.Popen(
                    command, cwd=REPO_ROOT, stdout=out, stderr=err, start_new_session=os.name == "posix"
                )
                while True:
                    try:
                        step["returncode"] = process.wait(timeout=heartbeat_seconds)
                        break
                    except subprocess.TimeoutExpired:
                        step["elapsed_seconds"] = round(time.monotonic() - began, 3)
                        _save_report(report, output)
                        print(f"GRAFT+ still running {label} ({step['elapsed_seconds']}s)", flush=True)
            finally:
                if process is not None:
                    _terminate(process)
                    step["returncode"] = process.returncode
                step["stdout_tail"] = _tail(out)
                step["stderr_tail"] = _tail(err)
        step["status"] = "passed" if step["returncode"] == 0 else "failed"
    except BaseException as exc:
        step["status"] = "interrupted" if isinstance(exc, (KeyboardInterrupt, SystemExit)) else "failed"
        step["error"] = f"{type(exc).__name__}: {exc}"
        report["status"] = "incomplete"
        raise
    finally:
        step["elapsed_seconds"] = round(time.monotonic() - began, 3)
        _save_report(report, output)
        print(f"GRAFT+ {label}: {step['status']} (exit={step['returncode']})", flush=True)
        if step["status"] != "passed":
            for key in ("stderr_tail", "stdout_tail"):
                if step[key]:
                    print(step[key], file=sys.stderr, flush=True)
    return step


def _interrupt(signum: int, _frame: Any) -> None:
    raise KeyboardInterrupt(f"signal {signum} received")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", default="HEAD^", help="Git ref used for impact comparison")
    parser.add_argument("--head-ref", default="HEAD", help="Git ref used for impact comparison")
    parser.add_argument("--output", type=Path, default=ARTIFACT_DIR / "graft-plus-gate.json")
    parser.add_argument("--skip-graph-tests", action="store_true", help="Skip the graph validator test suite")
    args = parser.parse_args()
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    steps: list[dict[str, Any]] = []
    report = {
        "schema_version": 1,
        "workflow": "mission-contract -> GRAFT1st/lifecycle reconciliation -> GRAFT+ graph -> impact -> proof -> completeness -> decision",
        "base_ref": args.base_ref,
        "head_ref": args.head_ref,
        "graph_tests_requested": not args.skip_graph_tests,
        "status": "incomplete",
        "steps": steps,
        "artifacts": [
            "artifacts/mission-contract-gate.json",
            "docs/architecture/dependency-graph.v1.json",
            "artifacts/graph-impact-report.json",
            "artifacts/graph-proof-manifest.json",
            "artifacts/graph-completeness-report.json",
            "artifacts/graph-architecture-decision.json",
        ],
    }
    _save_report(report, args.output)
    run = partial(_run, report=report, output=args.output)
    previous_sigterm = signal.signal(signal.SIGTERM, _interrupt)
    try:
        run("mission-contract-gate", [sys.executable, "scripts/validation/mission_contract_gate.py"])
        run(
            "graft1st-reconciliation-and-lifecycle",
            [
                sys.executable,
                "scripts/validation/graft_plus_graft1st_reconciliation_check.py",
            ],
        )
        run("build-canonical-graph", [sys.executable, "scripts/validation/build_dependency_graph.py"])
        run("graft-admission-and-drift-controls", [sys.executable, "scripts/validation/graft_drift_controls.py"])
        if not args.skip_graph_tests:
            run(
                "graph-validator-tests",
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "tests/unit/validation/test_build_dependency_graph.py",
                    "tests/unit/validation/test_graph_function_inventory.py",
                    "tests/unit/validation/test_graft_plus_gate_diagnostics.py",
                    "tests/unit/validation/test_graph_impact_analysis.py",
                    "tests/unit/validation/test_graph_proof_selection.py",
                    "tests/unit/validation/test_graph_completeness_audit.py",
                    "tests/unit/validation/test_graph_architecture_decision.py",
                    "tests/unit/validation/test_graph_runtime_impact.py",
                    "tests/unit/validation/test_mission_verification_portfolio.py",
                ],
            )
        run(
            "impact-analysis",
            [
                sys.executable,
                "scripts/validation/graph_impact_analysis.py",
                "--base-ref",
                args.base_ref,
                "--head-ref",
                args.head_ref,
                "--json",
                "--output",
                "artifacts/graph-impact-report.json",
            ],
        )
        run(
            "proof-selection",
            [
                sys.executable,
                "scripts/validation/graph_proof_selection.py",
                "--impact-report",
                "artifacts/graph-impact-report.json",
                "--json",
                "--output",
                "artifacts/graph-proof-manifest.json",
            ],
        )
        run(
            "completeness-audit",
            [
                sys.executable,
                "scripts/validation/graph_completeness_audit.py",
                "--json",
                "--output",
                "artifacts/graph-completeness-report.json",
            ],
        )
        run(
            "architecture-decision",
            [
                sys.executable,
                "scripts/validation/graph_architecture_decision.py",
                "--impact-report",
                "artifacts/graph-impact-report.json",
                "--proof-manifest",
                "artifacts/graph-proof-manifest.json",
                "--completeness-report",
                "artifacts/graph-completeness-report.json",
                "--json",
                "--output",
                "artifacts/graph-architecture-decision.json",
            ],
        )
    except KeyboardInterrupt:
        _save_report(report, args.output)
        return 130
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
    report["status"] = "passed" if all(step["status"] == "passed" for step in steps) else "failed"
    _save_report(report, args.output)
    print(
        f"GRAFT+ gate: {report['status']} ({sum(step['status'] == 'passed' for step in steps)}/{len(steps)} steps passed)"
    )
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
