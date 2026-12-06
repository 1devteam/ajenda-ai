from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

VALIDATION_DIR = Path(__file__).resolve().parents[3] / "scripts/validation"
if str(VALIDATION_DIR) not in sys.path:
    sys.path.insert(0, str(VALIDATION_DIR))

MODULE_PATH = VALIDATION_DIR / "graph_filesystem_projection.py"
SPEC = importlib.util.spec_from_file_location("ajenda_graph_filesystem_projection", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


@pytest.fixture(scope="module")
def artifact() -> dict:
    return MODULE.build_projection()


def test_projection_is_graph_backed_and_non_mutating(artifact: dict) -> None:
    assert artifact["artifact_kind"] == "graft_filesystem_projection"
    assert artifact["role"] == "structural_evidence"
    assert artifact["authority"] == {
        "mutates_source": False,
        "grants_execution_authority": False,
        "grants_merge_authority": False,
        "is_refactor_plan": False,
    }
    assert artifact["source_of_truth"]["graph_builder"] == "scripts/validation/build_dependency_graph.py"
    assert artifact["graph_metrics"]["node_count"] > 0
    assert artifact["graph_metrics"]["edge_count"] > 0
    assert artifact["scope"]["flat_service_file_count"] > 0
    assert artifact["scope"]["existing_anchor_package_count"] > 0
    assert artifact["flat_service_files"]


def test_projection_preserves_relationship_measurements(artifact: dict) -> None:
    assert artifact["schema_version"] == "2.0"
    assert artifact["measurement_basis"]["scores_are_heuristic"] is True
    for item in artifact["flat_service_files"]:
        assert item["source"].startswith("backend/services/")
        assert item["source"].count("/") == 2
        assert "projection" not in item
        assert "risk" in item
        for affinity in item["package_affinity"]:
            edges = [edge for edge in item["affinity_evidence"] if edge["package"] == affinity["package"]]
            assert affinity["edge_count"] == len(edges)
            assert affinity["score"] == sum(edge["weight"] for edge in edges)


def test_projection_does_not_recommend_changes(artifact: dict) -> None:
    assert "candidate_files" not in artifact
    assert "package_projection" not in artifact
    assert "next_machine_step" not in artifact
    assert all("candidate_package" not in item for item in artifact["flat_service_files"])
