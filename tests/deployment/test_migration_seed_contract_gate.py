from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

CI_WORKFLOW = Path(".github/workflows/ci.yml")
PR_TEMPLATE = Path(".github/pull_request_template.md")
PROJECT_SPEC = Path("PROJECT_SPEC.md")


def test_lint_job_runs_migration_seed_contract_sentinel() -> None:
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "Migration seed contract sentinel" in workflow
    assert "python scripts/validation/migration_seed_contract_check.py" in workflow
    assert "ruff check backend/ tests/ scripts/validation/" in workflow
    assert "ruff format --check backend/ tests/ scripts/validation/" in workflow


def test_schema_seed_pr_checklist_requires_parity_and_rls_residue_proof() -> None:
    template = PR_TEMPLATE.read_text(encoding="utf-8")

    assert "Schema/data seed changes prove JSONB seed-shape parity with API/domain contracts" in template
    assert "RLS-backed seed migrations prove same-role downgrade behavior and no temporary policy residue" in template
    assert "JSONB seed-shape" in template
    assert "temporary RLS policy residue checks" in template


def test_project_spec_requires_seed_shape_and_rls_lifecycle_proof() -> None:
    spec = PROJECT_SPEC.read_text(encoding="utf-8")

    assert "Seeded JSONB data that is API-visible or domain-contract-visible" in spec
    assert "shape parity with the API/domain contract" in spec
    assert "RLS-protected seed migrations" in spec
    assert "leave no temporary policy residue" in spec


def test_ci_reuses_local_migration_safety_gate() -> None:
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "migration-safety:" in workflow
    assert "name: Migration Round-Trip" in workflow
    assert "bash scripts/run_ci_parity.sh --migration-only" in workflow
    assert "run: alembic downgrade base" not in workflow


@pytest.mark.parametrize("outcome", ["pass", "skip", "failure", "error", "missing", "nonzero"])
def test_migration_safety_gate_rejects_incomplete_real_proof(tmp_path: Path, outcome: str) -> None:
    """Exercise the shell gate's result handling without claiming PostgreSQL evidence."""
    python = tmp_path / "python"
    python.write_text(
        f"#!{sys.executable}\n"
        + """import os
import pathlib
import sys

if sys.argv[1:3] == ["-m", "pytest"]:
    outcome = os.environ["MOCK_MIGRATION_OUTCOME"]
    assert sys.argv[sys.argv.index("-m", 3) + 1] == "integration and not live"
    if outcome == "nonzero":
        raise SystemExit(1)
    path = next(arg.split("=", 1)[1] for arg in sys.argv[3:] if arg.startswith("--junitxml="))
    cases = ['<testcase name="test%d"/>' % index for index in range(3)]
    if outcome in {"skip", "failure", "error"}:
        tag = "skipped" if outcome == "skip" else outcome
        cases[1] = f'<testcase name="test1"><{tag}/></testcase>'
    elif outcome == "missing":
        cases.pop()
    pathlib.Path(path).write_text("<testsuite>" + "".join(cases) + "</testsuite>")
else:
    os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
""",
        encoding="utf-8",
    )
    python.chmod(0o755)
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"], "MOCK_MIGRATION_OUTCOME": outcome}
    result = subprocess.run(
        ["bash", "scripts/run_ci_parity.sh", "--migration-only"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert (result.returncode == 0) is (outcome == "pass")


def test_ci_parity_rejects_unknown_arguments() -> None:
    result = subprocess.run(
        ["bash", "scripts/run_ci_parity.sh", "--unknown"],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 2
