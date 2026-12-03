"""Regression tests for PR569 proposal durability and cache authority.

A real SQL session must never consult process-local proposal data as an
alternative source of truth; persistence failure must not publish cache state.
"""

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy.orm import Session

from backend.repositories.mission_composition_proposal_repository import (
    MissionCompositionProposalRepository,
)
from backend.services.mission_composition.proposal_store import (
    clear_proposals_for_tests,
    get_proposal,
    put_proposal,
)
from backend.services.mission_composition.service import MissionCompositionService


def _proposal():
    return MissionCompositionService(db=None).compose(
        tenant_id="tenant-v2",
        instruction="Research three SaaS companies in Austin using public web research only.",
    )


def setup_function() -> None:
    clear_proposals_for_tests()


def teardown_function() -> None:
    clear_proposals_for_tests()


def test_failed_persistence_never_publishes_cache_only_proposal(monkeypatch) -> None:
    """Failed SQL upsert must roll back and leave no process-local proposal."""

    record = _proposal()
    clear_proposals_for_tests()

    class FailingSession:
        rolled_back = False

        def rollback(self) -> None:
            self.rolled_back = True

    def fail_upsert(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(MissionCompositionProposalRepository, "upsert", fail_upsert)
    session = FailingSession()

    assert not put_proposal(tenant_id="tenant-v2", record=record, db=session, require_durable=True)
    assert session.rolled_back
    assert get_proposal(tenant_id="tenant-v2", proposal_id=record.proposal_id) is None


def test_canonical_sql_session_never_falls_back_to_process_cache(monkeypatch) -> None:
    """Rollback/deletion in SQL must not be masked by a prior cached record."""

    record = _proposal()
    assert get_proposal(tenant_id="tenant-v2", proposal_id=record.proposal_id) is not None

    monkeypatch.setattr(MissionCompositionProposalRepository, "get", lambda self, **kwargs: None)
    with Session() as session:
        assert get_proposal(tenant_id="tenant-v2", proposal_id=record.proposal_id, db=session) is None


def test_sql_record_wins_over_stale_process_cache(monkeypatch) -> None:
    """A durable revision is the source of truth even when the cache is older."""

    stale = _proposal()
    fresh = stale.model_copy(update={"instruction": "Durably updated instruction"})
    monkeypatch.setattr(
        MissionCompositionProposalRepository,
        "get",
        lambda self, **kwargs: SimpleNamespace(record_json=fresh.model_dump(mode="json")),
    )
    with Session() as session:
        recovered = get_proposal(tenant_id="tenant-v2", proposal_id=stale.proposal_id, db=session)

    assert recovered is not None
    assert recovered.instruction == "Durably updated instruction"


def test_process_local_compatibility_cache_remains_tenant_scoped() -> None:
    """Nonpersistent preview callers must not read another tenant's draft."""

    record = _proposal()
    assert get_proposal(tenant_id="tenant-v2", proposal_id=record.proposal_id) is not None
    assert get_proposal(tenant_id="other-tenant", proposal_id=record.proposal_id) is None
