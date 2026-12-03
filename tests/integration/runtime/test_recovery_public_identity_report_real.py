"""End-to-end fixture proof for public company identity → saved research report.

Runs the canonical HTTP compose/confirm/launch and worker/dispatcher chain under
real PostgreSQL and Redis. No external company or provider claims are made.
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
from backend.domain.enums import ExecutionTaskState
from backend.domain.execution_task import ExecutionTask
from backend.domain.mission import Mission
from backend.domain.runtime_queue_dispatch import RuntimeQueueDispatch
from backend.domain.tenant import Tenant
from backend.repositories.tenant_internal_record_repository import TenantInternalRecordRepository
from backend.services.ajenda_demo_fixtures import supplemental_demo_records
from backend.services.execution_coordinator import ExecutionCoordinator
from backend.services.mission_composition.proposal_store import clear_proposals_for_tests
from backend.services.quota_enforcement import QuotaEnforcementService
from backend.services.tools.mission_input_binding import pending_dependency_keys
from backend.services.worker_runtime_service import WorkerRuntimeService
from backend.workers.task_dispatcher import TaskDispatcher

pytestmark = pytest.mark.integration
INSTRUCTION = (
    "Find three software development companies in Austin using local fixture data only. "
    "Write a research report with source evidence and evidence gaps. Do not contact anyone."
)


def _application(*, tenant_id: uuid.UUID, session, queue_adapter) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def principal(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.principal = Principal(
            subject_id="public-identity-fixture-operator",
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


def test_three_austin_software_companies_save_verified_identity_report(pg_engine, queue_adapter, redis_client) -> None:
    clear_proposals_for_tests()
    tenant_id = uuid.uuid4()
    tenant = str(tenant_id)
    worker_id = "worker-austin-public-identity"
    session_factory = sessionmaker(bind=pg_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    setup = session_factory()
    try:
        activate_tenant_session(setup, tenant)
        setup.add(
            Tenant(
                id=tenant_id,
                name="Austin Fixture Research",
                slug=f"austin-fixture-{tenant_id.hex[:8]}",
                plan="free",
            )
        )
        setup.flush()
        QuotaEnforcementService(setup).check_and_record_mission_creation(tenant_id)
        records = TenantInternalRecordRepository(setup)
        source = supplemental_demo_records()["account"]
        eligible = {
            record_id: value
            for record_id, value in source.items()
            if value.get("source") == "local_fixture"
            and value.get("industry") == "software development"
            and value.get("location") == "Austin"
        }
        assert len(eligible) >= 3
        for record_id, value in eligible.items():
            records.write_record(
                tenant_id=tenant,
                record_type="account",
                record_id=record_id,
                data=value,
            )
        setup.commit()

        app = _application(tenant_id=tenant_id, session=setup, queue_adapter=queue_adapter)
        with (
            patch.object(composition_module, "require_route_permission", return_value=None),
            patch.object(mission_module, "require_route_permission", return_value=None),
        ):
            client = TestClient(app, raise_server_exceptions=False)
            response = client.post("/v1/missions/compose", json={"instruction": INSTRUCTION})
            assert response.status_code == 200, response.text
            composition = response.json()
            assert composition["ready_to_start"] is True, composition
            actions = [item["action_name"] for item in composition["planned_steps"]]
            assert "web.research" in actions
            assert "research.verify_public_candidates" in actions
            assert "research.synthesize_report" in actions
            assert "research.observe_contacts" not in actions

            confirmation = client.post(
                f"/v1/missions/proposals/{composition['proposal_id']}/confirm",
                json={"composition": composition["composition"]},
            )
            assert confirmation.status_code == 200, confirmation.text
            mission_id = uuid.UUID(confirmation.json()["mission_id"])
            confirmed_mission = setup.get(Mission, mission_id)
            assert confirmed_mission is not None
            confirmed_contract = confirmed_mission.metadata_json["mission_intake"]["context"]["composition"][
                "acceptance_contract"
            ]
            assert confirmed_contract["schema_version"] == 1
            assert confirmed_contract["candidate_min"] == 3
            assert confirmed_contract["research_report_required"] is True
            assert confirmed_contract["market_opportunities_min"] == 0
            assert confirmed_contract["require_observed_contacts"] is False
            launch = client.post(f"/v1/missions/{mission_id}/launch")
            assert launch.status_code == 200, launch.text
            # Read-only external abilities may require independent review.
            # The runtime must not bypass that held-review state to satisfy
            # this fixture: the actual operator grant is exercised below.
            assert isinstance(launch.json().get("runtime_admitted"), bool), launch.text
        setup.commit()
    finally:
        setup.close()

    completed_actions: list[str] = []
    reviewed_actions: list[str] = []
    # Each task must be claimed and run by canonical WorkerRuntimeService /
    # TaskDispatcher. Every approval-required ability is released through the
    # real coordinator with an expiry and its then-current input binding.
    for _ in range(20):
        session = session_factory()
        try:
            activate_tenant_session(session, tenant)
            tasks = list(
                session.scalars(
                    select(ExecutionTask).where(
                        ExecutionTask.tenant_id == tenant,
                        ExecutionTask.mission_id == mission_id,
                    )
                ).all()
            )
            if not tasks:
                pytest.fail("Mission launched without materialized execution tasks")
            for held in tasks:
                if held.status != ExecutionTaskState.PENDING_REVIEW.value:
                    continue
                if pending_dependency_keys(task=held, mission_tasks=tasks):
                    continue
                action = held.metadata_json["tool_invocation"]["action"]
                approved = ExecutionCoordinator(session, queue_adapter).approve_review_and_queue(
                    tenant_id=tenant,
                    task_id=held.id,
                    actor="austin-fixture-human-reviewer",
                    approval_expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
                assert approved.ok, approved
                reviewed_actions.append(action)
                session.commit()
                break

            runtime = WorkerRuntimeService(session, queue_adapter)
            task = runtime.claim_next_task(tenant_id=tenant, worker_id=worker_id)
            if task is None:
                # Claiming a graph dependent can legitimately defer it and
                # return None while other runnable Redis items remain. The
                # daemon keeps polling; an integration fixture must do so too.
                if queue_adapter.pending_depth(tenant_id=tenant) > 0 or any(
                    t.status == ExecutionTaskState.PENDING_REVIEW.value for t in tasks
                ):
                    continue
                break
            lease_id = uuid.UUID(str(task.metadata_json["worker_lease_id"]))
            action = task.metadata_json["tool_invocation"]["action"]
            runtime.heartbeat(tenant_id=tenant, lease_id=lease_id, worker_id=worker_id)
            runtime.start_execution(tenant_id=tenant, lease_id=lease_id, worker_id=worker_id)
            session.commit()
            task_id = task.id
        finally:
            session.close()
        TaskDispatcher(
            session_factory=session_factory,
            queue=queue_adapter,
            worker_id=worker_id,
            tenant_id=tenant,
        ).execute(task_id=task_id, lease_id=lease_id)
        completed_actions.append(action)

    verify = session_factory()
    try:
        activate_tenant_session(verify, tenant)
        tasks = list(
            verify.scalars(
                select(ExecutionTask).where(
                    ExecutionTask.tenant_id == tenant,
                    ExecutionTask.mission_id == mission_id,
                )
            ).all()
        )
        by_action = {
            task.metadata_json["tool_invocation"]["action"]: task
            for task in tasks
            if isinstance(task.metadata_json.get("tool_invocation"), dict)
        }
        assert {"web.research", "research.verify_public_candidates", "research.synthesize_report"} <= set(by_action)
        outbox = list(
            verify.scalars(
                select(RuntimeQueueDispatch).where(
                    RuntimeQueueDispatch.tenant_id == tenant,
                    RuntimeQueueDispatch.mission_id == mission_id,
                )
            ).all()
        )
        diagnostic = {
            "completed": completed_actions,
            "reviewed": reviewed_actions,
            "queue_depth": queue_adapter.pending_depth(tenant_id=tenant),
            "outbox": [
                {
                    "task_id": str(item.task_id),
                    "status": item.status,
                    "attempts": item.attempt_count,
                    "last_error": item.last_error,
                    "generation": item.payload_json.get("_runtime_queue_retry_generation"),
                }
                for item in outbox
            ],
            "tasks": {
                name: {
                    "status": item.status,
                    "dependencies": item.metadata_json.get("dependency_keys"),
                    "deferral": item.metadata_json.get("dependency_deferral"),
                    "grant": (item.metadata_json.get("execution_constraints") or {}).get("ability_authorization"),
                }
                for name, item in by_action.items()
            },
        }
        for action in ("web.research", "research.verify_public_candidates", "research.synthesize_report"):
            assert action in completed_actions, diagnostic
            assert by_action[action].status == ExecutionTaskState.COMPLETED.value

        assert "web.research" in reviewed_actions
        assert "research.verify_public_candidates" in reviewed_actions
        assert "research.synthesize_report" not in reviewed_actions
        assert (
            by_action["research.verify_public_candidates"].metadata_json["execution_constraints"][
                "ability_authorization"
            ]["approved_by"]
            == "austin-fixture-human-reviewer"
        )

        verified = by_action["research.verify_public_candidates"].metadata_json["handler_result"]["output"]
        assert verified["accept_met"] is True
        assert verified["observed_contacts"] == []
        assert len(verified["verified_prospect_candidates"]) == 3
        assert all(row.get("identity_status") == "verified" for row in verified["verified_prospect_candidates"])
        assert all(row.get("real") is False for row in verified["verified_prospect_candidates"])

        report = by_action["research.synthesize_report"].metadata_json["handler_result"]["output"]["research_report"]
        assert report["candidate_count"] == 3
        assert len(report["comparison"]) == 3
        assert all(row["identity_status"] == "verified" for row in report["comparison"])
        assert report["market_opportunities"] == []
        assert report["result_semantics"] == "observed_candidates"
        final_mission = verify.get(Mission, mission_id)
        assert final_mission is not None
        assert final_mission.status == "completed", diagnostic
        assert final_mission.metadata_json["acceptance"]["status"] == "met", diagnostic
        assert final_mission.metadata_json["acceptance"]["reasons"] == []
    finally:
        verify.close()
