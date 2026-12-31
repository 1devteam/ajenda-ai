from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend.api.routes import mission as mission_module
from backend.app.dependencies.db import get_request_tenant_id, get_tenant_db_session
from backend.auth.principal import Principal, PrincipalType
from backend.domain.mission import (
    MISSION_GRAPH_MATERIALIZATION_METADATA_KEY,
    MISSION_INTAKE_METADATA_KEY,
    MISSION_PLAN_METADATA_KEY,
    MISSION_RUNTIME_ADMISSION_METADATA_KEY,
    MISSION_TASK_GRAPH_METADATA_KEY,
    Mission,
    build_mission_intake_metadata,
)
from backend.middleware.auth_context import AuthContextMiddleware
from backend.middleware.request_context import RequestContextMiddleware
from backend.middleware.tenant_context import TenantContextMiddleware
from backend.services.mission_composition.contracts import MissionIntent


def _build_app(tenant_id: uuid.UUID) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_principal(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.principal = Principal(
            subject_id="test-user",
            tenant_id=str(tenant_id),
            principal_type=PrincipalType.USER,
            roles=("tenant_admin",),
        )
        return await call_next(request)

    app.include_router(mission_module.router, prefix="/v1")

    def _override_tenant_id() -> uuid.UUID:
        return tenant_id

    def _override_db() -> MagicMock:
        return MagicMock()

    app.dependency_overrides[get_request_tenant_id] = _override_tenant_id
    app.dependency_overrides[get_tenant_db_session] = _override_db
    return app


def _valid_payload() -> dict[str, object]:
    return {
        "objective": "Recover qualified inbound opportunities that have not received follow-up.",
        "success_criteria": [
            {
                "description": "Every stale qualified opportunity has a recommended next action.",
                "evidence": ["opportunity review summary"],
            }
        ],
        "constraints": [
            {
                "name": "Do not contact customers",
                "description": "Research and prepare recommendations only; no outbound messages.",
                "hard": True,
            }
        ],
        "operator_notes": "Prioritize enterprise accounts first.",
        "context": {"source": "crm", "segment": "enterprise"},
        "priority": "high",
        "approval_required": True,
        "approval_expectations": ["operator approves recommendations before outreach"],
        "budget_limits": {"max_tasks": 5, "max_runtime_minutes": 30, "max_cost_usd": 25.5},
        "scope_limits": ["last 30 days only"],
        "allowed_actions": ["read_crm", "draft_recommendations"],
        "allowed_tools": ["crm", "analytics"],
        "compliance_category": "operational",
        "jurisdiction": "US-ALL",
    }


def _persisted_mission(*, tenant_id: uuid.UUID, mission_id: uuid.UUID, payload: dict[str, object]) -> SimpleNamespace:
    created_at = datetime(2026, 5, 9, 12, 0, tzinfo=UTC)
    return SimpleNamespace(
        id=mission_id,
        tenant_id=str(tenant_id),
        objective=payload["objective"],
        status="planned",
        compliance_category=payload["compliance_category"],
        jurisdiction=payload["jurisdiction"],
        metadata_json=build_mission_intake_metadata(
            success_criteria=payload["success_criteria"],
            constraints=payload["constraints"],
            operator_notes=payload["operator_notes"],
            context=payload["context"],
            priority=payload["priority"],
            approval_required=payload["approval_required"],
            approval_expectations=payload["approval_expectations"],
            budget_limits=payload["budget_limits"],
            scope_limits=payload["scope_limits"],
            allowed_actions=payload["allowed_actions"],
            allowed_tools=payload["allowed_tools"],
        ),
        created_at=created_at,
        updated_at=created_at,
    )


def test_mission_intake_creates_tenant_owned_mission_without_queueing_runtime_work() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    payload = _valid_payload()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)

    repo = MagicMock()
    repo.add.return_value = _persisted_mission(tenant_id=tenant_id, mission_id=mission_id, payload=payload)
    quota_svc = MagicMock()

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.QuotaEnforcementService", return_value=quota_svc),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.post("/v1/missions", json=payload)

    assert response.status_code == 201
    body = response.json()
    assert body["mission_id"] == str(mission_id)
    assert body["tenant_id"] == str(tenant_id)
    assert body["objective"] == payload["objective"]
    assert body["status"] == "planned"
    assert body["compliance_category"] == "operational"
    assert body["jurisdiction"] == "US-ALL"
    assert body["intake"]["success_criteria"] == payload["success_criteria"]
    assert body["intake"]["constraints"] == payload["constraints"]
    assert body["intake"]["priority"] == "high"
    assert body["intake"]["approval_required"] is True
    assert body["intake"]["budget_limits"] == payload["budget_limits"]
    quota_svc.check_and_record_mission_creation.assert_called_once_with(tenant_id)
    created_mission = repo.add.call_args.args[0]
    assert created_mission.tenant_id == str(tenant_id)
    assert created_mission.metadata_json[MISSION_INTAKE_METADATA_KEY]["allowed_tools"] == ["crm", "analytics"]
    interpretation = created_mission.metadata_json[MISSION_INTAKE_METADATA_KEY]["objective_interpretation"]
    assert interpretation["input_scope"] == "objective_only"
    assert interpretation["input_origin"] == "user"
    assert interpretation["interpretation_usage"] == "diagnostic_only"
    assert interpretation["authority_class"] == "read_model"
    assert interpretation["grants_execution_authority"] is False
    assert interpretation["intent"]["raw_instruction"] == payload["objective"]
    assert interpretation["intent"]["interpreter_version"]
    assert interpretation["intent"]["interpretation_passes"]
    assert created_mission.metadata_json[MISSION_INTAKE_METADATA_KEY]["allowed_actions"] == payload["allowed_actions"]
    assert created_mission.metadata_json[MISSION_INTAKE_METADATA_KEY]["constraints"] == payload["constraints"]
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_mission_intake_diagnostic_failure_does_not_block_valid_structured_mission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    payload = _valid_payload()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)

    repo = MagicMock()
    repo.add.return_value = _persisted_mission(tenant_id=tenant_id, mission_id=mission_id, payload=payload)
    quota_svc = MagicMock()

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch(
            "backend.services.mission_composition.interpretation.entrypoint.build_objective_interpretation_snapshot",
            side_effect=ValueError("synthetic diagnostic failure"),
        ),
        patch("backend.api.routes.mission.QuotaEnforcementService", return_value=quota_svc),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.post("/v1/missions", json=payload)

    assert response.status_code == 201
    body = response.json()
    assert body["mission_id"] == str(mission_id)
    assert body["tenant_id"] == str(tenant_id)
    assert body["objective"] == payload["objective"]
    assert body["status"] == "planned"
    assert body["compliance_category"] == "operational"
    assert body["jurisdiction"] == "US-ALL"
    assert body["intake"]["success_criteria"] == payload["success_criteria"]
    assert body["intake"]["constraints"] == payload["constraints"]
    assert body["intake"]["priority"] == "high"
    assert body["intake"]["approval_required"] is True
    assert body["intake"]["budget_limits"] == payload["budget_limits"]
    quota_svc.check_and_record_mission_creation.assert_called_once_with(tenant_id)
    created_mission = repo.add.call_args.args[0]
    assert created_mission.tenant_id == str(tenant_id)
    assert created_mission.metadata_json[MISSION_INTAKE_METADATA_KEY]["allowed_tools"] == ["crm", "analytics"]
    assert "objective_interpretation" not in created_mission.metadata_json[MISSION_INTAKE_METADATA_KEY]
    assert created_mission.metadata_json[MISSION_INTAKE_METADATA_KEY]["allowed_actions"] == payload["allowed_actions"]
    assert created_mission.metadata_json[MISSION_INTAKE_METADATA_KEY]["constraints"] == payload["constraints"]
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_mission_intake_resolves_tenant_aliases_without_granting_actions() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    payload = _valid_payload()
    payload["objective"] = "Research three priority accounts in Austin."
    payload["allowed_actions"] = []
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)

    profile = SimpleNamespace(
        id="approved-profile",
        approved_facts={
            "semantic_terminology_overrides": [{"concept_id": "prospect", "aliases": ["priority accounts"]}]
        },
        provenance={},
    )
    repo = MagicMock()
    repo.add.return_value = _persisted_mission(tenant_id=tenant_id, mission_id=mission_id, payload=payload)
    profile_repo = MagicMock()
    profile_repo.get_active_profile_for_tenant.return_value = profile

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.QuotaEnforcementService", return_value=MagicMock()),
        patch("backend.repositories.business_profile_repository.BusinessProfileRepository", return_value=profile_repo),
    ):
        response = client.post("/v1/missions", json=payload)

    assert response.status_code == 201
    profile_repo.get_active_profile_for_tenant.assert_called_once_with(tenant_id=str(tenant_id))
    created = repo.add.call_args.args[0]
    intake = created.metadata_json[MISSION_INTAKE_METADATA_KEY]
    assert intake["allowed_actions"] == []
    interpretation = intake["objective_interpretation"]
    assert interpretation["grants_execution_authority"] is False
    assert any(
        item["field_path"] == "semantic_concepts.prospect" and item["source_text"] == "priority accounts"
        for item in interpretation["intent"]["interpretation_evidence"]
    )


def test_direct_intake_interpretation_survives_readback_as_typed_intent() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    payload = _valid_payload()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    repo = MagicMock()

    def persist_mission(mission: Mission) -> SimpleNamespace:
        persisted = _persisted_mission(tenant_id=tenant_id, mission_id=mission_id, payload=payload)
        persisted.metadata_json = mission.metadata_json
        return persisted

    repo.add.side_effect = persist_mission
    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.QuotaEnforcementService", return_value=MagicMock()),
    ):
        response = client.post("/v1/missions", json=payload)

    assert response.status_code == 201
    intake = response.json()["intake"]
    intent = MissionIntent.model_validate(intake["objective_interpretation"]["intent"])
    assert intent.raw_instruction == payload["objective"]
    assert intent.interpretation_passes
    assert intake["approval_required"] is True
    assert intake["allowed_actions"] == payload["allowed_actions"]
    assert intake["constraints"] == payload["constraints"]


def test_mission_intake_rejects_missing_success_criteria() -> None:
    tenant_id = uuid.uuid4()
    payload = _valid_payload()
    payload["success_criteria"] = []
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)

    with patch("backend.api.routes.mission.MissionRepository"):
        response = client.post("/v1/missions", json=payload)

    assert response.status_code == 422


def test_mission_intake_rejects_vague_prompt_with_structured_quality_detail() -> None:
    tenant_id = uuid.uuid4()
    payload = {
        "objective": "do something",
        "success_criteria": [{"description": "be successful", "evidence": []}],
        "compliance_category": "operational",
        "jurisdiction": "US-ALL",
    }
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)

    with patch("backend.api.routes.mission.MissionRepository") as repo_cls:
        response = client.post("/v1/missions", json=payload)

    assert response.status_code == 422
    body = response.json()
    assert body["detail"]["code"] == "MISSION_INTAKE_QUALITY_DENIED"
    assert body["detail"]["violations"]
    repo_cls.assert_not_called()


def test_mission_intake_rejects_blank_constraint_fields() -> None:
    tenant_id = uuid.uuid4()
    payload = _valid_payload()
    payload["constraints"] = [{"name": "   ", "description": "must be meaningful", "hard": True}]
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)

    with patch("backend.api.routes.mission.MissionRepository") as repo_cls:
        response = client.post("/v1/missions", json=payload)

    assert response.status_code == 422
    repo_cls.assert_not_called()


def test_mission_intake_rejects_request_body_tenant_id() -> None:
    tenant_id = uuid.uuid4()
    payload = _valid_payload()
    payload["tenant_id"] = str(uuid.uuid4())
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)

    with patch("backend.api.routes.mission.MissionRepository") as repo_cls:
        response = client.post("/v1/missions", json=payload)

    assert response.status_code == 422
    repo_cls.assert_not_called()


def test_mission_read_uses_tenant_scoped_repository_query_and_hides_foreign_mission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)

    repo = MagicMock()
    repo.get_for_tenant.return_value = None
    repo.lock_for_tenant.return_value = None

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.get(f"/v1/missions/{mission_id}")

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))


def test_mission_intake_route_requires_tenant_and_auth_under_middleware_stack() -> None:
    app = FastAPI()
    app.state.settings = MagicMock(
        oidc_jwks_uri="https://example/jwks",
        oidc_issuer="https://example",
        oidc_audience="ajenda",
    )
    app.state.database_runtime = None
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(AuthContextMiddleware)
    app.add_middleware(TenantContextMiddleware)
    app.include_router(mission_module.router, prefix="/v1")
    client = TestClient(app, raise_server_exceptions=False)

    payload = {
        "objective": "Prepare a tenant-safe mission intake envelope.",
        "success_criteria": [{"description": "A mission record is created."}],
    }

    missing_tenant = client.post("/v1/missions", json=payload)
    assert missing_tenant.status_code == 400

    missing_auth = client.post(
        "/v1/missions",
        headers={"X-Tenant-Id": "3ac8e9a0-c351-41a5-95af-17dc9d7fd8c8"},
        json=payload,
    )
    assert missing_auth.status_code == 401


