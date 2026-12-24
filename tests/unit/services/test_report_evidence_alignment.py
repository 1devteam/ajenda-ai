"""Acceptance must reconcile the report with the verifier's durable output."""

from types import SimpleNamespace

import pytest

from backend.services.mission_acceptance import evaluate_mission_acceptance


def _task(**output: object) -> SimpleNamespace:
    return SimpleNamespace(metadata_json={"handler_result": {"output": output}})


_A = {"company": "Alpha", "website": "https://alpha.test", "identity_status": "verified"}
_B = {"company": "Beta", "website": "https://beta.test", "identity_status": "verified"}
_CONTRACT = {"candidate_min": 2, "require_verified_identity": True, "research_report_required": True}


@pytest.mark.parametrize("promotion", [[], None, "broken", [dict(_A, identity_status="unverified")]])
def test_empty_verifier_overrides_discovery(promotion: object) -> None:
    """Even a verified-looking discovery row cannot override contrary evidence."""
    ok, reasons = evaluate_mission_acceptance(
        tasks=[_task(prospect_candidates=[_A, _B]), _task(verified_prospect_candidates=promotion)],
        contract={"candidate_min": 1, "require_verified_identity": True},
    )
    assert not ok and "produced 0" in reasons[0]


@pytest.mark.parametrize(
    "rows",
    [
        None,
        [],
        [_A],
        [_A, _A],
        [_A, dict(_B, website="https://other.test")],
        [_A, dict(_B, identity_status="unverified")],
        [_A, _B, {"company": "Unknown"}],
    ],
)
def test_report_must_reconcile(rows: object) -> None:
    """Reject absent, repeated, unverifiable and substituted report rows."""
    report = {} if rows is None else {"comparison": rows}
    ok, reasons = evaluate_mission_acceptance(
        tasks=[_task(verified_prospect_candidates=[_A, _B]), _task(research_report=report)], contract=_CONTRACT
    )
    assert not ok and any("research_report" in reason for reason in reasons)


def test_real_report_and_legacy_fallback() -> None:
    """Verify the report producer and preserve discovery-only historical records."""
    from uuid import uuid4

    from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation
    from backend.services.tools.standalone_actions import research_synthesize_report

    report = research_synthesize_report(
        ToolInvocation(
            action="research.synthesize_report", input={"objective": "Report companies", "prospects": [_B, _A]}
        ),
        ActionRuntimeContext(tenant_id="t", task_id=uuid4(), mission_id=uuid4(), worker_id="w", lease_id="l"),
    )
    for key in ("verified_prospect_candidates", "prospect_candidates"):
        assert evaluate_mission_acceptance(
            tasks=[_task(**report.output), _task(**{key: [_A, _B]})], contract=_CONTRACT
        ) == (True, [])
