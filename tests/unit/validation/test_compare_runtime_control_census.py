"""Tests for comparison of non-authoritative source census snapshots."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/validation/compare_runtime_control_census.py"
SPEC = importlib.util.spec_from_file_location("compare_runtime_control_census", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
module = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = module
SPEC.loader.exec_module(module)


def _report(digests: dict[str, str], findings: list[dict[str, object]]) -> dict[str, object]:
    return {"schema_version": 1, "source_digests": digests, "findings": findings}


def test_source_diff_ignores_line_shifts() -> None:
    earlier = _report({"backend/a.py": "old", "backend/gone.py": "a"}, [
        {"path": "backend/a.py", "line": 6, "scope": "Worker.run", "category": "task_transition", "evidence_kind": "call", "expression": "transition_task"},
    ])
    later = _report({"backend/a.py": "new", "backend/add.py": "b"}, [
        {"path": "backend/a.py", "line": 100, "scope": "Worker.run", "category": "task_transition", "evidence_kind": "call", "expression": "transition_task"},
    ])
    diff = module.compare(earlier, later)
    assert diff["candidate_identities_unchanged_count"] == 1
    assert diff["candidate_identities_added"] == []
    assert diff["candidate_identities_removed"] == []
    assert diff["changed_source_paths"] == ["backend/a.py"]
    assert diff["later_added_source_paths"] == ["backend/add.py"]
    assert diff["later_removed_source_paths"] == ["backend/gone.py"]


def test_different_scope_requires_owner_review() -> None:
    item = {"path": "backend/a.py", "line": 1, "scope": "A.f", "category": "admission_decision", "evidence_kind": "call", "expression": "evaluate"}
    earlier = _report({"backend/a.py": "1"}, [item])
    later = _report({"backend/a.py": "2"}, [{**item, "scope": "B.f"}])
    diff = module.compare(earlier, later)
    assert len(diff["candidate_identities_removed"]) == 1
    assert len(diff["candidate_identities_added"]) == 1
    assert diff["candidate_diff_review_paths"] == ["backend/a.py"]


def test_invalid_schema_fails_closed() -> None:
    with pytest.raises(ValueError, match="schema"):
        module.compare({"schema_version": 99}, _report({}, []))


def test_repeated_identical_calls_preserve_occurrence_count() -> None:
    """Repeated invocations in one scope must not disappear in set comparison."""
    item = {"path": "backend/worker.py", "line": 8, "scope": "Worker.run",
            "category": "runtime_execution", "evidence_kind": "call",
            "expression": "self.execute"}
    earlier = _report({"backend/worker.py": "old"}, [item, {**item, "line": 9}])
    later = _report({"backend/worker.py": "new"}, [
        item, {**item, "line": 19}, {**item, "line": 20},
    ])
    diff = module.compare(earlier, later)
    assert diff["candidate_identities_unchanged_count"] == 2
    assert diff["candidate_occurrences_added_count"] == 1
    assert diff["candidate_occurrences_removed_count"] == 0
    assert diff["candidate_identities_added"][0]["occurrence_count"] == 1
    assert (
        diff["candidate_identities_unchanged_count"]
        + diff["candidate_occurrences_added_count"]
        == diff["later_candidate_count"]
    )
