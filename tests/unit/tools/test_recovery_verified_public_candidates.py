"""Contract tests for verified company identities as a separate public-read result."""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from backend.services.internet.contracts import PageSnapshot
from backend.services.internet.modes import InternetAccessMode
from backend.services.tools.action_registry import get_default_action_registry
from backend.services.tools.schemas import (
    ActionRuntimeContext,
    ResearchVerifyPublicCandidatesInput,
    ToolInvocation,
)


def _context() -> ActionRuntimeContext:
    return ActionRuntimeContext(
        tenant_id="tenant-public-verifier",
        task_id=uuid.uuid4(),
        mission_id=uuid.uuid4(),
        worker_id="worker-public-verifier",
        lease_id="lease-public-verifier",
    )


def _candidate() -> dict[str, object]:
    return {
        "company": "Austin Build Software",
        "domain": "austinbuild.example",
        "website": "https://austinbuild.example",
        "industry": "software development",
        "location": "Austin",
        "research_summary": "Austin Build Software builds software in Austin.",
        "sources": ["https://austinbuild.example"],
    }


def _page(*, directory: bool = False) -> PageSnapshot:
    return PageSnapshot(
        url="https://directory.example" if directory else "https://austinbuild.example",
        real=True,
        status_code=200,
        title="Austin Build Software — Software Development Austin",
        text_preview=(
            "Austin Build Software provides software development in Austin, Texas. Contact team@austinbuild.example."
        ),
        body_preview="Software development company based in Austin Texas.",
        access_mode=InternetAccessMode.PAGE_READ,
        browser_ready=False,
    )


def _invoke(*, directory: bool = False) -> object:
    registry = get_default_action_registry(rebuild=True)
    with patch(
        "backend.services.tools.web_actions.fetch_public_page",
        return_value=_page(directory=directory),
    ):
        return registry.invoke(
            ToolInvocation(
                action="research.verify_public_candidates",
                input={
                    "prospects": [_candidate()],
                    "requested_quantity": 1,
                    "binding_required": True,
                    "collect_contacts": False,
                    "context": {
                        "industry": "software development",
                        "location": "Austin",
                        "source": "public_search",
                    },
                },
            ),
            _context(),
        )


def test_registered_verifier_accepts_company_without_collecting_contacts() -> None:
    result = _invoke()
    assert result.action == "research.verify_public_candidates"
    assert result.side_effect_class.value == "external_read"
    assert result.output["accept_met"] is True
    assert result.output["observed_count"] == 1
    assert result.output["observed_contacts"] == []
    assert len(result.output["verified_prospect_candidates"]) == 1
    assert result.output["verified_prospect_candidates"][0]["identity_status"] == "verified"
    assert result.evidence[0].action_name == "research.verify_public_candidates"
    assert result.evidence[0].lineage is not None


def test_verifier_rejects_directory_publisher_as_company_identity() -> None:
    registry = get_default_action_registry(rebuild=True)
    candidate = {**_candidate(), "domain": "directory.example", "website": "https://directory.example"}
    with patch("backend.services.tools.web_actions.fetch_public_page", return_value=_page(directory=True)):
        result = registry.invoke(
            ToolInvocation(
                action="research.verify_public_candidates",
                input={
                    "prospects": [candidate],
                    "requested_quantity": 1,
                    "collect_contacts": False,
                    "context": {"industry": "software development", "location": "Austin"},
                },
            ),
            _context(),
        )
    assert result.output["accept_met"] is False
    assert result.output["verified_prospect_candidates"] == []
    assert result.output["observed_contacts"] == []
    assert result.output["valid_empty_result"] is not None


def test_verifier_schema_cannot_enable_contact_collection_or_exceed_cap() -> None:
    with pytest.raises(ValidationError):
        ResearchVerifyPublicCandidatesInput.model_validate({"collect_contacts": True})
    with pytest.raises(ValidationError):
        ResearchVerifyPublicCandidatesInput.model_validate(
            {
                "requested_quantity": 1,
                "minimum_verified_quantity": 2,
            }
        )