def _valid_plan_payload() -> dict[str, object]:
    return {
        "planning_status": "draft",
        "phases": [
            {
                "name": "Research",
                "objective": "Understand stale qualified opportunities.",
                "stages": [
                    {
                        "name": "Collect signals",
                        "intent": "Read approved CRM and analytics signals.",
                        "desired_outputs": ["signal summary"],
                        "capability_requirements": ["crm_read"],
                        "approval_required": False,
                    }
                ],
            }
        ],
        "planning_notes": "Prepare recommendations only; do not contact customers.",
        "desired_outputs": [
            {
                "name": "Opportunity follow-up plan",
                "description": "A recommendation set for stale qualified opportunities.",
                "acceptance_criteria": ["Every recommendation has supporting evidence."],
            }
        ],
        "capability_requirements": [
            {
                "name": "crm_read",
                "purpose": "Read CRM opportunities without writing outbound communications.",
                "required": True,
                "risk_level": "low",
            }
        ],
        "execution_strategy_hints": {"decomposition": "phase_first", "parallelism": "low"},
        "approval_gates": [
            {
                "name": "Operator review",
                "description": "Operator approves recommendations before customer contact.",
                "required_before": "customer_contact",
                "status": "required",
            }
        ],
        "operator_overrides": {"max_parallelism": 1},
        "estimated_scope": {"estimated_tasks": 3, "estimated_runtime_minutes": 20, "complexity": "medium"},
        "risk_annotations": [
            {
                "name": "Customer contact risk",
                "description": "This plan must not contact customers automatically.",
                "risk_level": "medium",
                "mitigation": "Approval gate before outreach.",
            }
        ],
    }


def _mission_with_metadata(
    *, tenant_id: uuid.UUID, mission_id: uuid.UUID, metadata_json: dict[str, object]
) -> SimpleNamespace:
    updated_at = datetime(2026, 5, 9, 12, 30, tzinfo=UTC)
    return SimpleNamespace(
        id=mission_id,
        tenant_id=str(tenant_id),
        objective="Recover stale qualified opportunities.",
        status="planned",
        compliance_category="operational",
        jurisdiction="US-ALL",
        metadata_json=metadata_json,
        created_at=updated_at,
        updated_at=updated_at,
    )


def test_mission_plan_upsert_persists_tenant_scoped_plan_without_queueing() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    plan_payload = _valid_plan_payload()
    intake_metadata = {MISSION_INTAKE_METADATA_KEY: {"schema_version": 1}}
    mission = _mission_with_metadata(tenant_id=tenant_id, mission_id=mission_id, metadata_json=intake_metadata)

    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    durable_plan = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=str(tenant_id),
        mission_id=mission_id,
        status="draft",
        metadata_json={},
        created_at=datetime(2026, 5, 9, 12, 30, tzinfo=UTC),
        updated_at=datetime(2026, 5, 9, 12, 30, tzinfo=UTC),
    )
    plan_repo = MagicMock()
    plan_repo.get_for_mission.return_value = None

    def _create_or_get_active_for_mission(*, mission, metadata_json, status):
        durable_plan.metadata_json = metadata_json
        return durable_plan

    plan_repo.create_or_get_active_for_mission.side_effect = _create_or_get_active_for_mission

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.MissionPlanRepository", return_value=plan_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.put(f"/v1/missions/{mission_id}/plan", json=plan_payload)

    assert response.status_code == 200
    body = response.json()
    assert body["mission_id"] == str(mission_id)
    assert body["tenant_id"] == str(tenant_id)
    assert body["status"] == "draft"
    assert body["plan"]["schema_version"] == 1
    assert body["plan"]["planning_status"] == "draft"
    assert body["plan"]["phases"] == plan_payload["phases"]
    assert body["plan"]["desired_outputs"] == plan_payload["desired_outputs"]
    assert body["plan"]["capability_requirements"] == plan_payload["capability_requirements"]
    assert body["plan"]["approval_gates"] == plan_payload["approval_gates"]
    repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    plan_repo.get_for_mission.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    plan_repo.create_or_get_active_for_mission.assert_called_once()
    persisted_metadata = plan_repo.create_or_get_active_for_mission.call_args.kwargs["metadata_json"]
    assert persisted_metadata["legacy_v1"]["estimated_scope"] == plan_payload["estimated_scope"]
    repo.update_metadata.assert_not_called()
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_mission_plan_read_uses_tenant_scoped_repository_query() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    plan = {"schema_version": 1, "planning_status": "draft", "phases": []}
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={"mission_plan": plan},
    )
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    plan_repo = MagicMock()
    plan_repo.get_for_mission.return_value = None

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.MissionPlanRepository", return_value=plan_repo),
    ):
        response = client.get(f"/v1/missions/{mission_id}/plan")

    assert response.status_code == 200
    assert response.json()["plan"] == plan
    repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    plan_repo.get_for_mission.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))


def test_mission_plan_read_hides_cross_tenant_mission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    repo = MagicMock()
    repo.get_for_tenant.return_value = None
    repo.lock_for_tenant.return_value = None

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.get(f"/v1/missions/{mission_id}/plan")

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))


def test_mission_plan_validation_rejects_empty_phase_list_and_blank_stage_text() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)

    missing_phases = _valid_plan_payload()
    missing_phases["phases"] = []
    blank_stage = _valid_plan_payload()
    blank_stage["phases"] = [
        {
            "name": "Research",
            "objective": "Understand stale qualified opportunities.",
            "stages": [{"name": " ", "intent": "Collect signals."}],
        }
    ]

    with patch("backend.api.routes.mission.MissionRepository") as repo_cls:
        missing_phases_response = client.put(f"/v1/missions/{mission_id}/plan", json=missing_phases)
        blank_stage_response = client.put(f"/v1/missions/{mission_id}/plan", json=blank_stage)

    assert missing_phases_response.status_code == 422
    assert blank_stage_response.status_code == 422
    repo_cls.assert_not_called()


def test_mission_plan_upsert_hides_cross_tenant_mission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    repo = MagicMock()
    repo.get_for_tenant.return_value = None
    repo.lock_for_tenant.return_value = None

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.MissionPlanRepository") as plan_repo_cls,
    ):
        response = client.put(f"/v1/missions/{mission_id}/plan", json=_valid_plan_payload())

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    plan_repo_cls.assert_not_called()


def _valid_task_graph_payload() -> dict[str, object]:
    capability_id = str(uuid.uuid4())
    return {
        "schema_version": 1,
        "graph_status": "draft",
        "nodes": [
            {
                "node_key": "collect-signals",
                "key": "collect-signals",
                "title": "Collect approved signals",
                "description": "Read approved CRM opportunity records.",
                "capability_reference": {
                    "capability_id": capability_id,
                    "name": "crm_read",
                    "version": "1.0.0",
                    "purpose": "Read approved CRM opportunity records.",
                },
                "capability_references": [
                    {
                        "capability_id": capability_id,
                        "name": "crm_read",
                        "version": "1.0.0",
                        "purpose": "Read approved CRM opportunity records.",
                    }
                ],
                "input_contract": {"sources": ["crm"], "scope": "stale qualified opportunities"},
                "output_contract": {"artifact": "signal_summary"},
                "metadata": {"read_only": True},
            },
            {
                "node_key": "draft-recommendations",
                "key": "draft-recommendations",
                "title": "Draft recommendations",
                "description": "Prepare recommendations without customer contact.",
                "capability_reference": {
                    "capability_id": None,
                    "name": "analysis",
                    "version": None,
                    "purpose": "Prepare recommendations.",
                },
                "capability_references": [
                    {
                        "capability_id": None,
                        "name": "analysis",
                        "version": None,
                        "purpose": "Prepare recommendations.",
                    }
                ],
                "input_contract": {"requires": "signal_summary"},
                "output_contract": {"artifact": "recommendation_set"},
                "metadata": {"approval_required": True},
            },
        ],
        "edges": [
            {
                "from_node_key": "collect-signals",
                "to_node_key": "draft-recommendations",
                "dependency_type": "depends_on",
                "metadata": {"description": "Recommendations require collected CRM signals."},
            }
        ],
        "metadata": {"operator_notes": "Contract only; future materialization will review this graph."},
    }


def test_mission_task_graph_post_creates_graph_without_queueing() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    graph_payload = _valid_task_graph_payload()
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_INTAKE_METADATA_KEY: {"schema_version": 1}, "mission_plan": {"schema_version": 1}},
    )

    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    repo.update_metadata.side_effect = _update_metadata

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
        patch("backend.api.routes.mission.TaskDispatcher") as dispatcher_cls,
        patch("backend.api.routes.mission.WorkerLeaseRepository") as worker_lease_repo_cls,
        patch("backend.api.routes.mission.WorkerLease") as worker_lease_cls,
        patch("backend.api.routes.mission.get_queue_adapter") as queue_adapter_dep,
    ):
        response = client.post(f"/v1/missions/{mission_id}/task-graph", json=graph_payload)

    assert response.status_code == 200
    body = response.json()
    assert body["mission_id"] == str(mission_id)
    assert body["graph_version"] == 1
    assert body["graph_fingerprint"].startswith("sha256:")
    assert {key: body[key] for key in graph_payload} == graph_payload
    assert all(node["node_key"] == node["key"] for node in body["nodes"])
    repo.lock_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    persisted_metadata = repo.update_metadata.call_args.kwargs["metadata_json"]
    assert persisted_metadata[MISSION_INTAKE_METADATA_KEY] == {"schema_version": 1}
    assert persisted_metadata["mission_plan"] == {"schema_version": 1}
    persisted_graph = persisted_metadata[MISSION_TASK_GRAPH_METADATA_KEY]
    assert persisted_graph == body
    assert persisted_graph["mission_id"] == str(mission_id)
    assert persisted_graph["graph_version"] == 1
    assert persisted_graph["graph_fingerprint"] == body["graph_fingerprint"]
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()
    dispatcher_cls.assert_not_called()
    worker_lease_repo_cls.assert_not_called()
    worker_lease_cls.assert_not_called()
    queue_adapter_dep.assert_not_called()


def test_mission_task_graph_get_returns_normalized_graph() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    task_graph = _valid_task_graph_payload()
    task_graph["nodes"][0]["title"] = "  Collect approved signals  "
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_TASK_GRAPH_METADATA_KEY: task_graph},
    )
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.get(f"/v1/missions/{mission_id}/task-graph")

    assert response.status_code == 200
    assert response.json()["nodes"][0]["title"] == "Collect approved signals"
    repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))


def test_mission_task_graph_get_missing_graph_returns_404() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_metadata(tenant_id=tenant_id, mission_id=mission_id, metadata_json={})
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.get(f"/v1/missions/{mission_id}/task-graph")

    assert response.status_code == 404
    assert response.json() == {"detail": "mission task graph not found"}


def test_mission_task_graph_written_nodes_are_materialization_key_compatible() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    graph_payload = _valid_task_graph_payload()
    mission = _mission_with_metadata(tenant_id=tenant_id, mission_id=mission_id, metadata_json={})
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    repo.update_metadata.side_effect = _update_metadata
    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=capability_id)

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
    ):
        write_response = client.post(f"/v1/missions/{mission_id}/task-graph", json=graph_payload)
        materialize_response = client.post(
            f"/v1/missions/{mission_id}/materialize-graph",
            json=_valid_materialization_payload(str(capability_id)),
        )

    assert write_response.status_code == 200
    written_graph = write_response.json()
    assert written_graph["graph_version"] == 1
    assert written_graph["graph_fingerprint"].startswith("sha256:")
    assert {node["key"] for node in written_graph["nodes"]} == {"collect-signals", "draft-recommendations"}
    assert materialize_response.status_code == 200
    graph_reference = materialize_response.json()["materialization"]["graph_reference"]
    assert graph_reference["graph_version"] == written_graph["graph_version"]
    assert graph_reference["graph_fingerprint"] == written_graph["graph_fingerprint"]
    assert graph_reference["node_count"] == 2


def test_mission_task_graph_get_adapts_legacy_v1_graph() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.get(f"/v1/missions/{mission_id}/task-graph")

    assert response.status_code == 200
    body = response.json()
    assert body["graph_status"] == "approved"
    assert body["nodes"][0]["node_key"] == "collect-signals"
    assert body["nodes"][0]["key"] == "collect-signals"
    assert body["nodes"][0]["title"] == "Collect approved signals"
    assert body["nodes"][0]["capability_reference"]["name"] == "crm_read"
    assert body["mission_id"] == str(mission_id)
    assert body["graph_version"] == 7
    assert body["graph_fingerprint"] == "sha256:existing-graph"


