import uuid

from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation
from backend.services.tools.standalone_actions import research_synthesize_report


def test_research_report_synthesizes_only_upstream_evidence() -> None:
    result = research_synthesize_report(
        ToolInvocation(
            action="research.synthesize_report",
            input={
                "objective": "Compare competitors",
                "prospects": [
                    {
                        "company": "Example",
                        "website": "https://example.test",
                        "research_summary": "Observed search summary",
                        "identity_status": "unverified",
                        "sources": ["https://example.test/source"],
                    }
                ],
            },
        ),
        ActionRuntimeContext(
            tenant_id="tenant-1",
            task_id=uuid.uuid4(),
            mission_id=uuid.uuid4(),
            worker_id="worker-1",
            lease_id="lease-1",
        ),
    )

    report = result.output["research_report"]
    assert report["comparison"][0]["summary"] == "Observed search summary"
    assert report["source_urls"] == ["https://example.test/source"]
    # No generic commercial hypotheses may be presented as sourced findings.
    assert report["market_opportunities"] == []
    assert report["result_semantics"] == "observed_candidates"
    assert "unverified" in result.limitations[0]
    assert result.records_changed == []
    assert result.evidence


def test_research_report_propagates_completed_empty_identity_reason() -> None:
    result = research_synthesize_report(
        ToolInvocation(
            action="research.synthesize_report",
            input={
                "objective": "Find Austin software companies with evidence",
                "prospects": [],
                "binding_required": True,
                "valid_empty_upstream": [
                    {
                        "classification": "valid_empty",
                        "source_action": "research.verify_public_candidates",
                        "source_task_id": str(uuid.uuid4()),
                        "reason": "all completed company pages failed verified identity requirements",
                        "evidence_coverage": "incomplete",
                    }
                ],
            },
        ),
        ActionRuntimeContext(
            tenant_id="tenant-1",
            task_id=uuid.uuid4(),
            mission_id=uuid.uuid4(),
            worker_id="worker-1",
            lease_id="lease-1",
        ),
    )
    report = result.output["research_report"]
    assert report["comparison"] == []
    assert report["candidate_count"] == 0
    assert report["market_opportunities"] == []
    assert report["result_semantics"] == "valid_empty"
    assert report["evidence_coverage"] == "incomplete"
    assert "completed company pages" in report["evidence_gaps"][0]


def test_internal_crm_report_does_not_stringify_private_or_untyped_fields() -> None:
    context = ActionRuntimeContext(
        tenant_id="tenant-1",
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="worker-1",
        lease_id="lease-1",
    )
    result = research_synthesize_report(
        ToolInvocation(
            action="research.synthesize_report",
            input={
                "objective": "Summarize stored companies",
                "source_kind": "internal_crm",
                "prospects": [
                    {
                        "id": "acct-1",
                        "source": "internal_record",
                        "company": {"private": "must-not-appear"},
                        "name": "Example HVAC",
                        "description": {"private": "must-not-appear"},
                        "product_description": {"private": "must-not-appear"},
                        "research_summary": "Stored summary",
                        "services": ["HVAC maintenance"],
                        "contacts": [{"email": "private@example.test"}],
                    }
                ],
            },
        ),
        context,
    )
    report = result.output["research_report"]
    row = report["comparison"][0]
    assert row["company"] == "Example HVAC"
    assert row["summary"] == "Stored summary"
    assert row["product_description"] == ""
    assert row["website"] is None
    assert row["identity_status"] == "stored_record"
    assert row["stored_business_information"] == {
        "services": ["HVAC maintenance"],
        "research_summary": "Stored summary",
    }
    assert "must-not-appear" not in result.model_dump_json()
    assert "private@example.test" not in result.model_dump_json()
    assert report["source_urls"] == []
    assert report["evidence_gaps"]
    assert result.records_changed == []
