"""Prevent a diagnostic graph from becoming a mission-runtime gate.

GRAFT+ may observe and select proofs; admission must use the established
composition, graph-materialization and runtime-authority owners.
"""

from __future__ import annotations

import ast
from pathlib import Path

MISSION_ROUTE = Path(__file__).resolve().parents[3] / "backend" / "api" / "routes" / "mission.py"


def test_mission_admission_has_no_graft_runtime_veto() -> None:
    """No graph diagnostic may make the HTTP admission decision."""

    source = MISSION_ROUTE.read_text(encoding="utf-8")
    module = ast.parse(source)

    forbidden_names = {"evaluate_admission_integrity"}
    assert "GRAFT runtime admission blocked" not in source

    for node in ast.walk(module):
        if isinstance(node, ast.ImportFrom):
            assert node.module != "backend.services.mission_graph_integrity"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in forbidden_names


def test_mission_graph_admission_still_enforces_existing_owner_guards() -> None:
    """Removing GRAFT veto does not remove graph/review admission checks."""

    module = ast.parse(MISSION_ROUTE.read_text(encoding="utf-8"))
    admission = next(
        node
        for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "admit_mission_graph_to_runtime"
    )
    body = ast.get_source_segment(MISSION_ROUTE.read_text(encoding="utf-8"), admission)
    assert body is not None
    assert "materialization graph reference does not match current task graph" in body
    assert "rejected outcome review blocks runtime admission" in body