def test_mission_task_graph_get_invalid_persisted_graph_returns_409() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_TASK_GRAPH_METADATA_KEY: {"schema_version": 2}},
    )
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.get(f"/v1/missions/{mission_id}/task-graph")

    assert response.status_code == 409
    assert "unsupported mission task graph metadata schema_version" in response.text


def test_mission_task_graph_idempotent_post_does_not_update_metadata() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    graph_payload = _valid_task_graph_payload()
    existing_graph = {
        **copy.deepcopy(graph_payload),
        "mission_id": str(mission_id),
        "graph_version": 4,
        "graph_fingerprint": "sha256:existing-graph",
    }
    downstream_metadata = {
        MISSION_TASK_GRAPH_METADATA_KEY: existing_graph,
        MISSION_GRAPH_MATERIALIZATION_METADATA_KEY: {"materialization_status": "validated"},
        MISSION_RUNTIME_ADMISSION_METADATA_KEY: {"admission_status": "admitted"},
        "runtime_task_materialization": {"materialization_status": "materialized", "created_execution_task_ids": []},
        "other": {"preserved": True},
    }
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json=downstream_metadata,
    )
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
    ):
        response = client.post(f"/v1/missions/{mission_id}/task-graph", json=copy.deepcopy(graph_payload))

    assert response.status_code == 200
    assert response.json() == existing_graph
    repo.update_metadata.assert_not_called()
    task_repo_cls.assert_not_called()


def test_mission_task_graph_different_post_replaces_only_graph_key() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    existing_graph = {
        **_valid_task_graph_payload(),
        "mission_id": str(mission_id),
        "graph_version": 4,
        "graph_fingerprint": "sha256:old-graph",
    }
    incoming_graph = _valid_task_graph_payload()
    incoming_graph["nodes"][0]["title"] = "Collect updated approved signals"
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_TASK_GRAPH_METADATA_KEY: existing_graph, "other": {"preserved": True}},
    )
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    repo.update_metadata.side_effect = _update_metadata

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.post(f"/v1/missions/{mission_id}/task-graph", json=incoming_graph)

    assert response.status_code == 200
    persisted_metadata = repo.update_metadata.call_args.kwargs["metadata_json"]
    persisted_graph = persisted_metadata[MISSION_TASK_GRAPH_METADATA_KEY]
    assert persisted_graph["mission_id"] == str(mission_id)
    assert persisted_graph["graph_version"] == 5
    assert persisted_graph["graph_fingerprint"].startswith("sha256:")
    assert persisted_graph["graph_fingerprint"] != existing_graph["graph_fingerprint"]
    assert {key: persisted_graph[key] for key in incoming_graph} == incoming_graph
    assert persisted_metadata["other"] == {"preserved": True}


def test_mission_task_graph_read_hides_cross_tenant_mission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    repo = MagicMock()
    repo.get_for_tenant.return_value = None
    repo.lock_for_tenant.return_value = None

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.get(f"/v1/missions/{mission_id}/task-graph")

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))


def test_mission_task_graph_upsert_hides_cross_tenant_mission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    repo = MagicMock()
    repo.get_for_tenant.return_value = None
    repo.lock_for_tenant.return_value = None

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.put(f"/v1/missions/{mission_id}/task-graph", json=_valid_task_graph_payload())

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    repo.lock_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    repo.update_metadata.assert_not_called()


def test_mission_task_graph_validation_rejects_duplicate_node_keys() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    payload = _valid_task_graph_payload()
    payload["nodes"][1]["node_key"] = "collect-signals"
    payload["nodes"][1]["key"] = "collect-signals"

    repo = MagicMock()
    repo.get_for_tenant.return_value = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_INTAKE_METADATA_KEY: {"schema_version": 1}},
    )

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.put(f"/v1/missions/{mission_id}/task-graph", json=payload)

    assert response.status_code == 422
    assert "node_key values must be unique" in response.text
    repo.update_metadata.assert_not_called()


def test_mission_task_graph_validation_rejects_edge_to_missing_node() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    payload = _valid_task_graph_payload()
    payload["edges"][0]["to_node_key"] = "missing-node"

    repo = MagicMock()
    repo.get_for_tenant.return_value = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_INTAKE_METADATA_KEY: {"schema_version": 1}},
    )

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.put(f"/v1/missions/{mission_id}/task-graph", json=payload)

    assert response.status_code == 422
    assert "edge target must reference an existing node_key" in response.text
    repo.update_metadata.assert_not_called()


def test_mission_task_graph_validation_rejects_cycle() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    payload = _valid_task_graph_payload()
    payload["edges"].append(
        {
            "from_node_key": "draft-recommendations",
            "to_node_key": "collect-signals",
            "dependency_type": "depends_on",
            "metadata": {},
        }
    )

    repo = MagicMock()
    repo.get_for_tenant.return_value = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_INTAKE_METADATA_KEY: {"schema_version": 1}},
    )

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.put(f"/v1/missions/{mission_id}/task-graph", json=payload)

    assert response.status_code == 422
    assert "task graph must be a DAG" in response.text
    repo.update_metadata.assert_not_called()


def _valid_materialization_payload(capability_id: str | None = None) -> dict[str, object]:
    selection: dict[str, object] = {
        "node_key": "collect-signals",
        "capability_name": "crm_read",
        "capability_version": "1.0.0",
        "selection_reason": "Matches the read-only CRM research node contract.",
        "selected_by": "planner-contract-test",
        "alternatives_considered": ["manual_export"],
    }
    if capability_id is not None:
        selection["capability_id"] = capability_id
    return {
        "materialization_status": "validated",
        "materialization_source": "mission_plan",
        "materialization_source_version": "1",
        "planner_provenance": {
            "planner_type": "contract_planner",
            "planner_id": "planner-v1",
            "planning_run_id": "run-123",
            "plan_schema_version": 1,
            "inputs_checksum": "sha256:test-input",
        },
        "capability_selection_provenance": [selection],
        "graph_validation_result": {
            "validation_status": "valid",
            "summary": "Graph shape and capability selections passed contract validation.",
            "validated_at": "2026-05-09T12:00:00Z",
            "checks": [
                {"name": "node_keys", "status": "passed", "details": "All selected nodes exist."},
                {"name": "capabilities", "status": "passed", "details": "Referenced capabilities are visible."},
            ],
        },
        "operator_review": {
            "status": "pending",
            "notes": "Operator has not approved runtime execution.",
        },
        "graph_generation_metadata": {
            "generator": "contract-compiler",
            "generation_mode": "deterministic",
            "generated_at": "2026-05-09T12:00:00Z",
            "compiler_version": "1.0.0",
            "source_plan_version": "1",
            "deterministic_inputs": {"plan_key": "mission_plan", "graph_key": "mission_task_graph"},
        },
        "deterministic_compilation_metadata": {
            "compiler_name": "planner-to-graph-contract-compiler",
            "compiler_version": "1.0.0",
            "compilation_boundary": "planner_contract_to_task_graph_contract",
            "input_fingerprint": "sha256:input",
            "output_fingerprint": "sha256:output",
            "deterministic": True,
        },
        "generation_notes": ["Metadata-only materialization; no runtime queueing."],
    }


def _mission_with_task_graph(tenant_id: uuid.UUID, mission_id: uuid.UUID) -> SimpleNamespace:
    capability_id = str(uuid.uuid4())
    task_graph = {
        "schema_version": 1,
        "mission_id": str(mission_id),
        "graph_status": "approved",
        "graph_version": 7,
        "graph_fingerprint": "sha256:existing-graph",
        "nodes": [
            {
                "key": "collect-signals",
                "name": "Collect approved signals",
                "intended_task_type": "crm_research",
                "capability_references": [
                    {
                        "capability_id": capability_id,
                        "name": "crm_read",
                        "version": "1.0.0",
                        "purpose": "Read approved CRM opportunity records.",
                    }
                ],
                "input_contract": {"sources": ["crm"], "scope": "stale qualified opportunities"},
                "expected_output_contract": {"artifact": "signal_summary"},
                "risk_level": "low",
                "approval_required": False,
                "execution_constraints": {"read_only": True},
                "operator_notes": "Use tenant-approved CRM fields only.",
            },
            {
                "key": "draft-recommendations",
                "name": "Draft recommendations",
                "intended_task_type": "recommendation_draft",
                "capability_references": [{"name": "analysis", "purpose": "Prepare recommendations."}],
                "input_contract": {"requires": "signal_summary"},
                "expected_output_contract": {"artifact": "recommendation_set"},
                "risk_level": "medium",
                "approval_required": True,
                "execution_constraints": {"no_customer_contact": True},
                "operator_notes": "Do not queue or dispatch from this graph.",
            },
        ],
        "edges": [
            {
                "from_node_key": "collect-signals",
                "to_node_key": "draft-recommendations",
                "dependency_type": "depends_on",
                "description": "Recommendations require collected CRM signals.",
            }
        ],
        "operator_notes": "Contract only; future materialization will review this graph.",
        "validation_metadata": {"validation_status": "valid"},
    }
    return _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={
            MISSION_INTAKE_METADATA_KEY: {"schema_version": 1},
            "mission_plan": {"schema_version": 1, "planning_status": "approved"},
            MISSION_TASK_GRAPH_METADATA_KEY: task_graph,
        },
    )


def test_graph_materialization_persists_metadata_without_queueing_or_runtime_calls() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    original_graph = mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]

    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    mission_repo.update_metadata.side_effect = _update_metadata
    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=capability_id)

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.post(
            f"/v1/missions/{mission_id}/materialize-graph",
            json=_valid_materialization_payload(str(capability_id)),
        )

    assert response.status_code == 200
    body = response.json()
    materialization = body["materialization"]
    assert materialization["schema_version"] == 1
    assert materialization["mission_id"] == str(mission_id)
    assert materialization["materialization_status"] == "validated"
    assert materialization["materialization_version"] == 1
    assert materialization["planner_provenance"]["planner_type"] == "contract_planner"
    assert materialization["capability_selection_provenance"][0]["capability_id"] == str(capability_id)
    assert materialization["graph_validation_result"]["validation_status"] == "valid"
    assert materialization["operator_review"]["status"] == "pending"
    assert materialization["deterministic_compilation_metadata"]["deterministic"] is True
    assert materialization["graph_reference"]["node_count"] == 2
    assert materialization["graph_reference"]["graph_version"] == 7
    assert materialization["graph_reference"]["graph_fingerprint"] == "sha256:existing-graph"
    persisted_metadata = mission_repo.update_metadata.call_args.kwargs["metadata_json"]
    assert persisted_metadata[MISSION_TASK_GRAPH_METADATA_KEY] == original_graph
    assert MISSION_GRAPH_MATERIALIZATION_METADATA_KEY in persisted_metadata
    mission_repo.lock_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    capability_repo.get_visible_for_tenant.assert_called_once_with(
        capability_id=capability_id, tenant_id=str(tenant_id)
    )
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_graph_materialization_read_uses_tenant_scoped_repository_query() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    materialization = {"schema_version": 1, "materialization_status": "validated"}
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_GRAPH_MATERIALIZATION_METADATA_KEY: materialization},
    )
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.get(f"/v1/missions/{mission_id}/materialization")

    assert response.status_code == 200
    assert response.json()["materialization"] == materialization
    repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))


def test_graph_materialization_read_hides_cross_tenant_mission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    repo = MagicMock()
    repo.get_for_tenant.return_value = None
    repo.lock_for_tenant.return_value = None

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.get(f"/v1/missions/{mission_id}/materialization")

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))


def test_graph_materialization_update_increments_version_and_preserves_existing_graph() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY] = {
        "schema_version": 1,
        "materialization_version": 3,
        "materialized_at": "2026-05-09T11:00:00+00:00",
    }
    original_graph = mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    repo.update_metadata.side_effect = _update_metadata

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.CapabilityRepository") as capability_repo_cls,
    ):
        response = client.post(
            f"/v1/missions/{mission_id}/materialize-graph",
            json=_valid_materialization_payload(),
        )

    assert response.status_code == 200
    materialization = response.json()["materialization"]
    assert materialization["materialization_version"] == 4
    assert materialization["materialized_at"] == "2026-05-09T11:00:00+00:00"
    assert repo.update_metadata.call_args.kwargs["metadata_json"][MISSION_TASK_GRAPH_METADATA_KEY] == original_graph
    capability_repo_cls.return_value.get_visible_for_tenant.assert_not_called()


def test_graph_materialization_rejects_missing_task_graph() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_INTAKE_METADATA_KEY: {"schema_version": 1}},
    )
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=repo):
        response = client.post(
            f"/v1/missions/{mission_id}/materialize-graph",
            json=_valid_materialization_payload(),
        )

    assert response.status_code == 400
    assert response.json() == {"detail": "mission task graph is required before materialization"}
    repo.update_metadata.assert_not_called()