def test_fixture_identity_only_does_not_invent_real_source_or_contact() -> None:
    registry = get_default_action_registry(rebuild=True)
    result = registry.invoke(
        ToolInvocation(
            action="research.verify_public_candidates",
            input={
                "prospects": [
                    {
                        "company": "Fixture Software",
                        "prospect_id": "fixture-1",
                        "industry": "software development",
                        "location": "Austin",
                    }
                ],
                "requested_quantity": 1,
                "collect_contacts": False,
                "local_fixture_only": True,
                "context": {"location": "Austin", "source": "local_fixture"},
            },
        ),
        _context(),
    )
    assert result.output["accept_met"] is True
    assert result.output["real"] is False
    assert result.output["observed_contacts"] == []
    assert result.output["verified_prospect_candidates"][0]["identity_status"] == "verified"


def test_completed_empty_discovery_is_attributed_but_not_accepted_as_verified_company() -> None:
    registry = get_default_action_registry(rebuild=True)
    source_task_id = str(uuid.uuid4())
    result = registry.invoke(
        ToolInvocation(
            action="research.verify_public_candidates",
            input={
                "prospects": [],
                "requested_quantity": 2,
                "binding_required": True,
                "collect_contacts": False,
                "context": {
                    "location": "Austin",
                    "source": "public_search",
                    "valid_empty_upstream": [
                        {
                            "classification": "valid_empty",
                            "source_task_id": source_task_id,
                            "source_action": "web.research",
                            "reason": "completed search found no company sources",
                        }
                    ],
                },
            },
        ),
        _context(),
    )
    assert result.output["accept_met"] is False
    assert result.output["verified_prospect_candidates"] == []
    assert result.output["valid_empty_result"]["source_task_id"] == source_task_id
    assert result.output["observed_contacts"] == []


def test_empty_verifier_input_without_producer_evidence_fails_closed() -> None:
    registry = get_default_action_registry(rebuild=True)
    with pytest.raises(ValueError, match="requires bound prospect_candidates"):
        registry.invoke(
            ToolInvocation(
                action="research.verify_public_candidates",
                input={
                    "prospects": [],
                    "requested_quantity": 2,
                    "binding_required": True,
                    "collect_contacts": False,
                    "context": {"location": "Austin"},
                },
            ),
            _context(),
        )


@pytest.mark.parametrize("count", [1, 2, 3, 5])
def test_verified_fallback_selects_up_to_target(count: int) -> None:
    """Exercise the actual verifier with varied deterministic public observations."""
    from dataclasses import replace

    registry = get_default_action_registry(rebuild=True)
    candidates = []
    snapshots = {}
    for index in range(count):
        company = f"Austin Build Software {index}"
        domain = f"austinbuild{index}.example"
        website = f"https://{domain}"
        candidates.append(
            {**_candidate(), "company": company, "domain": domain, "website": website, "sources": [website]}
        )
        snapshots[website] = replace(
            _page(),
            url=website,
            title=f"{company} — Software Development Austin",
            text_preview=f"{company} provides software development in Austin Texas.",
        )
    with patch(
        "backend.services.tools.web_actions.fetch_public_page",
        side_effect=lambda url_or_domain, **kwargs: snapshots[url_or_domain],
    ):
        result = registry.invoke(
            ToolInvocation(
                action="research.verify_public_candidates",
                input={
                    "prospects": candidates,
                    "requested_quantity": 3,
                    "minimum_verified_quantity": 0,
                    "collect_contacts": False,
                    "context": {"industry": "software development", "location": "Austin"},
                },
            ),
            _context(),
        )
    assert result.output["accept_met"] is True
    assert result.output["observed_count"] == min(count, 3)
    assert len(result.output["verified_prospect_candidates"]) == min(count, 3)


@pytest.mark.parametrize("coverage,accepted", [("complete", True), ("incomplete", False)])
def test_verified_fallback_empty_requires_completed_source(coverage: str, accepted: bool) -> None:
    result = get_default_action_registry(rebuild=True).invoke(
        ToolInvocation(
            action="research.verify_public_candidates",
            input={
                "prospects": [],
                "requested_quantity": 3,
                "minimum_verified_quantity": 0,
                "binding_required": True,
                "collect_contacts": False,
                "context": {
                    "location": "Austin",
                    "source": "public_search",
                    "valid_empty_upstream": [
                        {
                            "classification": "valid_empty",
                            "source_task_id": "discovery",
                            "source_action": "web.research",
                            "reason": "no matching source records",
                            "evidence_coverage": coverage,
                        }
                    ],
                },
            },
        ),
        _context(),
    )
    assert result.output["accept_met"] is accepted
    assert result.output["verified_prospect_candidates"] == []
    assert bool(result.output["valid_empty_result"]) is accepted
