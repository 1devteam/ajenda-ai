from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

VALIDATION_DIR = Path(__file__).resolve().parents[3] / "scripts" / "validation"
if str(VALIDATION_DIR) not in sys.path:
    sys.path.insert(0, str(VALIDATION_DIR))

import graph_runtime_instantiated_applicability as applicability  # noqa: E402
from build_dependency_graph import build_graph  # noqa: E402
from graph_runtime_instantiated_applicability import (  # noqa: E402
    REPO_ROOT,
    instantiate_runtime_contract_findings,
)


@pytest.fixture(scope="module")
def graph() -> dict[str, object]:
    return build_graph()


def _report(graph: dict[str, object], context: dict[str, object]) -> dict[str, object]:
    return instantiate_runtime_contract_findings(graph, context, repo_root=REPO_ROOT)


def test_resolved_crm_and_sales_contracts_have_no_runtime_binding_findings(graph: dict[str, object]) -> None:
    report = _report(
        graph,
        {
            "selected_job_keys": ["sales.research_context", "crm.pipeline_maintenance"],
            "available_inputs": ["qualified_prospects"],
            "connected_integrations": ["hubspot"],
            "action_states": {
                "sales.research_context": {"sales.research": "ready"},
                "crm.pipeline_maintenance": {"gtm.crm_upsert": "ready"},
            },
        },
    )
    assert report["metrics"]["active_violation_count"] == 0
    assert report["metrics"]["instantiated_violated_count"] == 0
    assert not any(str(item["finding_id"]).startswith("runtime-binding-gap:") for item in report["results"])


def test_catalog_only_jobs_are_not_runtime_contract_findings(graph: dict[str, object]) -> None:
    report = _report(graph, {"selected_job_keys": ["vertical.ads.v1", "vertical.code.v1"]})
    assert report["metrics"]["active_violation_count"] == 0
    assert report["metrics"]["instantiated_violated_count"] == 0


def test_report_is_non_enforcing_and_authorizes_no_runtime_repair(graph: dict[str, object]) -> None:
    report = _report(graph, {})
    assert report["schema_version"] == "1.1"
    assert report["policy"]["repair_authorization"] == "not-granted"
    assert report["policy"]["evidence_only"] is True
    assert report["policy"]["enforcement"] == "disabled"
    assert report["policy"]["indeterminate"] == "non-enforceable"
    assert report["metrics"]["active_violation_count"] == 0
    assert report["metrics"]["instantiated_violated_count"] == 0


@pytest.mark.parametrize(
    ("context", "expected_applicability", "expected_active"),
    [
        ({"selected_job_keys": ["example"], "selected_actions": {"example": "example.read"}}, "ACTIVE", True),
        ({"selected_job_keys": []}, "NOT_APPLICABLE", False),
        ({"observed_actions": ["example.read"]}, "INDETERMINATE", False),
    ],
)
def test_violation_evidence_never_grants_repair_authority(
    monkeypatch: pytest.MonkeyPatch,
    context: dict[str, Any],
    expected_applicability: str,
    expected_active: bool,
) -> None:
    finding = {
        "finding_id": "example-finding",
        "result": "VIOLATED",
        "job": "example",
        "job_maturity": "runtime_bound",
        "action": "example.read",
        "applicability": {"state": "active"},
        "dependency": {"type": "depends_on_hard"},
    }
    monkeypatch.setattr(
        applicability,
        "adjudicate_runtime_action_selection",
        lambda graph, *, repo_root: {"schema_version": "1.0", "results": [finding]},
    )
    monkeypatch.setattr(
        applicability,
        "_resolver_inventory",
        lambda repo_root: {
            "preferences": {"example": ["example.read"]},
            "action_hints": {},
            "job_hints": {},
            "source_hints": {},
        },
    )
    report = instantiate_runtime_contract_findings({}, context)
    row = report["results"][0]
    assert row["static_result"] == "VIOLATED"
    assert row["instantiated_applicability"] == expected_applicability
    assert row["active_violation"] is expected_active
    assert row["instantiated_result"] == ("VIOLATED" if expected_active else "INDETERMINATE")
    assert report["metrics"]["active_violation_count"] == int(expected_active)
    assert "repair_authorized" not in row
    assert report["policy"]["repair_authorization"] == "not-granted"
    assert report["policy"]["enforcement"] == "disabled"
    assert "active_violation" not in finding