def test_graph_materialization_rejects_missing_capability_id() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = None

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
    ):
        response = client.post(
            f"/v1/missions/{mission_id}/materialize-graph",
            json=_valid_materialization_payload(str(capability_id)),
        )

    assert response.status_code == 400
    assert response.json() == {"detail": f"capability not found for tenant: {capability_id}"}
    mission_repo.update_metadata.assert_not_called()


def test_graph_materialization_validation_requires_structured_validation_summary() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    payload = _valid_materialization_payload()
    payload["graph_validation_result"] = {"validation_status": "valid", "summary": " "}

    mission = _mission_with_task_graph(tenant_id, mission_id)
    with patch("backend.api.routes.mission.MissionRepository") as repo_cls:
        repo_cls.return_value.get_for_tenant.return_value = mission
        repo_cls.return_value.lock_for_tenant.return_value = mission

        response = client.post(f"/v1/missions/{mission_id}/materialize-graph", json=payload)

    assert response.status_code == 422
    assert "graph validation summary is required" in response.text


def test_runtime_admission_rejects_capability_override_conflicting_with_materialization() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    materialized_capability_id = uuid.uuid4()
    override_capability_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    task_graph = mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]
    task_graph["nodes"][0]["capability_references"] = [
        {"capability_id": str(materialized_capability_id), "name": "crm_read", "version": "1.0.0"}
    ]
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY] = {
        "schema_version": 1,
        "materialization_status": "approved",
        "materialization_version": 1,
        "graph_reference": {
            "metadata_key": MISSION_TASK_GRAPH_METADATA_KEY,
            "graph_version": task_graph["graph_version"],
            "graph_fingerprint": task_graph["graph_fingerprint"],
        },
        "capability_selection_provenance": [
            {
                "node_key": "collect-signals",
                "capability_id": str(materialized_capability_id),
                "selection_reason": "validated by materialization",
            }
        ],
    }
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []
    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = SimpleNamespace(
        id=override_capability_id, tenant_id=str(tenant_id)
    )

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.post(
            f"/v1/missions/{mission_id}/runtime-admission",
            json={
                "admission_status": "admitted",
                "admitted_by": "operator",
                "selected_nodes": [
                    {
                        "node_key": "collect-signals",
                        "capability_id": str(override_capability_id),
                    }
                ],
            },
        )

    assert response.status_code == 400
    assert "conflicts with materialization" in response.text
    repo.update_metadata.assert_not_called()
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_runtime_admission_rejects_unregistered_name_only_capability_reference() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    task_graph = mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]
    task_graph["nodes"][0]["capability_references"] = [{"name": "missing_capability", "version": "1.0.0"}]
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY] = {
        "schema_version": 1,
        "materialization_status": "approved",
        "materialization_version": 1,
        "graph_reference": {
            "metadata_key": MISSION_TASK_GRAPH_METADATA_KEY,
            "graph_version": task_graph["graph_version"],
            "graph_fingerprint": task_graph["graph_fingerprint"],
        },
        "capability_selection_provenance": [
            {
                "node_key": "collect-signals",
                "capability_name": "missing_capability",
                "capability_version": "1.0.0",
                "selection_reason": "name-only test",
            }
        ],
    }
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []
    capability_repo = MagicMock()
    capability_repo.get_conflict_for_scope.return_value = None

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.post(
            f"/v1/missions/{mission_id}/runtime-admission",
            json={
                "admission_status": "admitted",
                "admitted_by": "operator",
                "selected_nodes": [{"node_key": "collect-signals"}],
            },
        )

    assert response.status_code == 400
    assert "lacks visible capability reference" in response.text
    repo.update_metadata.assert_not_called()
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_materialization_update_supersedes_existing_runtime_admission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    task_graph = mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY] = {
        "schema_version": 1,
        "materialization_status": "approved",
        "materialization_version": 1,
        "materialized_at": "2026-05-09T00:00:00+00:00",
        "graph_reference": {
            "metadata_key": MISSION_TASK_GRAPH_METADATA_KEY,
            "graph_version": task_graph["graph_version"],
            "graph_fingerprint": task_graph["graph_fingerprint"],
        },
    }
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY] = {
        "schema_version": 1,
        "admission_status": "admitted",
        "admission_version": 1,
        "admitted_at": "2026-05-09T00:01:00+00:00",
    }
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    repo.update_metadata.side_effect = _update_metadata

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.post(
            f"/v1/missions/{mission_id}/materialize-graph",
            json=_valid_materialization_payload(),
        )

    assert response.status_code == 200
    persisted_metadata = repo.update_metadata.call_args.kwargs["metadata_json"]
    admission = persisted_metadata[MISSION_RUNTIME_ADMISSION_METADATA_KEY]
    assert admission["admission_status"] == "superseded"
    assert admission["superseded_reason"] == "graph_materialization_replaced"
    assert admission["superseded_by_materialization_version"] == 2
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_runtime_admission_resets_admitted_at_after_supersession() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    task_graph = mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]
    task_graph["nodes"][0]["capability_references"] = [
        {"capability_id": str(capability_id), "name": "crm_read", "version": "1.0.0"}
    ]
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY] = {
        "schema_version": 1,
        "materialization_status": "approved",
        "materialization_version": 1,
        "graph_reference": {
            "metadata_key": MISSION_TASK_GRAPH_METADATA_KEY,
            "graph_version": task_graph["graph_version"],
            "graph_fingerprint": task_graph["graph_fingerprint"],
        },
        "capability_selection_provenance": [
            {
                "node_key": "collect-signals",
                "capability_id": str(capability_id),
                "selection_reason": "validated by materialization",
            }
        ],
    }
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY] = {
        "schema_version": 1,
        "admission_status": "superseded",
        "admission_version": 3,
        "admitted_at": "2026-05-09T00:01:00+00:00",
    }
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    repo.update_metadata.side_effect = _update_metadata
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []
    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=capability_id, tenant_id=str(tenant_id))

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.post(
            f"/v1/missions/{mission_id}/runtime-admission",
            json={
                "admission_status": "admitted",
                "admitted_by": "operator",
                "selected_nodes": [{"node_key": "collect-signals"}],
            },
        )

    assert response.status_code == 200
    admitted_at = response.json()["runtime_admission"]["admitted_at"]
    assert admitted_at != "2026-05-09T00:01:00+00:00"
    assert response.json()["runtime_admission"]["admission_version"] == 4
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_mission_lifecycle_returns_contract_metadata_and_related_summaries_without_runtime_side_effects() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    timestamp = datetime(2026, 5, 9, 13, 0, tzinfo=UTC)
    metadata = {
        MISSION_INTAKE_METADATA_KEY: {"schema_version": 1, "priority": "high"},
        MISSION_PLAN_METADATA_KEY: {"schema_version": 1, "planning_status": "approved"},
        MISSION_TASK_GRAPH_METADATA_KEY: _valid_task_graph_payload(),
        MISSION_GRAPH_MATERIALIZATION_METADATA_KEY: {
            "schema_version": 1,
            "materialization_status": "validated",
            "materialization_version": 1,
        },
        MISSION_RUNTIME_ADMISSION_METADATA_KEY: {
            "schema_version": 1,
            "admission_status": "admitted",
            "execution_task_records": [],
        },
    }
    mission = _mission_with_metadata(tenant_id=tenant_id, mission_id=mission_id, metadata_json=metadata)
    evidence = SimpleNamespace(
        id=uuid.uuid4(),
        evidence_type="artifact",
        evidence_source="contract-test",
        collection_status="collected",
        confidence=0.91,
        created_at=timestamp,
        updated_at=timestamp,
    )
    review = SimpleNamespace(
        id=uuid.uuid4(),
        review_status="completed",
        review_decision="approved",
        reviewer_type="human",
        confidence=0.86,
        created_at=timestamp,
        updated_at=timestamp,
    )
    retrieval = SimpleNamespace(
        id=uuid.uuid4(),
        retrieval_strategy="keyword",
        retrieval_status="completed",
        confidence=0.77,
        created_at=timestamp,
        updated_at=timestamp,
    )
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    evidence_repo = MagicMock()
    evidence_repo.list_for_mission.return_value = [evidence]
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = [review]
    retrieval_repo = MagicMock()
    retrieval_repo.list_for_mission.return_value = [retrieval]

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.EvidenceRepository", return_value=evidence_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.RetrievalContractRepository", return_value=retrieval_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
        patch("backend.api.routes.mission.QuotaEnforcementService") as quota_cls,
    ):
        response = client.get(f"/v1/missions/{mission_id}/lifecycle")

    assert response.status_code == 200
    body = response.json()
    assert body["mission"]["mission_id"] == str(mission_id)
    assert body["mission"]["tenant_id"] == str(tenant_id)
    assert body["mission"]["status"] == "planned"
    assert body["intake"] == metadata[MISSION_INTAKE_METADATA_KEY]
    assert body["plan"] == metadata[MISSION_PLAN_METADATA_KEY]
    assert body["task_graph"] == metadata[MISSION_TASK_GRAPH_METADATA_KEY]
    assert body["materialization"] == metadata[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY]
    assert body["runtime_admission"] == metadata[MISSION_RUNTIME_ADMISSION_METADATA_KEY]
    assert body["evidence"]["count"] == 1
    assert body["evidence"]["records"][0]["evidence_id"] == str(evidence.id)
    assert body["outcome_reviews"]["count"] == 1
    assert body["outcome_reviews"]["records"][0]["review_id"] == str(review.id)
    assert body["memory_promotions"] == {"count": 0, "records": []}
    assert body["retrieval_contracts"]["count"] == 1
    assert body["retrieval_contracts"]["records"][0]["retrieval_id"] == str(retrieval.id)
    assert body["completeness"] == {
        "has_intake": True,
        "has_plan": True,
        "has_task_graph": True,
        "has_materialization": True,
        "has_runtime_admission": True,
        "has_evidence": True,
        "has_outcome_review": True,
        "has_memory_promotions": False,
        "has_retrieval_contracts": True,
    }
    assert body["missing_next_steps"] == []
    assert body["optional_closeout_steps"] == ["review_memory_promotion"]
    mission_repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    evidence_repo.list_for_mission.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    outcome_repo.list_for_mission.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    retrieval_repo.list_for_mission.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    mission_repo.add.assert_not_called()
    mission_repo.update_metadata.assert_not_called()
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()
    quota_cls.assert_not_called()


def test_mission_lifecycle_adapts_legacy_v1_task_graph() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.EvidenceRepository") as evidence_repo_cls,
        patch("backend.api.routes.mission.OutcomeReviewRepository") as outcome_repo_cls,
        patch("backend.api.routes.mission.RetrievalContractRepository") as retrieval_repo_cls,
    ):
        evidence_repo_cls.return_value.list_for_mission.return_value = []
        outcome_repo_cls.return_value.list_for_mission.return_value = []
        retrieval_repo_cls.return_value.list_for_mission.return_value = []
        response = client.get(f"/v1/missions/{mission_id}/lifecycle")

    assert response.status_code == 200
    body = response.json()
    assert body["completeness"]["has_task_graph"] is True
    assert "create_task_graph" not in body["missing_next_steps"]
    assert body["task_graph"]["nodes"][0]["node_key"] == "collect-signals"
    assert body["task_graph"]["nodes"][0]["key"] == "collect-signals"
    assert body["task_graph"]["graph_version"] == 7
    assert body["task_graph"]["graph_fingerprint"] == "sha256:existing-graph"


def test_mission_lifecycle_invalid_task_graph_returns_409() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_TASK_GRAPH_METADATA_KEY: {"schema_version": 2}},
    )
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.EvidenceRepository") as evidence_repo_cls,
        patch("backend.api.routes.mission.OutcomeReviewRepository") as outcome_repo_cls,
        patch("backend.api.routes.mission.RetrievalContractRepository") as retrieval_repo_cls,
    ):
        evidence_repo_cls.return_value.list_for_mission.return_value = []
        outcome_repo_cls.return_value.list_for_mission.return_value = []
        retrieval_repo_cls.return_value.list_for_mission.return_value = []
        response = client.get(f"/v1/missions/{mission_id}/lifecycle")

    assert response.status_code == 409
    assert "unsupported mission task graph metadata schema_version" in response.text


