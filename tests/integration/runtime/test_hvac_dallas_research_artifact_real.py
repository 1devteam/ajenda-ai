"""Complete HVAC Dallas research must persist prospect_candidates after lease/start.

Walks the existing ladder only: compose → confirm → launch (compile, runtime
admission, task materialization, queue admission) → claim/lease → start →
dispatcher. Confirm does not execute tools. Incomplete "Find companies" stays
gaps_open and cannot confirm.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from backend.api.routes import mission as mission_module
from backend.api.routes import mission_composition as composition_module
from backend.app.dependencies.db import get_request_tenant_id, get_tenant_db_session
from backend.app.dependencies.services import get_queue_adapter
from backend.auth.principal import Principal, PrincipalType
from backend.db.tenant_session import activate_tenant_session
from backend.domain.enums import ExecutionTaskState, WorkerLeaseState
from backend.domain.execution_task import ExecutionTask
from backend.domain.tenant import Tenant
from backend.domain.worker_lease import WorkerLease
from backend.repositories.tenant_internal_record_repository import TenantInternalRecordRepository
from backend.services.execution_coordinator import ExecutionCoordinator
from backend.services.mission_composition.deliverable_runtime_artifacts import collect_materialized_artifacts
from backend.services.mission_composition.proposal_store import clear_proposals_for_tests
from backend.services.quota_enforcement import QuotaEnforcementService
from backend.services.worker_runtime_service import WorkerRuntimeService
from backend.workers.task_dispatcher import TaskDispatcher

pytestmark = pytest.mark.integration

HVAC_DALLAS = "Find 10 HVAC companies in Dallas"
HVAC_DALLAS_FIXTURE = "Find 3 HVAC companies in Dallas using local fixture data only."
INCOMPLETE = "Find companies"

_HVAC_DALLAS_ACCOUNTS = (
    ("Dallas Comfort HVAC", "dallascomfort.example"),
    ("North Texas Air Pros", "ntairpros.example"),
    ("Oak Cliff Cooling", "oakcliffcooling.example"),
    ("Plano Premier Heat", "planopremierheat.example"),
    ("Irving Climate Control", "irvingclimate.example"),
    ("Garland Air Systems", "garlandair.example"),
    ("Mesquite Mechanical HVAC", "mesquitehvac.example"),
    ("Richardson Cool Air", "richardsoncool.example"),
    ("Farmers Branch Heating", "fbheating.example"),
    ("Deep Ellum HVAC Co", "deepellumhvac.example"),
)


def _build_app(*, tenant_id: uuid.UUID, session, queue_adapter) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_principal(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.principal = Principal(
            subject_id="hvac-dallas-operator",
            tenant_id=str(tenant_id),
            principal_type=PrincipalType.USER,
            roles=("tenant_admin",),
        )
        return await call_next(request)

    app.include_router(composition_module.router, prefix="/v1")
    app.include_router(mission_module.router, prefix="/v1")

    app.dependency_overrides[get_request_tenant_id] = lambda: tenant_id
    app.dependency_overrides[get_tenant_db_session] = lambda: session
    app.dependency_overrides[get_queue_adapter] = lambda: queue_adapter
    return app


@pytest.mark.parametrize("fixture_only", [False, True], ids=["public_search", "local_fixture"])
def test_hvac_dallas_research_persists_prospect_candidates_after_start(
    pg_engine, queue_adapter, redis_client, fixture_only: bool
) -> None:
    clear_proposals_for_tests()
    tenant_id = uuid.uuid4()
    worker_id = "worker-hvac-dallas-research"
    session_factory = sessionmaker(bind=pg_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    setup = session_factory()
    try:
        activate_tenant_session(setup, str(tenant_id))
        setup.add(Tenant(id=tenant_id, name="HVAC Dallas Tenant", slug=f"hvac-{tenant_id.hex[:8]}", plan="free"))
        setup.flush()
        QuotaEnforcementService(setup).check_and_record_mission_creation(tenant_id)
        repo = TenantInternalRecordRepository(setup)
        accounts = _HVAC_DALLAS_ACCOUNTS[:3] if fixture_only else _HVAC_DALLAS_ACCOUNTS
        for index, (name, host) in enumerate(accounts, start=1):
            repo.write_record(
                tenant_id=str(tenant_id),
                record_type="account",
                record_id=f"hvac-dallas-{index}",
                data={
                    "name": name if fixture_only else f"Tenant-only {name}",
                    "source": "local_fixture" if fixture_only else "tenant_record",
                    "industry": "HVAC",
                    "location": "Dallas",
                    "website": f"https://{host}",
                    "product_description": f"{name} provides HVAC service in Dallas.",
                    "research_summary": f"{name} is an HVAC company in Dallas.",
                    "sources": [f"https://{host}"],
                },
            )
        setup.commit()

        app = _build_app(tenant_id=tenant_id, session=setup, queue_adapter=queue_adapter)
        with (
            patch.object(composition_module, "require_route_permission", return_value=None),
            patch.object(mission_module, "require_route_permission", return_value=None),
        ):
            client = TestClient(app, raise_server_exceptions=False)

            incomplete = client.post("/v1/missions/compose", json={"instruction": INCOMPLETE})
            assert incomplete.status_code == 200, incomplete.text
            incomplete_body = incomplete.json()
            assert incomplete_body["proposal_status"] == "gaps_open"
            assert incomplete_body["ready_to_start"] is False
            assert "research.discover_prospects" in (
                incomplete_body.get("composition", {}).get("intelligence_envelope", {}) or {}
            ).get("named_job_keys", [])
            blocked = client.post(
                f"/v1/missions/proposals/{incomplete_body['proposal_id']}/confirm",
                json={"composition": incomplete_body["composition"]},
            )
            assert blocked.status_code == 422, blocked.text
            assert blocked.json()["detail"]["code"] in {"PROPOSAL_NOT_READY", "NO_RUNTIME_ACTIONS"}

            compose = client.post(
                "/v1/missions/compose", json={"instruction": HVAC_DALLAS_FIXTURE if fixture_only else HVAC_DALLAS}
            )
            assert compose.status_code == 200, compose.text
            composed = compose.json()
            assert composed["proposal_status"] == "proposal_ready"
            assert composed["ready_to_start"] is True
            envelope = composed.get("composition", {}).get("intelligence_envelope") or {}
            assert "research.discover_prospects" in envelope.get("named_job_keys", [])
            queries = [step.get("tool_input", {}).get("query") for step in composed.get("planned_steps") or []]
            assert queries
            assert all(query != "companies" for query in queries)
            assert any(isinstance(query, str) and "HVAC" in query and "Dallas" in query for query in queries)

            confirm = client.post(
                f"/v1/missions/proposals/{composed['proposal_id']}/confirm",
                json={"composition": composed["composition"]},
            )
            assert confirm.status_code == 200, confirm.text
            confirmed = confirm.json()
            assert confirmed["runtime_queued"] is False
            assert confirmed["grants_execution_authority"] is False
            mission_id = confirmed["mission_id"]

            launch = client.post(f"/v1/missions/{mission_id}/launch")
            assert launch.status_code == 200, launch.text
            launched = launch.json()
            assert launched["compile_status"] == "ready"
            assert isinstance(launched["runtime_admitted"], bool)
        setup.commit()
        tasks = list(
            setup.scalars(
                select(ExecutionTask).where(
                    ExecutionTask.tenant_id == str(tenant_id),
                    ExecutionTask.mission_id == uuid.UUID(mission_id),
                )
            ).all()
        )
        source_task = next(
            task for task in tasks if (task.metadata_json.get("tool_invocation") or {}).get("action") == "web.research"
        )
        task_id = source_task.id
        invocation = source_task.metadata_json["tool_invocation"]
        assert invocation["input"]["local_fixture_only"] is fixture_only
        assert invocation["input"]["include_public_search"] is not fixture_only
        assert bool(invocation["input"].get("public_only")) is not fixture_only
        if fixture_only:
            # Local fixture research still requires independent manifest review.
            assert source_task.status == ExecutionTaskState.PENDING_REVIEW.value
            approved = ExecutionCoordinator(setup, queue_adapter).approve_review_and_queue(
                tenant_id=str(tenant_id),
                task_id=task_id,
                actor="hvac-fixture-reviewer",
                approval_expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
            assert approved.ok, approved
        else:
            # A credential-free, public-only read may queue without a human grant.
            assert source_task.status == ExecutionTaskState.QUEUED.value
            assert source_task.requires_human_review is False
            assert invocation.get("credential_reference") is None
            assert source_task.metadata_json.get("credential_reference") is None
        setup.commit()
        assert queue_adapter.pending_depth(tenant_id=str(tenant_id)) >= 1

        runtime = WorkerRuntimeService(setup, queue_adapter)
        claimed = None
        for _ in range(10):
            candidate = runtime.claim_next_task(tenant_id=str(tenant_id), worker_id=worker_id)
            if candidate is None:
                continue  # a dependent may be deferred ahead of the source
            assert candidate.id == task_id
            claimed = candidate
            break
        assert claimed is not None
        constraints = claimed.metadata_json.get("execution_constraints") or {}
        if fixture_only:
            assert constraints["ability_authorization"]["approved_by"] == "hvac-fixture-reviewer"
        else:
            assert not constraints.get("ability_authorization")
            assert not constraints.get("side_effect_authorization")
        lease_id = uuid.UUID(str(claimed.metadata_json["worker_lease_id"]))
        runtime.heartbeat(tenant_id=str(tenant_id), lease_id=lease_id, worker_id=worker_id)
        runtime.start_execution(tenant_id=str(tenant_id), lease_id=lease_id, worker_id=worker_id)
        setup.commit()
    finally:
        setup.close()

    # Substitute only the public provider boundary, not the handler, queue,
    # evidence or artifact machinery. Public search hits aren't verified identities.
    public_results = [
        {"title": name, "url": f"https://{host}", "snippet": f"{name} provides HVAC services in Dallas."}
        for name, host in _HVAC_DALLAS_ACCOUNTS
    ]
    with patch(
        "backend.services.tools.standalone_actions._fetch_public_search",
        return_value={"provider": "serpapi", "real": True, "results": public_results},
    ) as public_search:
        TaskDispatcher(
            session_factory=session_factory,
            queue=queue_adapter,
            worker_id=worker_id,
            tenant_id=str(tenant_id),
        ).execute(task_id=task_id, lease_id=lease_id)
        if fixture_only:
            public_search.assert_not_called()
        else:
            public_search.assert_called()

    verify = session_factory()
    try:
        activate_tenant_session(verify, str(tenant_id))
        final_task = verify.get(ExecutionTask, task_id)
        final_lease = verify.get(WorkerLease, lease_id)
        assert final_task is not None
        assert final_task.status == ExecutionTaskState.COMPLETED.value
        assert final_lease is not None
        assert final_lease.status == WorkerLeaseState.RELEASED.value
        artifacts = collect_materialized_artifacts([final_task])
        candidates = next((item for item in artifacts if item.artifact_key == "prospect_candidates"), None)
        raw_candidates = final_task.metadata_json["output"]["prospect_candidates"]
        if fixture_only:
            assert candidates is not None
            assert candidates.payload == raw_candidates
        else:
            assert candidates is None, "unverified public hits must not materialize as prospect artifacts"
            assert final_task.metadata_json["expected_output_contract"]["materialization_role"] == "intermediate"
        assert isinstance(raw_candidates, list)
        assert len(raw_candidates) == (3 if fixture_only else 10)
        companies = {str(row.get("company") or "") for row in raw_candidates if isinstance(row, dict)}
        assert "pending" not in {name.casefold() for name in companies}
        assert "companies" not in {name.casefold() for name in companies}
        assert companies == {name for name, _ in accounts}
        assert all(
            row.get("source_scope") == ("local_fixture" if fixture_only else "public_search") for row in raw_candidates
        )
        assert all(row.get("real") is False for row in raw_candidates)
        if not fixture_only:
            assert all(row.get("identity_status") == "unverified" for row in raw_candidates)
        assert redis_client.llen(f"ajenda:queue:{tenant_id}:processing") == 0
    finally:
        verify.close()
