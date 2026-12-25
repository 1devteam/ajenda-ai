"""Durable readback of explicitly approved, recursively acquired terminology."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.orm import sessionmaker

from backend.db.tenant_session import activate_tenant_session
from backend.domain.business_profile import BusinessProfile
from backend.domain.tenant import Tenant
from backend.repositories.business_profile_repository import BusinessProfileRepository
from backend.services.mission_composition.interpretation.entrypoint import (
    interpret_instruction_with_profile,
    reproduce_understanding,
)
from backend.services.mission_composition.plan_compiler import temporal_read_dependency
from backend.services.mission_composition.semantic_lattice.tenant_overlays import project_terminology_candidates
from tests.unit.services.test_tgse_031_recursive_learning import lessons, updates

pytestmark = pytest.mark.integration


def test_approved_recursive_knowledge_survives_new_sessions_and_retracts_on_revision(pg_engine) -> None:
    tenant_a, tenant_b = (str(uuid.uuid4()) for _ in range(2))
    factory = sessionmaker(bind=pg_engine, expire_on_commit=False)
    raw = "Read dawn compass; then inspect east beacon."
    original_rows = tuple(r.model_copy(update={"tenant_id": tenant_a}) for r in lessons())
    revised_rows = tuple(r.model_copy(update={"tenant_id": tenant_a}) for r in updates("calendar", 1))
    projection = project_terminology_candidates(original_rows, tenant_id=tenant_a, minimum_independent_sources=3)
    assert all(r.override_candidate is not None for r in projection.relations)
    with factory() as db:
        db.add_all(
            Tenant(id=uuid.UUID(t), name="Learning fixture", slug=f"learning-{t[:8]}", plan="free")
            for t in (tenant_a, tenant_b)
        )
        db.commit()

    def load_intent(tenant_id: str):
        with factory() as db:
            activate_tenant_session(db, tenant_id)
            obj = BusinessProfileRepository(db).get_active_profile_for_tenant(tenant_id=tenant_id)
            return interpret_instruction_with_profile(raw, profile=obj)[0]

    def approve(rows):
        # Fixture explicitly represents an accountable operator approval.
        # The projection does not create or update profiles automatically.
        eligible = [
            r.override_candidate.model_dump(mode="json") for r in rows.relations if r.override_candidate is not None
        ]
        with factory() as db:
            activate_tenant_session(db, tenant_a)
            repo = BusinessProfileRepository(db)
            existing = repo.get_active_profile_for_tenant(tenant_id=tenant_a)
            facts = {"semantic_terminology_overrides": eligible}
            if existing is None:
                repo.add_profile(
                    BusinessProfile(
                        tenant_id=tenant_a, approved_facts=facts, provenance={"fixture_explicit_approval": True}
                    )
                )
            else:
                existing.approved_facts = facts
                repo.update_profile(existing)
            db.commit()

    assert not load_intent(tenant_a).interpretation_ready
    approve(projection)
    learned = load_intent(tenant_a)
    assert learned.interpretation_ready
    assert temporal_read_dependency(learned) == ("email.read_messages", "ops.calendar_briefing")
    assert not load_intent(tenant_b).interpretation_ready
    revised = project_terminology_candidates(
        (*original_rows, *revised_rows), tenant_id=tenant_a, minimum_independent_sources=3
    )
    assert next(r for r in revised.relations if r.alias == "dawn compass").status == "contested"
    approve(revised)
    assert not load_intent(tenant_a).interpretation_ready
    with factory() as db:
        activate_tenant_session(db, tenant_a)
        profile = BusinessProfileRepository(db).get_active_profile_for_tenant(tenant_id=tenant_a)
        assert reproduce_understanding(learned, profile=profile) is None
        # Unaffected learned terms remain in fresh durable readback.
        unaffected = interpret_instruction_with_profile(
            "Find 3 HVAC companies in Phoenix; do not assess amber scale; do not send messages.", profile=profile
        )[0]
        assert unaffected.interpretation_ready
        assert "qualify_prospects" in unaffected.forbidden_canonical_outcomes