def test_mission_lifecycle_reports_missing_next_steps_when_layers_are_absent() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_INTAKE_METADATA_KEY: {"schema_version": 1}},
    )
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.EvidenceRepository") as evidence_repo_cls,
        patch("backend.api.routes.mission.OutcomeReviewRepository") as outcome_repo_cls,
        patch("backend.api.routes.mission.RetrievalContractRepository") as retrieval_repo_cls,
    ):
        evidence_repo_cls.return_value.list_for_mission.return_value = []
        outcome_repo_cls.return_value.list_for_mission.return_value = []
        retrieval_repo_cls.return_value.list_for_mission.return_value = []
        response = client.get(f"/v1/missions/{mission_id}/lifecycle")

    assert response.status_code == 200
    body = response.json()
    assert body["completeness"] == {
        "has_intake": True,
        "has_plan": False,
        "has_task_graph": False,
        "has_materialization": False,
        "has_runtime_admission": False,
        "has_evidence": False,
        "has_outcome_review": False,
        "has_memory_promotions": False,
        "has_retrieval_contracts": False,
    }
    assert body["missing_next_steps"] == [
        "create_mission_plan",
        "create_task_graph",
        "materialize_task_graph",
        "admit_graph_to_runtime",
    ]
    assert body["optional_closeout_steps"] == [
        "attach_evidence",
        "create_outcome_review",
        "review_memory_promotion",
        "create_retrieval_contract",
    ]
    assert body["plan"] is None
    assert body["task_graph"] is None
    assert body["materialization"] is None
    assert body["runtime_admission"] is None
    assert body["evidence"] == {"count": 0, "records": []}
    assert body["outcome_reviews"] == {"count": 0, "records": []}
    assert body["retrieval_contracts"] == {"count": 0, "records": []}


def test_mission_lifecycle_treats_superseded_runtime_admission_as_incomplete() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={
            MISSION_INTAKE_METADATA_KEY: {"schema_version": 1},
            MISSION_PLAN_METADATA_KEY: {"schema_version": 1},
            MISSION_TASK_GRAPH_METADATA_KEY: _valid_task_graph_payload(),
            MISSION_GRAPH_MATERIALIZATION_METADATA_KEY: {
                "schema_version": 1,
                "materialization_status": "approved",
            },
            MISSION_RUNTIME_ADMISSION_METADATA_KEY: {
                "schema_version": 1,
                "admission_status": "superseded",
            },
        },
    )
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    evidence_repo = MagicMock()
    evidence_repo.list_for_mission.return_value = []
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []
    retrieval_repo = MagicMock()
    retrieval_repo.list_for_mission.return_value = []

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.EvidenceRepository", return_value=evidence_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.RetrievalContractRepository", return_value=retrieval_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.get(f"/v1/missions/{mission_id}/lifecycle")

    assert response.status_code == 200
    body = response.json()
    assert body["runtime_admission"]["admission_status"] == "superseded"
    assert body["completeness"]["has_runtime_admission"] is False
    assert "admit_graph_to_runtime" in body["missing_next_steps"]
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_mission_lifecycle_treats_non_admitted_runtime_status_as_incomplete() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={
            MISSION_INTAKE_METADATA_KEY: {"schema_version": 1},
            MISSION_PLAN_METADATA_KEY: {"schema_version": 1},
            MISSION_TASK_GRAPH_METADATA_KEY: _valid_task_graph_payload(),
            MISSION_GRAPH_MATERIALIZATION_METADATA_KEY: {
                "schema_version": 1,
                "materialization_status": "approved",
            },
            MISSION_RUNTIME_ADMISSION_METADATA_KEY: {
                "schema_version": 1,
                "admission_status": "validated",
            },
        },
    )
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    evidence_repo = MagicMock()
    evidence_repo.list_for_mission.return_value = []
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []
    retrieval_repo = MagicMock()
    retrieval_repo.list_for_mission.return_value = []

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.EvidenceRepository", return_value=evidence_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.RetrievalContractRepository", return_value=retrieval_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.get(f"/v1/missions/{mission_id}/lifecycle")

    assert response.status_code == 200
    body = response.json()
    assert body["runtime_admission"]["admission_status"] == "validated"
    assert body["completeness"]["has_runtime_admission"] is False
    assert "admit_graph_to_runtime" in body["missing_next_steps"]
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_mission_lifecycle_hides_cross_tenant_mission_without_loading_related_layers() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = None
    mission_repo.lock_for_tenant.return_value = None

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.EvidenceRepository") as evidence_repo_cls,
        patch("backend.api.routes.mission.OutcomeReviewRepository") as outcome_repo_cls,
        patch("backend.api.routes.mission.RetrievalContractRepository") as retrieval_repo_cls,
    ):
        response = client.get(f"/v1/missions/{mission_id}/lifecycle")

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    mission_repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    evidence_repo_cls.assert_not_called()
    outcome_repo_cls.assert_not_called()
    retrieval_repo_cls.assert_not_called()


def _mission_with_runtime_admission_layers(
    *, tenant_id: uuid.UUID, mission_id: uuid.UUID, materialization_status: str = "validated"
) -> SimpleNamespace:
    mission = _mission_with_task_graph(tenant_id, mission_id)
    task_graph = mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY] = {
        "schema_version": 1,
        "mission_id": str(mission_id),
        "materialization_status": materialization_status,
        "materialization_version": 1,
        "capability_selection_provenance": [
            {
                "node_key": "collect-signals",
                "capability_name": "crm_read",
                "selection_reason": "Matches node contract.",
            }
        ],
        "graph_reference": {
            "metadata_key": MISSION_TASK_GRAPH_METADATA_KEY,
            "schema_version": 1,
            "graph_status": task_graph["graph_status"],
            "graph_version": task_graph["graph_version"],
            "graph_fingerprint": task_graph["graph_fingerprint"],
            "node_count": len(task_graph["nodes"]),
            "edge_count": len(task_graph["edges"]),
        },
    }
    return mission


def _valid_runtime_admission_payload(
    *, node_key: str = "collect-signals", capability_id: uuid.UUID | None = None, adapter_id: uuid.UUID | None = None
) -> dict[str, object]:
    selected_node: dict[str, object] = {
        "node_key": node_key,
        "runtime_task_type": "crm_research",
        "operator_notes": "Admission only; do not queue.",
    }
    if capability_id is not None:
        selected_node["capability_id"] = str(capability_id)
    if adapter_id is not None:
        selected_node["adapter_id"] = str(adapter_id)
    return {
        "admission_status": "validated",
        "admitted_by": "operator@example.com",
        "selected_nodes": [selected_node],
        "validation_notes": ["Adapter execution remains future work."],
    }


def test_runtime_admission_persists_metadata_without_queueing_or_runtime_calls() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    adapter_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_INTAKE_METADATA_KEY]["preserved"] = True
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    mission_repo.update_metadata.side_effect = _update_metadata
    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=capability_id)
    adapter_repo = MagicMock()
    adapter_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=adapter_id)
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.CapabilityAdapterRepository", return_value=adapter_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.post(
            f"/v1/missions/{mission_id}/runtime-admission",
            json=_valid_runtime_admission_payload(capability_id=capability_id, adapter_id=adapter_id),
        )

    assert response.status_code == 200
    admission = response.json()["runtime_admission"]
    assert admission["schema_version"] == 1
    assert admission["mission_id"] == str(mission_id)
    assert admission["admission_status"] == "validated"
    # Authenticated principal remints admitted_by (client body is not authority).
    assert admission["admitted_by"] == "test-user"
    assert admission["graph_reference"]["graph_version"] == 7
    assert admission["graph_reference"]["graph_fingerprint"] == "sha256:existing-graph"
    assert admission["materialization_reference"]["materialization_version"] == 1
    assert admission["selected_nodes"][0]["node_key"] == "collect-signals"
    assert admission["selected_nodes"][0]["runtime_task_type"] == "crm_research"
    assert admission["selected_nodes"][0]["capability_id"] == str(capability_id)
    assert admission["selected_nodes"][0]["adapter_id"] == str(adapter_id)
    assert admission["execution_task_records"] == []
    assert admission["runtime_authority"] == {
        "creates_execution_tasks": False,
        "enqueues_work": False,
        "dispatches_workers": False,
        "requires_explicit_queue_admission_for_execution": True,
    }
    persisted_metadata = mission_repo.update_metadata.call_args.kwargs["metadata_json"]
    assert persisted_metadata[MISSION_INTAKE_METADATA_KEY]["preserved"] is True
    assert persisted_metadata[MISSION_TASK_GRAPH_METADATA_KEY] == mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]
    assert persisted_metadata[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY]["materialization_status"] == "validated"
    capability_repo.get_visible_for_tenant.assert_called_once_with(
        capability_id=capability_id, tenant_id=str(tenant_id)
    )
    adapter_repo.get_visible_for_tenant.assert_called_once_with(adapter_id=adapter_id, tenant_id=str(tenant_id))
    outcome_repo.list_for_mission.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_runtime_admission_rejects_forged_ui_admitted_by_and_remints_server_identity() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    adapter_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    mission_repo.update_metadata.side_effect = _update_metadata
    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=capability_id)
    adapter_repo = MagicMock()
    adapter_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=adapter_id)
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []

    payload = _valid_runtime_admission_payload(capability_id=capability_id, adapter_id=adapter_id)
    payload["admitted_by"] = "mission-dispatch-ui"

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.CapabilityAdapterRepository", return_value=adapter_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository"),
        patch("backend.api.routes.mission.MissionExecutor"),
        patch("backend.api.routes.mission.ExecutionCoordinator"),
    ):
        response = client.post(f"/v1/missions/{mission_id}/runtime-admission", json=payload)

    assert response.status_code == 200
    # Forged UI identity is ignored; authenticated principal is reminted.
    assert response.json()["runtime_admission"]["admitted_by"] == "test-user"
    assert response.json()["runtime_admission"]["admitted_by"] != "mission-dispatch-ui"


def test_runtime_admission_empty_selected_nodes_derives_from_compiled_graph() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    adapter_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    # Ensure tool.invoke node exists for bridge provision path.
    mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]["nodes"] = [
        {
            "key": "ability-web-research",
            "node_key": "ability-web-research",
            "intended_task_type": "tool.invoke",
            "capability_references": [],
            "input_contract": {
                "tool_invocation": {
                    "action": "web.research",
                    "input": {"query": "roofing", "include_public_search": True},
                }
            },
        }
    ]
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY]["graph_reference"]["node_count"] = 1
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY]["capability_selection_provenance"] = [
        {"node_key": "ability-web-research", "capability_name": "bridge_web_research"}
    ]
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    mission_repo.update_metadata.side_effect = _update_metadata
    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=capability_id)
    adapter_repo = MagicMock()
    adapter_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=adapter_id)
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.CapabilityAdapterRepository", return_value=adapter_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository"),
        patch("backend.api.routes.mission.MissionExecutor"),
        patch("backend.api.routes.mission.ExecutionCoordinator"),
        patch(
            "backend.api.routes.mission.provision_bridge_runtime_authority",
            return_value={
                "mission_id": str(mission_id),
                "tenant_id": str(tenant_id),
                "node_authorities": [
                    {
                        "node_key": "ability-web-research",
                        "action": "web.research",
                        "capability_id": str(capability_id),
                        "adapter_id": str(adapter_id),
                        "capability_name": "bridge_web_research",
                    }
                ],
            },
        ) as provision_mock,
    ):
        response = client.post(
            f"/v1/missions/{mission_id}/runtime-admission",
            json={"admission_status": "admitted", "auto_provision_authority": True, "selected_nodes": []},
        )

    assert response.status_code == 200, response.text
    provision_mock.assert_called_once()
    admission = response.json()["runtime_admission"]
    assert admission["admission_status"] == "admitted"
    assert admission["admitted_by"] == "test-user"
    assert len(admission["selected_nodes"]) == 1
    assert admission["selected_nodes"][0]["node_key"] == "ability-web-research"
    assert admission["selected_nodes"][0]["runtime_task_type"] == "tool.invoke"
    assert admission["selected_nodes"][0]["capability_id"] == str(capability_id)
    assert admission["selected_nodes"][0]["adapter_id"] == str(adapter_id)
    assert any("Server-derived" in note for note in (admission.get("validation_result") or {}).get("gaps", []))


def test_runtime_admission_read_uses_tenant_scoped_repository_query() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    runtime_admission = {"schema_version": 1, "admission_status": "validated"}
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={MISSION_RUNTIME_ADMISSION_METADATA_KEY: runtime_admission},
    )
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo):
        response = client.get(f"/v1/missions/{mission_id}/runtime-admission")

    assert response.status_code == 200
    assert response.json()["runtime_admission"] == runtime_admission
    mission_repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))


def test_runtime_admission_is_tenant_scoped() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = None
    mission_repo.lock_for_tenant.return_value = None

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.CapabilityRepository") as capability_repo_cls,
        patch("backend.api.routes.mission.CapabilityAdapterRepository") as adapter_repo_cls,
        patch("backend.api.routes.mission.OutcomeReviewRepository") as outcome_repo_cls,
    ):
        response = client.post(f"/v1/missions/{mission_id}/runtime-admission", json=_valid_runtime_admission_payload())

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    mission_repo.lock_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    mission_repo.update_metadata.assert_not_called()
    capability_repo_cls.assert_not_called()
    adapter_repo_cls.assert_not_called()
    outcome_repo_cls.assert_not_called()


