"""Regression tests for the non-authoritative runtime source census."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/validation/runtime_control_census.py"
SPEC = importlib.util.spec_from_file_location("runtime_control_census", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
census = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = census
SPEC.loader.exec_module(census)


def test_source_census_records_state_and_contract_mutations(tmp_path: Path) -> None:
    root = tmp_path / "backend"
    root.mkdir()
    (root / "worker.py").write_text(
        "def finish(task, service):\n"
        "    transition_task(task, 'COMPLETED')\n"
        "    task.status = 'completed'\n"
        "    task.metadata_json['acceptance'] = {'status': 'met'}\n"
        "    service.evaluate_mission_acceptance(tasks=[], contract={})\n",
        encoding="utf-8",
    )
    report = census.census(root, tmp_path)
    assert report["file_count"] == 1
    assert report["finding_count"] == 4
    assert report["category_counts"] == {
        "acceptance_evaluation": 1,
        "metadata_contract_candidate": 1,
        "persistent_state_candidate": 1,
        "task_transition": 1,
    }
    assert all(row["path"] == "backend/worker.py" for row in report["findings"])
    assert all(row["scope"] == "finish" for row in report["findings"])
    assert report == census.census(root, tmp_path)


def test_ignores_comments_and_field_reads(tmp_path: Path) -> None:
    root = tmp_path / "backend"
    root.mkdir()
    (root / "plain.py").write_text(
        "# transition_task(task, 'COMPLETED')\n"
        "def observe(task):\n"
        "    return task.status\n",
        encoding="utf-8",
    )
    assert census.census(root, tmp_path)["finding_count"] == 0


def test_malformed_source_fails_instead_of_claiming_coverage(tmp_path: Path) -> None:
    root = tmp_path / "backend"
    root.mkdir()
    (root / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(SyntaxError):
        census.census(root, tmp_path)


def test_missing_root_fails(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        census.census(tmp_path / "missing", tmp_path)


def test_graph_parity_matches_exact_python_source_files(tmp_path: Path) -> None:
    root = tmp_path / "backend"
    root.mkdir()
    (root / "module.py").write_text("def f(): pass\n", encoding="utf-8")
    report = census.census(root, tmp_path)
    graph = {"nodes": [
        {"type": "python_module", "source": "backend/module.py"},
        {"type": "python_module", "source": "backend/gone.py"},
        {"type": "frontend_component", "source": "frontend/a.tsx"},
    ]}
    parity = census.compare_graph_coverage(report, graph)
    assert parity["matched_count"] == 1
    assert parity["source_missing_in_graph"] == []
    assert parity["graph_missing_in_source"] == ["backend/gone.py"]


def test_graph_coverage_reports_unmapped_source(tmp_path: Path) -> None:
    root = tmp_path / "backend"
    root.mkdir()
    (root / "new.py").write_text("pass\n", encoding="utf-8")
    report = census.census(root, tmp_path)
    parity = census.compare_graph_coverage(report, {"nodes": []})
    assert parity["source_missing_in_graph"] == ["backend/new.py"]


def test_async_function_scope_is_traced(tmp_path: Path) -> None:
    root = tmp_path / "backend"
    root.mkdir()
    (root / "async_worker.py").write_text(
        "class Worker:\n    async def run(self, task):\n        task.status = 'done'\n",
        encoding="utf-8",
    )
    report = census.census(root, tmp_path)
    assert report["findings"][0]["scope"] == "Worker.run"