def test_runtime_admission_rejects_missing_task_graph() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_metadata(tenant_id=tenant_id, mission_id=mission_id, metadata_json={})
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo):
        response = client.post(f"/v1/missions/{mission_id}/runtime-admission", json=_valid_runtime_admission_payload())

    assert response.status_code == 400
    assert response.json() == {"detail": "mission task graph is required before runtime admission"}
    mission_repo.update_metadata.assert_not_called()


def test_runtime_admission_rejects_missing_materialization() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo):
        response = client.post(f"/v1/missions/{mission_id}/runtime-admission", json=_valid_runtime_admission_payload())

    assert response.status_code == 400
    assert response.json() == {"detail": "mission graph materialization is required before runtime admission"}
    mission_repo.update_metadata.assert_not_called()


def test_runtime_admission_rejects_superseded_materialization() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_runtime_admission_layers(
        tenant_id=tenant_id, mission_id=mission_id, materialization_status="superseded"
    )
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo):
        response = client.post(f"/v1/missions/{mission_id}/runtime-admission", json=_valid_runtime_admission_payload())

    assert response.status_code == 400
    assert response.json() == {"detail": "superseded graph materialization cannot be admitted"}
    mission_repo.update_metadata.assert_not_called()


def test_runtime_admission_rejects_materialization_graph_fingerprint_mismatch() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY]["graph_reference"]["graph_fingerprint"] = (
        "sha256:stale"
    )
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    with patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo):
        response = client.post(f"/v1/missions/{mission_id}/runtime-admission", json=_valid_runtime_admission_payload())

    assert response.status_code == 400
    assert response.json() == {"detail": "materialization graph reference does not match current task graph"}
    mission_repo.update_metadata.assert_not_called()


def test_runtime_admission_rejects_missing_selected_node() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository") as outcome_repo_cls,
    ):
        outcome_repo_cls.return_value.list_for_mission.return_value = []
        response = client.post(
            f"/v1/missions/{mission_id}/runtime-admission",
            json=_valid_runtime_admission_payload(node_key="missing-node"),
        )

    assert response.status_code == 400
    assert response.json() == {"detail": "runtime admission references missing node: missing-node"}
    mission_repo.update_metadata.assert_not_called()


def test_runtime_admission_rejects_duplicate_selected_nodes() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    payload = _valid_runtime_admission_payload()
    payload["selected_nodes"] = [payload["selected_nodes"][0], dict(payload["selected_nodes"][0])]

    with patch("backend.api.routes.mission.MissionRepository") as mission_repo_cls:
        response = client.post(f"/v1/missions/{mission_id}/runtime-admission", json=payload)

    assert response.status_code == 422
    assert "runtime admission selected node keys must be unique" in response.text
    mission_repo_cls.assert_not_called()


def test_runtime_admission_rejects_rejected_outcome_review() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = [SimpleNamespace(review_status="approved", review_decision="rejected")]

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
    ):
        response = client.post(f"/v1/missions/{mission_id}/runtime-admission", json=_valid_runtime_admission_payload())

    assert response.status_code == 400
    assert response.json() == {"detail": "rejected outcome review blocks runtime admission"}
    mission_repo.update_metadata.assert_not_called()


def test_runtime_admission_uses_canonical_auto_provisioning_without_graft_veto() -> None:
    """Unselected graph nodes are handled by the admission owner, never GRAFT."""

    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.provision_bridge_runtime_authority") as provision,
    ):
        provision.return_value = {"node_authorities": []}
        response = client.post(
            f"/v1/missions/{mission_id}/runtime-admission",
            json={"admission_status": "validated", "selected_nodes": [], "auto_provision_authority": True},
        )

    provision.assert_called_once()
    assert response.status_code == 400
    assert response.json() == {"detail": "no runtime-admissible tool.invoke nodes found on compiled task graph"}
    mission_repo.update_metadata.assert_not_called()


def test_runtime_admission_does_not_create_execution_task_rows() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    mission_repo.update_metadata.side_effect = _update_metadata

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository") as outcome_repo_cls,
        patch("backend.api.routes.mission.CapabilityRepository") as capability_repo_cls,
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
    ):
        outcome_repo_cls.return_value.list_for_mission.return_value = []
        capability_repo_cls.return_value.get_visible_for_tenant.return_value = SimpleNamespace(id=uuid.uuid4())
        response = client.post(f"/v1/missions/{mission_id}/runtime-admission", json=_valid_runtime_admission_payload())

    assert response.status_code == 200
    assert response.json()["runtime_admission"]["execution_task_records"] == []
    task_repo_cls.assert_not_called()


def _mission_with_admitted_runtime_admission(
    *,
    tenant_id: uuid.UUID,
    mission_id: uuid.UUID,
    capability_id: uuid.UUID | None = None,
    adapter_id: uuid.UUID | None = None,
) -> SimpleNamespace:
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    task_graph = mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]
    materialization = mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY]
    selected_node: dict[str, object] = {
        "node_key": "collect-signals",
        "runtime_task_type": "crm_research",
        "capability_id": str(capability_id or task_graph["nodes"][0]["capability_references"][0]["capability_id"]),
        "adapter_id": str(adapter_id) if adapter_id is not None else None,
        "graph_node_reference": {"key": "collect-signals", "name": "Collect approved signals"},
        "materialization_selection_reference": materialization["capability_selection_provenance"][0],
        "operator_notes": "Admission only; do not queue.",
    }
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY] = {
        "schema_version": 1,
        "mission_id": str(mission_id),
        "admission_status": "admitted",
        "admission_version": 1,
        "admitted_by": "operator@example.com",
        "admitted_at": "2026-05-09T12:00:00+00:00",
        "updated_at": "2026-05-09T12:00:00+00:00",
        "graph_reference": {
            "metadata_key": MISSION_TASK_GRAPH_METADATA_KEY,
            "schema_version": task_graph["schema_version"],
            "graph_status": task_graph["graph_status"],
            "graph_version": task_graph["graph_version"],
            "graph_fingerprint": task_graph["graph_fingerprint"],
            "node_count": len(task_graph["nodes"]),
        },
        "materialization_reference": {
            "metadata_key": MISSION_GRAPH_MATERIALIZATION_METADATA_KEY,
            "schema_version": materialization["schema_version"],
            "materialization_status": materialization["materialization_status"],
            "materialization_version": materialization["materialization_version"],
            "graph_reference": copy.deepcopy(materialization["graph_reference"]),
        },
        "selected_nodes": [selected_node],
        "validation_result": {
            "validation_status": "valid",
            "summary": "Ready for read-only validation.",
            "checks": [],
            "gaps": [],
        },
        "execution_task_records": [],
        "runtime_authority": {
            "creates_execution_tasks": False,
            "enqueues_work": False,
            "dispatches_workers": False,
            "requires_explicit_queue_admission_for_execution": True,
        },
    }
    return mission


def _readiness_response(
    mission: SimpleNamespace,
    *,
    tenant_id: uuid.UUID,
    mission_id: uuid.UUID,
    capability: object | None = None,
    adapter: object | None = None,
    outcome_reviews: list[object] | None = None,
):
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = capability
    capability_repo.get_conflict_for_scope.return_value = capability
    adapter_repo = MagicMock()
    adapter_repo.get_visible_for_tenant.return_value = adapter
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = outcome_reviews or []

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.CapabilityAdapterRepository", return_value=adapter_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.get(f"/v1/missions/{mission_id}/runtime-readiness")

    return (
        response,
        mission_repo,
        capability_repo,
        adapter_repo,
        outcome_repo,
        task_repo_cls,
        executor_cls,
        coordinator_cls,
    )


def _blocker_codes(body: dict[str, object]) -> set[str]:
    return {blocker["code"] for blocker in body["blockers"]}


def test_runtime_readiness_ready_for_valid_admitted_graph() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    adapter_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(
        tenant_id=tenant_id, mission_id=mission_id, capability_id=capability_id, adapter_id=adapter_id
    )
    response, mission_repo, _, _, _, task_repo_cls, executor_cls, coordinator_cls = _readiness_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
        adapter=SimpleNamespace(id=adapter_id, capability_id=capability_id),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["readiness_status"] == "ready"
    assert body["selected_node_count"] == 1
    assert body["mission_id"] == str(mission_id)
    assert body["tenant_id"] == str(tenant_id)
    assert body["blockers"] == []
    assert body["admission_reference"]["admission_status"] == "admitted"
    mission_repo.update_metadata.assert_not_called()
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_runtime_readiness_false_for_missing_runtime_admission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    response, *_ = _readiness_response(mission, tenant_id=tenant_id, mission_id=mission_id)

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is False
    assert body["readiness_status"] == "incomplete"
    assert "missing_runtime_admission" in _blocker_codes(body)


def test_runtime_readiness_false_for_non_admitted_runtime_admission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["admission_status"] = "validated"
    response, *_ = _readiness_response(mission, tenant_id=tenant_id, mission_id=mission_id)

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is False
    assert "runtime_admission_not_admitted" in _blocker_codes(body)


def test_runtime_readiness_false_for_superseded_runtime_admission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["admission_status"] = "superseded"
    response, *_ = _readiness_response(mission, tenant_id=tenant_id, mission_id=mission_id)

    assert response.status_code == 200
    assert "admission_superseded" in _blocker_codes(response.json())


def test_runtime_readiness_false_for_graph_fingerprint_version_mismatch() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["graph_reference"]["graph_fingerprint"] = (
        "sha256:stale"
    )
    response, *_ = _readiness_response(mission, tenant_id=tenant_id, mission_id=mission_id)

    assert response.status_code == 200
    assert "graph_reference_mismatch" in _blocker_codes(response.json())


def test_runtime_readiness_false_for_materialization_reference_mismatch() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["materialization_reference"][
        "materialization_version"
    ] = 99
    response, *_ = _readiness_response(mission, tenant_id=tenant_id, mission_id=mission_id)

    assert response.status_code == 200
    assert "materialization_reference_mismatch" in _blocker_codes(response.json())


def test_runtime_readiness_false_for_missing_selected_node() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["selected_nodes"][0]["node_key"] = "missing-node"
    response, *_ = _readiness_response(mission, tenant_id=tenant_id, mission_id=mission_id)

    assert response.status_code == 200
    assert "missing_selected_node" in _blocker_codes(response.json())


def test_runtime_readiness_false_for_missing_runtime_task_type() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["selected_nodes"][0].pop("runtime_task_type")
    mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]["nodes"][0].pop("intended_task_type")
    response, *_ = _readiness_response(mission, tenant_id=tenant_id, mission_id=mission_id)

    assert response.status_code == 200
    assert "missing_runtime_task_type" in _blocker_codes(response.json())


def test_runtime_readiness_false_for_invisible_capability() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    response, *_ = _readiness_response(mission, tenant_id=tenant_id, mission_id=mission_id, capability=None)

    assert response.status_code == 200
    assert "capability_not_visible" in _blocker_codes(response.json())


def test_runtime_readiness_false_for_invisible_adapter() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    adapter_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(
        tenant_id=tenant_id, mission_id=mission_id, capability_id=capability_id, adapter_id=adapter_id
    )
    response, *_ = _readiness_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
        adapter=None,
    )

    assert response.status_code == 200
    assert "adapter_not_visible" in _blocker_codes(response.json())


def test_runtime_readiness_false_for_adapter_capability_mismatch() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    adapter_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(
        tenant_id=tenant_id, mission_id=mission_id, capability_id=capability_id, adapter_id=adapter_id
    )
    response, *_ = _readiness_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
        adapter=SimpleNamespace(id=adapter_id, capability_id=uuid.uuid4()),
    )

    assert response.status_code == 200
    assert "adapter_capability_mismatch" in _blocker_codes(response.json())


def test_runtime_readiness_false_for_rejected_outcome_review() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    response, *_ = _readiness_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        outcome_reviews=[SimpleNamespace(review_status="approved", review_decision="rejected")],
    )

    assert response.status_code == 200
    assert "rejected_outcome_review" in _blocker_codes(response.json())


def test_runtime_readiness_is_tenant_scoped() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = None
    mission_repo.lock_for_tenant.return_value = None

    with patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo):
        response = client.get(f"/v1/missions/{mission_id}/runtime-readiness")

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    mission_repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    mission_repo.update_metadata.assert_not_called()


def test_runtime_readiness_false_for_superseded_materialization() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY]["materialization_status"] = "superseded"
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["materialization_reference"][
        "materialization_status"
    ] = "superseded"
    response, *_ = _readiness_response(mission, tenant_id=tenant_id, mission_id=mission_id)

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is False
    assert "materialization_superseded" in _blocker_codes(body)


def test_runtime_readiness_false_for_unbound_adapter_reference() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    adapter_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(
        tenant_id=tenant_id, mission_id=mission_id, capability_id=capability_id, adapter_id=adapter_id
    )
    response, *_ = _readiness_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
        adapter=SimpleNamespace(id=adapter_id, capability_id=None, capability_name=None, capability_version=None),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is False
    assert "adapter_capability_mismatch" in _blocker_codes(body)


def test_runtime_readiness_false_for_rejected_outcome_review_status() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    response, *_ = _readiness_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        outcome_reviews=[SimpleNamespace(review_status="rejected", review_decision="inconclusive")],
    )

    assert response.status_code == 200
    assert "rejected_outcome_review" in _blocker_codes(response.json())


def _preview_response(
    mission: SimpleNamespace,
    *,
    tenant_id: uuid.UUID,
    mission_id: uuid.UUID,
    capability: object | None = None,
    adapter: object | None = None,
    outcome_reviews: list[object] | None = None,
):
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = capability
    capability_repo.get_conflict_for_scope.return_value = capability
    adapter_repo = MagicMock()
    adapter_repo.get_visible_for_tenant.return_value = adapter
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = outcome_reviews or []

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.CapabilityAdapterRepository", return_value=adapter_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository") as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
    ):
        response = client.get(f"/v1/missions/{mission_id}/runtime-task-preview")

    return (
        response,
        mission_repo,
        capability_repo,
        adapter_repo,
        outcome_repo,
        task_repo_cls,
        executor_cls,
        coordinator_cls,
    )


def test_runtime_task_preview_returns_blocked_when_readiness_is_blocked() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(
        tenant_id=tenant_id, mission_id=mission_id, capability_id=capability_id
    )
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["admission_status"] = "validated"
    response, mission_repo, *_ = _preview_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ready"] is False
    assert body["preview_status"] == "blocked"
    assert body["task_count"] == 0
    assert body["tasks"] == []
    assert "runtime_admission_not_admitted" in _blocker_codes(body)
    mission_repo.update_metadata.assert_not_called()


def test_runtime_task_preview_is_deterministic_and_preserves_selected_node_order() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    adapter_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(
        tenant_id=tenant_id, mission_id=mission_id, capability_id=capability_id, adapter_id=adapter_id
    )
    task_graph = mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]
    materialization = mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY]
    task_graph["nodes"][1]["capability_references"] = [
        {"name": "analysis", "version": "1.0.0", "purpose": "Prepare recommendations."}
    ]
    materialization["capability_selection_provenance"].append(
        {
            "node_key": "draft-recommendations",
            "capability_name": "analysis",
            "capability_version": "1.0.0",
            "selection_reason": "Matches recommendation drafting contract.",
        }
    )
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["selected_nodes"] = [
        {
            "node_key": "collect-signals",
            "runtime_task_type": "crm_research",
            "capability_id": str(capability_id),
            "adapter_id": str(adapter_id),
            "graph_node_reference": {"key": "collect-signals", "name": "Collect approved signals"},
            "materialization_selection_reference": materialization["capability_selection_provenance"][0],
            "operator_notes": "Admission only; do not queue.",
        },
        {
            "node_key": "draft-recommendations",
            "runtime_task_type": "recommendation_draft",
            "capability_id": None,
            "adapter_id": None,
            "graph_node_reference": {"key": "draft-recommendations", "name": "Draft recommendations"},
            "materialization_selection_reference": materialization["capability_selection_provenance"][1],
            "operator_notes": "Preview the dependent recommendation task.",
        },
    ]

    response, mission_repo, _, _, _, task_repo_cls, executor_cls, coordinator_cls = _preview_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
        adapter=SimpleNamespace(id=adapter_id, capability_id=capability_id),
    )
    second_response, *_ = _preview_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
        adapter=SimpleNamespace(id=adapter_id, capability_id=capability_id),
    )

    assert response.status_code == 200
    assert second_response.status_code == 200
    body = response.json()
    assert body["ready"] is True
    assert body["preview_status"] == "ready"
    assert body["task_count"] == 2
    assert [task["graph_node_key"] for task in body["tasks"]] == ["collect-signals", "draft-recommendations"]
    assert [task["preview_task_key"] for task in body["tasks"]] == [
        f"mission:{mission_id}:graph:7:node:collect-signals:runtime-task-preview",
        f"mission:{mission_id}:graph:7:node:draft-recommendations:runtime-task-preview",
    ]
    assert body["tasks"] == second_response.json()["tasks"]
    assert body["tasks"][0]["future_execution_task_state"] == "planned"
    assert body["tasks"][0]["runtime_task_type"] == "crm_research"
    assert body["tasks"][0]["capability_reference"]["capability_id"] == str(capability_id)
    assert body["tasks"][0]["adapter_reference"] == {"adapter_id": str(adapter_id)}
    assert (
        body["tasks"][0]["materialization_selection_reference"] == materialization["capability_selection_provenance"][0]
    )
    assert body["tasks"][0]["dependency_keys"] == []
    assert body["tasks"][1]["dependency_keys"] == ["collect-signals"]
    payload = body["tasks"][1]["payload_preview"]
    assert payload == {
        "mission_id": str(mission_id),
        "graph_node_key": "draft-recommendations",
        "graph_version": 7,
        "graph_fingerprint": "sha256:existing-graph",
        "materialization_version": 1,
        "admission_version": 1,
        "runtime_task_type": "recommendation_draft",
        "input_contract": {"requires": "signal_summary"},
        "expected_output_contract": {"artifact": "recommendation_set"},
        "execution_constraints": {"no_customer_contact": True},
        "input_bindings": [],
    }
    assert body["runtime_authority"] == {
        "creates_execution_tasks": False,
        "enqueues_work": False,
        "dispatches_workers": False,
        "calls_executor": False,
        "calls_coordinator": False,
    }
    mission_repo.update_metadata.assert_not_called()
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def test_runtime_task_preview_hides_cross_tenant_mission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = None
    mission_repo.lock_for_tenant.return_value = None

    with patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo):
        response = client.get(f"/v1/missions/{mission_id}/runtime-task-preview")

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    mission_repo.get_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    mission_repo.update_metadata.assert_not_called()


def test_runtime_task_preview_does_not_create_or_dispatch_runtime_work() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(
        tenant_id=tenant_id, mission_id=mission_id, capability_id=capability_id
    )
    response, mission_repo, _, _, _, task_repo_cls, executor_cls, coordinator_cls = _preview_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
    )

    assert response.status_code == 200
    assert response.json()["task_count"] == 1
    mission_repo.update_metadata.assert_not_called()
    task_repo_cls.assert_not_called()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()


def _runtime_task_materialization_response(
    mission: SimpleNamespace,
    *,
    tenant_id: uuid.UUID,
    mission_id: uuid.UUID,
    capability: object | None = None,
    adapter: object | None = None,
    method: str = "post",
):
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission_repo = MagicMock()
    mission_repo.get_for_tenant.return_value = mission
    mission_repo.lock_for_tenant.return_value = mission

    mission_repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    mission_repo.update_metadata.side_effect = _update_metadata
    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = capability
    capability_repo.get_conflict_for_scope.return_value = capability
    adapter_repo = MagicMock()
    adapter_repo.get_visible_for_tenant.return_value = adapter
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []
    task_repo = MagicMock()
    created_tasks = []

    def _add_task(task):
        task.id = uuid.uuid4()
        created_tasks.append(task)
        return task

    task_repo.add.side_effect = _add_task

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.CapabilityAdapterRepository", return_value=adapter_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository", return_value=task_repo) as task_repo_cls,
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
        patch("backend.api.routes.mission.get_queue_adapter") as queue_adapter,
    ):
        if method == "get":
            response = client.get(f"/v1/missions/{mission_id}/runtime-task-materialization")
        else:
            response = client.post(f"/v1/missions/{mission_id}/runtime-task-materialization")

    return response, mission_repo, task_repo, created_tasks, task_repo_cls, executor_cls, coordinator_cls, queue_adapter


def test_runtime_task_materialization_creates_planned_execution_tasks_from_ready_preview() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    adapter_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(
        tenant_id=tenant_id, mission_id=mission_id, capability_id=capability_id, adapter_id=adapter_id
    )
    response, mission_repo, task_repo, created_tasks, _, executor_cls, coordinator_cls, queue_adapter = (
        _runtime_task_materialization_response(
            mission,
            tenant_id=tenant_id,
            mission_id=mission_id,
            capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
            adapter=SimpleNamespace(id=adapter_id, capability_id=capability_id),
        )
    )

    assert response.status_code == 200
    body = response.json()
    assert body["materialization_status"] == "materialized"
    assert body["materialization_version"] == 1
    assert body["task_count"] == 1
    assert len(body["created_execution_task_ids"]) == 1
    assert len(created_tasks) == 1
    created = created_tasks[0]
    assert created.tenant_id == str(tenant_id)
    assert created.mission_id == mission_id
    assert created.status == "planned"
    assert created.metadata_json["runtime_task_type"] == "crm_research"
    assert created.metadata_json["task_type"] == "crm_research"
    assert created.metadata_json["mission_id"] == str(mission_id)
    assert created.metadata_json["graph_node_key"] == "collect-signals"
    assert created.metadata_json["graph_version"] == 7
    assert created.metadata_json["graph_fingerprint"] == "sha256:existing-graph"
    assert created.metadata_json["materialization_version"] == 1
    assert created.metadata_json["admission_version"] == 1
    assert created.metadata_json["capability_reference"]["capability_id"] == str(capability_id)
    assert created.metadata_json["adapter_reference"] == {"adapter_id": str(adapter_id)}
    assert created.metadata_json["dependency_keys"] == []
    assert "materialization_selection_reference" in created.metadata_json
    assert (
        mission.metadata_json["runtime_task_materialization"]["created_execution_task_ids"]
        == body["created_execution_task_ids"]
    )
    assert body["runtime_authority"] == {
        "creates_execution_tasks": True,
        "enqueues_work": False,
        "dispatches_workers": False,
        "calls_executor": False,
        "calls_coordinator": False,
    }
    task_repo.add.assert_called_once()
    mission_repo.lock_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    mission_repo.update_metadata.assert_called_once()
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()
    queue_adapter.assert_not_called()


def test_runtime_task_materialization_duplicate_post_is_idempotent_without_duplicate_rows() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(
        tenant_id=tenant_id, mission_id=mission_id, capability_id=capability_id
    )
    first_response, _, _, first_created, *_ = _runtime_task_materialization_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
    )
    second_response, _, task_repo, second_created, *_ = _runtime_task_materialization_response(
        mission,
        tenant_id=tenant_id,
        mission_id=mission_id,
        capability=SimpleNamespace(id=capability_id, name="crm_read", version="1.0.0"),
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    assert second_response.json()["created_execution_task_ids"] == first_response.json()["created_execution_task_ids"]
    assert len(first_created) == 1
    assert second_created == []
    task_repo.add.assert_not_called()


def test_runtime_task_materialization_blocks_when_readiness_is_blocked() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]["nodes"][0].pop("intended_task_type")
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["selected_nodes"][0].pop("runtime_task_type")

    response, mission_repo, task_repo, created_tasks, *_ = _runtime_task_materialization_response(
        mission, tenant_id=tenant_id, mission_id=mission_id
    )

    assert response.status_code == 200
    assert response.json()["materialization_status"] == "blocked"
    assert "missing_runtime_task_type" in _blocker_codes(response.json())
    assert created_tasks == []
    task_repo.add.assert_not_called()
    mission_repo.update_metadata.assert_not_called()


def test_runtime_task_materialization_rejects_non_admitted_admission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["admission_status"] = "validated"

    response, mission_repo, task_repo, created_tasks, *_ = _runtime_task_materialization_response(
        mission, tenant_id=tenant_id, mission_id=mission_id
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "runtime admission must be admitted before materialization"}
    assert created_tasks == []
    task_repo.add.assert_not_called()
    mission_repo.update_metadata.assert_not_called()


def test_runtime_task_materialization_rejects_graph_reference_mismatch() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]["graph_reference"]["graph_fingerprint"] = (
        "sha256:stale"
    )

    response, mission_repo, task_repo, created_tasks, *_ = _runtime_task_materialization_response(
        mission, tenant_id=tenant_id, mission_id=mission_id
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "runtime admission graph reference does not match current task graph"}
    assert created_tasks == []
    task_repo.add.assert_not_called()
    mission_repo.update_metadata.assert_not_called()


def test_runtime_task_materialization_hides_cross_tenant_mission() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission_repo = MagicMock()
    mission_repo.lock_for_tenant.return_value = None

    with patch("backend.api.routes.mission.MissionRepository", return_value=mission_repo):
        response = client.post(f"/v1/missions/{mission_id}/runtime-task-materialization")

    assert response.status_code == 404
    assert response.json() == {"detail": "mission not found for tenant"}
    mission_repo.lock_for_tenant.assert_called_once_with(mission_id=mission_id, tenant_id=str(tenant_id))
    mission_repo.update_metadata.assert_not_called()


def test_runtime_task_materialization_get_returns_existing_metadata() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    task_id = uuid.uuid4()
    mission = _mission_with_admitted_runtime_admission(tenant_id=tenant_id, mission_id=mission_id)
    admission = mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY]
    mission.metadata_json["runtime_task_materialization"] = {
        "schema_version": 1,
        "materialization_status": "materialized",
        "materialization_version": 3,
        "created_execution_task_ids": [str(task_id)],
        "graph_reference": admission["graph_reference"],
        "materialization_reference": admission["materialization_reference"],
        "admission_reference": admission,
        "task_count": 1,
        "materialized_by": "operator@example.com",
        "materialized_at": "2026-05-09T12:00:00+00:00",
        "updated_at": "2026-05-09T12:00:00+00:00",
        "runtime_authority": {
            "creates_execution_tasks": True,
            "enqueues_work": False,
            "dispatches_workers": False,
            "calls_executor": False,
            "calls_coordinator": False,
        },
    }

    response, _, task_repo, created_tasks, *_ = _runtime_task_materialization_response(
        mission, tenant_id=tenant_id, mission_id=mission_id, method="get"
    )

    assert response.status_code == 200
    assert response.json()["materialization_version"] == 3
    assert response.json()["created_execution_task_ids"] == [str(task_id)]
    assert created_tasks == []
    task_repo.add.assert_not_called()


def test_task_graph_replacement_invalidates_downstream_graph_state_and_cancels_stale_planned_tasks() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    old_graph = mission.metadata_json[MISSION_TASK_GRAPH_METADATA_KEY]
    task_id = uuid.uuid4()
    mission.metadata_json[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY] = {
        "schema_version": 1,
        "materialization_status": "validated",
        "materialization_version": 1,
        "graph_reference": {
            "metadata_key": MISSION_TASK_GRAPH_METADATA_KEY,
            "graph_version": old_graph["graph_version"],
            "graph_fingerprint": old_graph["graph_fingerprint"],
        },
    }
    mission.metadata_json[MISSION_RUNTIME_ADMISSION_METADATA_KEY] = {
        "schema_version": 1,
        "admission_status": "admitted",
        "admission_version": 1,
        "graph_reference": {
            "metadata_key": MISSION_TASK_GRAPH_METADATA_KEY,
            "graph_version": old_graph["graph_version"],
            "graph_fingerprint": old_graph["graph_fingerprint"],
        },
    }
    mission.metadata_json["runtime_task_materialization"] = {
        "schema_version": 1,
        "materialization_status": "materialized",
        "materialization_version": 1,
        "created_execution_task_ids": [str(task_id)],
    }
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    repo.update_metadata.side_effect = _update_metadata
    task_repo = MagicMock()
    task_repo.cancel_superseded_by_ids_for_mission.return_value = [SimpleNamespace(id=task_id)]

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository", return_value=task_repo),
    ):
        response = client.put(f"/v1/missions/{mission_id}/task-graph", json=_valid_task_graph_payload())

    assert response.status_code == 200
    persisted_metadata = repo.update_metadata.call_args.kwargs["metadata_json"]
    task_graph = persisted_metadata[MISSION_TASK_GRAPH_METADATA_KEY]
    assert task_graph["graph_version"] == 8
    assert task_graph["graph_fingerprint"] != old_graph["graph_fingerprint"]

    materialization = persisted_metadata[MISSION_GRAPH_MATERIALIZATION_METADATA_KEY]
    assert materialization["materialization_status"] == "superseded"
    assert materialization["superseded_reason"] == "task_graph_replaced"
    assert materialization["superseded_by_graph_version"] == task_graph["graph_version"]
    assert materialization["superseded_by_graph_fingerprint"] == task_graph["graph_fingerprint"]

    admission = persisted_metadata[MISSION_RUNTIME_ADMISSION_METADATA_KEY]
    assert admission["admission_status"] == "superseded"
    assert admission["superseded_reason"] == "task_graph_replaced"
    assert admission["superseded_by_graph_version"] == task_graph["graph_version"]
    assert admission["superseded_by_graph_fingerprint"] == task_graph["graph_fingerprint"]

    task_repo.cancel_superseded_by_ids_for_mission.assert_called_once_with(
        tenant_id=str(tenant_id), mission_id=mission_id, task_ids=[task_id]
    )
    task_materialization = persisted_metadata["runtime_task_materialization"]
    assert task_materialization["materialization_status"] == "superseded"
    assert task_materialization["superseded_reason"] == "task_graph_replaced"
    assert task_materialization["superseded_by_graph_version"] == task_graph["graph_version"]
    assert task_materialization["superseded_by_graph_fingerprint"] == task_graph["graph_fingerprint"]
    assert task_materialization["cancelled_execution_task_ids"] == [str(task_id)]


def test_mission_task_graph_replacement_cleanup_does_not_queue_or_dispatch() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    task_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    old_graph = {
        **_valid_task_graph_payload(),
        "mission_id": str(mission_id),
        "graph_version": 7,
        "graph_fingerprint": "sha256:old-graph",
    }
    incoming_graph = _valid_task_graph_payload()
    incoming_graph["nodes"][0]["title"] = "Collect updated approved signals"
    mission = _mission_with_metadata(
        tenant_id=tenant_id,
        mission_id=mission_id,
        metadata_json={
            MISSION_TASK_GRAPH_METADATA_KEY: old_graph,
            MISSION_GRAPH_MATERIALIZATION_METADATA_KEY: {
                "materialization_status": "materialized",
                "graph_reference": {
                    "metadata_key": MISSION_TASK_GRAPH_METADATA_KEY,
                    "graph_version": old_graph["graph_version"],
                    "graph_fingerprint": old_graph["graph_fingerprint"],
                },
            },
            MISSION_RUNTIME_ADMISSION_METADATA_KEY: {"admission_status": "admitted"},
            "runtime_task_materialization": {
                "schema_version": 1,
                "materialization_status": "materialized",
                "materialization_version": 1,
                "created_execution_task_ids": [str(task_id)],
            },
        },
    )
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    repo.update_metadata.side_effect = _update_metadata
    task_repo = MagicMock()
    task_repo.cancel_superseded_by_ids_for_mission.return_value = [SimpleNamespace(id=task_id)]

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository", return_value=task_repo),
        patch("backend.api.routes.mission.MissionExecutor") as executor_cls,
        patch("backend.api.routes.mission.ExecutionCoordinator") as coordinator_cls,
        patch("backend.api.routes.mission.TaskDispatcher") as dispatcher_cls,
        patch("backend.api.routes.mission.WorkerLeaseRepository") as worker_lease_repo_cls,
        patch("backend.api.routes.mission.WorkerLease") as worker_lease_cls,
        patch("backend.api.routes.mission.get_queue_adapter") as queue_adapter_dep,
    ):
        response = client.put(f"/v1/missions/{mission_id}/task-graph", json=incoming_graph)

    assert response.status_code == 200
    task_repo.cancel_superseded_by_ids_for_mission.assert_called_once_with(
        tenant_id=str(tenant_id), mission_id=mission_id, task_ids=[task_id]
    )
    executor_cls.assert_not_called()
    coordinator_cls.assert_not_called()
    dispatcher_cls.assert_not_called()
    worker_lease_repo_cls.assert_not_called()
    worker_lease_cls.assert_not_called()
    queue_adapter_dep.assert_not_called()
    task_materialization = repo.update_metadata.call_args.kwargs["metadata_json"]["runtime_task_materialization"]
    assert task_materialization["materialization_status"] == "superseded"
    assert task_materialization["superseded_reason"] == "task_graph_replaced"
    assert task_materialization["cancelled_execution_task_ids"] == [str(task_id)]


def test_graph_materialization_replacement_supersedes_runtime_task_materialization_metadata() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_task_graph(tenant_id, mission_id)
    task_id = uuid.uuid4()
    mission.metadata_json["runtime_task_materialization"] = {
        "schema_version": 1,
        "materialization_status": "materialized",
        "materialization_version": 1,
        "created_execution_task_ids": [str(task_id)],
    }
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    repo.update_metadata.side_effect = _update_metadata
    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=capability_id)
    payload = _valid_materialization_payload(capability_id=str(capability_id))
    task_repo = MagicMock()
    task_repo.cancel_superseded_by_ids_for_mission.return_value = [SimpleNamespace(id=task_id)]

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository", return_value=task_repo),
    ):
        response = client.post(f"/v1/missions/{mission_id}/materialize-graph", json=payload)

    assert response.status_code == 200
    task_repo.cancel_superseded_by_ids_for_mission.assert_called_once_with(
        tenant_id=str(tenant_id), mission_id=mission_id, task_ids=[task_id]
    )
    task_materialization = repo.update_metadata.call_args.kwargs["metadata_json"]["runtime_task_materialization"]
    assert task_materialization["materialization_status"] == "superseded"
    assert task_materialization["superseded_reason"] == "graph_materialization_replaced"
    assert task_materialization["cancelled_execution_task_ids"] == [str(task_id)]


def test_runtime_admission_supersession_supersedes_runtime_task_materialization_metadata() -> None:
    tenant_id = uuid.uuid4()
    mission_id = uuid.uuid4()
    capability_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)
    mission = _mission_with_runtime_admission_layers(tenant_id=tenant_id, mission_id=mission_id)
    task_id = uuid.uuid4()
    mission.metadata_json["runtime_task_materialization"] = {
        "schema_version": 1,
        "materialization_status": "materialized",
        "materialization_version": 1,
        "created_execution_task_ids": [str(task_id)],
    }
    repo = MagicMock()
    repo.get_for_tenant.return_value = mission
    repo.lock_for_tenant.return_value = mission

    def _update_metadata(*, mission, metadata_json):
        mission.metadata_json = metadata_json
        return mission

    repo.update_metadata.side_effect = _update_metadata
    capability_repo = MagicMock()
    capability_repo.get_visible_for_tenant.return_value = SimpleNamespace(id=capability_id)
    outcome_repo = MagicMock()
    outcome_repo.list_for_mission.return_value = []
    task_repo = MagicMock()
    task_repo.cancel_superseded_by_ids_for_mission.return_value = [SimpleNamespace(id=task_id)]

    with (
        patch("backend.api.routes.mission.MissionRepository", return_value=repo),
        patch("backend.api.routes.mission.CapabilityRepository", return_value=capability_repo),
        patch("backend.api.routes.mission.OutcomeReviewRepository", return_value=outcome_repo),
        patch("backend.api.routes.mission.ExecutionTaskRepository", return_value=task_repo),
    ):
        response = client.post(f"/v1/missions/{mission_id}/runtime-admission", json=_valid_runtime_admission_payload())

    assert response.status_code == 200
    task_repo.cancel_superseded_by_ids_for_mission.assert_called_once_with(
        tenant_id=str(tenant_id), mission_id=mission_id, task_ids=[task_id]
    )
    task_materialization = repo.update_metadata.call_args.kwargs["metadata_json"]["runtime_task_materialization"]
    assert task_materialization["materialization_status"] == "superseded"
    assert task_materialization["superseded_reason"] == "runtime_admission_replaced"
    assert task_materialization["cancelled_execution_task_ids"] == [str(task_id)]


def test_create_mission_rejects_unsupported_compliance_category() -> None:
    payload = _valid_payload()
    payload["compliance_category"] = "regulated_decision"
    app = _build_app(uuid.uuid4())
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/v1/missions", json=payload)

    assert response.status_code == 422


def test_create_mission_rejects_legacy_lowercase_jurisdiction() -> None:
    payload = _valid_payload()
    payload["jurisdiction"] = "colorado"
    app = _build_app(uuid.uuid4())
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/v1/missions", json=payload)

    assert response.status_code == 422


def test_mission_intake_returns_422_when_opt_in_budget_gate_denies_without_recording_quota() -> None:
    from backend.services.quota_enforcement import BudgetGateDeniedError

    tenant_id = uuid.uuid4()
    app = _build_app(tenant_id)
    client = TestClient(app, raise_server_exceptions=False)

    class _Quota:
        quota_recorded = False

        def enforce_mission_budget_gate(self, tenant_id, budget_limits):
            raise BudgetGateDeniedError(field="max_tasks", limit=5, proposed=10, plan="free")

        def check_and_record_mission_creation(self, tenant_id):
            self.quota_recorded = True

    quota = _Quota()
    payload = _valid_payload()

    with patch("backend.api.routes.mission.QuotaEnforcementService", return_value=quota):
        response = client.post("/v1/missions", json=payload)

    assert response.status_code == 422
    assert "Budget gate denied" in response.json()["detail"]
    assert quota.quota_recorded is False
