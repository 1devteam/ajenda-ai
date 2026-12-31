from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from backend.domain.enums import ExecutionTaskState
from backend.domain.execution_task import ExecutionTask
from backend.services.abilities.catalog import ABILITY_MANIFESTS_BY_ACTION
from backend.services.abilities.runtime_governance import (
    AbilityAuthorizationV1,
    manifest_fingerprint,
)
from backend.services.credentials.runtime_authority import (
    CredentialRecord,
    CredentialRequirement,
    CredentialRuntimeAuthority,
    InMemoryCredentialRuntimeRepository,
)
from backend.services.tools.action_registry import ActionDefinition, ActionRegistry
from backend.services.tools.runtime_authority import ToolRuntimeAuthority, ToolRuntimeAuthorityError
from backend.services.tools.schemas import (
    ActionResult,
    ActionRuntimeContext,
    EvidenceItem,
    RecordSearchInput,
    SideEffectClass,
    ToolInvocation,
    tool_invocation_sha256,
)


class _Session:
    def scalar(self, statement):
        from types import SimpleNamespace

        assert statement.column_descriptions[0]["entity"].__name__ == "Mission"
        values = list(statement.compile().params.values())
        assert len(values) == 2 and any(isinstance(value, uuid.UUID) for value in values)
        return SimpleNamespace(metadata_json={})

    def close(self) -> None:
        pass


def _session_factory() -> _Session:
    return _Session()


def _handler(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
    return ActionResult(action="unmanifested.action", provider="test", output={}, evidence=[], summary="done")


def _task(
    *,
    action: str = "record.search",
    input_payload: dict | None = None,
    metadata: dict | None = None,
    status: str = ExecutionTaskState.RUNNING.value,
) -> ExecutionTask:
    metadata_json = {"tool_invocation": {"action": action, "input": input_payload or {}}}
    if metadata:
        metadata_json.update(metadata)
    return ExecutionTask(
        id=uuid.uuid4(),
        tenant_id="tenant",
        mission_id=uuid.uuid4(),
        title="Tool task",
        description="Tool task",
        status=status,
        metadata_json=metadata_json,
    )


def _context(tenant_id: str = "tenant") -> dict[str, object]:
    return {
        "tenant_id": tenant_id,
        "worker_id": "worker-1",
        "lease_id": "lease-1",
        "session_factory": _session_factory,
    }


def test_runtime_enriches_invocation_credential_reference_from_task_metadata() -> None:
    invocation = ToolInvocation(action="sales.research", input={"lead": {"company": "Acme"}})
    enriched = ToolRuntimeAuthority._enrich_invocation_from_metadata(
        invocation=invocation,
        metadata={
            "credential_reference": {
                "schema_version": 1,
                "credential_id": "hubspot-crm",
                "provider": "external_crm",
                "credential_type": "api_key",
            }
        },
    )

    assert enriched.credential_reference is not None
    assert enriched.credential_reference.credential_id == "hubspot-crm"


def test_runtime_authority_denies_registered_action_without_ability_manifest() -> None:
    registry = ActionRegistry()
    registry.register(
        ActionDefinition(
            name="unmanifested.action",
            handler=_handler,
            provider="test",
            side_effect_class=SideEffectClass.NONE,
        )
    )
    registry.freeze()

    with pytest.raises(ToolRuntimeAuthorityError, match="has no ability manifest"):
        ToolRuntimeAuthority(registry=registry).authorize(
            task=_task(action="unmanifested.action"),
            context=_context(),
        )


def test_runtime_authority_returns_deterministic_promotion_denial(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.services.tools import runtime_authority

    class PromotionDenied(runtime_authority.CapabilityActionValidationError):
        pass

    def deny_with_capability_error(**kwargs: object) -> None:
        raise PromotionDenied("runtime promotion requires explicit capability/adapter authority")

    monkeypatch.setattr(runtime_authority, "validate_capability_action_authority", deny_with_capability_error)

    with pytest.raises(
        ToolRuntimeAuthorityError,
        match=r"tool\.invoke promotion denied: runtime promotion requires explicit capability/adapter authority",
    ):
        ToolRuntimeAuthority().authorize(
            task=_task(action="http.request", input_payload={"url": "https://example.com"}),
            context=_context(),
        )


def _credential_registry() -> ActionRegistry:
    registry = ActionRegistry()

    def handler(invocation: ToolInvocation, context: ActionRuntimeContext) -> ActionResult:
        credential = context.runtime_credentials["record.search"]
        return ActionResult(
            action="record.search",
            provider="local_records",
            output={
                "credential_id": credential.reference.credential_id,
                "token": credential.secret_value,
                "message": f"neutral echo {credential.secret_value}",
            },
            evidence=[
                EvidenceItem(
                    evidence_type="action_result",
                    evidence_source="tool.invoke.record.search",
                    action_name="record.search",
                    tool_provider="local_records",
                    tenant_id=context.tenant_id,
                    task_id=str(context.task_id),
                    mission_id=str(context.mission_id) if context.mission_id else None,
                    summary=f"credential runtime path checked without leaking {credential.secret_value}",
                    structured_payload={
                        "credential_id": credential.reference.credential_id,
                        "secret": credential.secret_value,
                    },
                )
            ],
            summary=f"credential runtime path checked without leaking {credential.secret_value}",
        )

    registry.register(
        ActionDefinition(
            name="record.search",
            handler=handler,
            provider="local_records",
            input_model=RecordSearchInput,
            credential_requirement=CredentialRequirement(provider="local_records", credential_type="api_key"),
        )
    )
    registry.freeze()
    return registry


def _credential_authority(record: CredentialRecord | None = None) -> CredentialRuntimeAuthority:
    return CredentialRuntimeAuthority(repository=InMemoryCredentialRuntimeRepository([record] if record else []))


def _credential_record(**overrides: object) -> CredentialRecord:
    values = {
        "credential_id": "cred-1",
        "tenant_id": "tenant",
        "provider": "local_records",
        "credential_type": "api_key",
        "allowed_actions": ("record.search",),
        "secret_value": "sk-runtime-secret",
    }
    values.update(overrides)
    return CredentialRecord.model_validate(values)


def _credential_reference(**overrides: object) -> dict[str, object]:
    values = {"schema_version": 1, "credential_id": "cred-1", "provider": "local_records", "credential_type": "api_key"}
    values.update(overrides)
    return values


def _allow_promotion(monkeypatch: pytest.MonkeyPatch, calls: list[str] | None = None) -> None:
    from backend.services.tools import runtime_authority

    def allow(**kwargs: object) -> None:
        if calls is not None:
            calls.append("promotion")

    monkeypatch.setattr(runtime_authority, "validate_capability_action_authority", allow)


def test_runtime_injects_credential_after_promotion_and_redacts_secret_outputs(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    _allow_promotion(monkeypatch, calls)
    authority = ToolRuntimeAuthority(
        registry=_credential_registry(),
        credential_authority=_credential_authority(_credential_record()),
    )

    result = authority.execute(
        task=_task(
            input_payload={"record_type": "account"}, metadata={"credential_reference": _credential_reference()}
        ),
        context=_context(),
    )

    assert calls == ["promotion"]
    assert result["output"] == {
        "credential_id": "cred-1",
        "token": "***REDACTED***",
        "message": "neutral echo ***REDACTED***",
    }
    assert result["evidence"][0]["structured_payload"] == {
        "credential_id": "cred-1",
        "secret": "***REDACTED***",
    }
    assert result["summary"] == "credential runtime path checked without leaking ***REDACTED***"
    assert "sk-runtime-secret" not in str(result)
    assert "runtime_credentials" not in result["runtime_context"]


def test_credential_existence_does_not_bypass_promotion(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.services.tools import runtime_authority

    def deny(**kwargs: object) -> None:
        raise runtime_authority.CapabilityActionValidationError("runtime promotion requires explicit authority")

    monkeypatch.setattr(runtime_authority, "validate_capability_action_authority", deny)
    authority = ToolRuntimeAuthority(
        registry=_credential_registry(),
        credential_authority=_credential_authority(_credential_record()),
    )

    with pytest.raises(ToolRuntimeAuthorityError, match="promotion denied"):
        authority.execute(
            task=_task(
                input_payload={"record_type": "account"}, metadata={"credential_reference": _credential_reference()}
            ),
            context=_context(),
        )


def test_runtime_denies_missing_cross_tenant_disabled_and_mismatched_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_promotion(monkeypatch)
    cases = [
        (_credential_authority(), _credential_reference(), "not visible"),
        (_credential_authority(_credential_record(tenant_id="other")), _credential_reference(), "not visible"),
        (_credential_authority(_credential_record(enabled=False)), _credential_reference(), "disabled"),
        (_credential_authority(_credential_record(revoked=True)), _credential_reference(), "revoked"),
        (_credential_authority(_credential_record(deleted=True)), _credential_reference(), "deleted"),
        (_credential_authority(_credential_record()), _credential_reference(provider="wrong"), "provider/type"),
        (
            _credential_authority(_credential_record(allowed_actions=("record.read",))),
            _credential_reference(),
            "action",
        ),
    ]
    for credential_authority, reference, message in cases:
        authority = ToolRuntimeAuthority(registry=_credential_registry(), credential_authority=credential_authority)
        with pytest.raises(ToolRuntimeAuthorityError, match=message):
            authority.execute(
                task=_task(input_payload={"record_type": "account"}, metadata={"credential_reference": reference}),
                context=_context(),
            )


def test_runtime_rejects_raw_secret_metadata_and_invocation_input(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow_promotion(monkeypatch)
    authority = ToolRuntimeAuthority(
        registry=_credential_registry(),
        credential_authority=_credential_authority(_credential_record()),
    )

    with pytest.raises(ToolRuntimeAuthorityError, match="task metadata"):
        authority.authorize(task=_task(metadata={"password": "raw"}), context=_context())
    with pytest.raises(ToolRuntimeAuthorityError, match="task metadata"):
        authority.authorize(
            task=_task(
                input_payload={"filters": {"access_token": "raw"}},
                metadata={"credential_reference": _credential_reference()},
            ),
            context=_context(),
        )


def test_approved_read_only_ability_is_revalidated_at_final_tool_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_promotion(monkeypatch)
    manifest = ABILITY_MANIFESTS_BY_ACTION["research.verify_public_candidates"]
    task = _task(
        action="research.verify_public_candidates",
        input_payload={"prospects": [], "collect_contacts": False},
    )
    authority = ToolRuntimeAuthority()
    with pytest.raises(ToolRuntimeAuthorityError, match="current task-bound human approval"):
        authority.authorize(task=task, context=_context())

    now = datetime.now(UTC)
    raw_invocation = task.metadata_json["tool_invocation"]
    approved = AbilityAuthorizationV1(
        grant_id=uuid.uuid4(),
        tenant_id=task.tenant_id,
        task_id=task.id,
        ability_id=manifest.ability_id,
        manifest_fingerprint=manifest_fingerprint(manifest),
        allowed_action=manifest.action_name,
        invocation_sha256=tool_invocation_sha256(ToolInvocation.model_validate(raw_invocation)),
        reason="reviewed",
        approved_by="operator",
        approved_at=now,
        expires_at=now + timedelta(hours=1),
    ).model_dump(mode="json")
    task.metadata_json["execution_constraints"] = {"ability_authorization": approved}
    invocation, action, side_effect = authority.authorize(task=task, context=_context())
    assert action.name == "research.verify_public_candidates"
    assert side_effect == SideEffectClass.EXTERNAL_READ
    assert invocation.action == action.name

    tampered = dict(task.metadata_json["tool_invocation"])
    tampered["input"] = {"prospects": [{"company": "Unapproved"}], "collect_contacts": False}
    task.metadata_json["tool_invocation"] = tampered
    with pytest.raises(ToolRuntimeAuthorityError, match="current task-bound human approval"):
        authority.authorize(task=task, context=_context())

    task.metadata_json["tool_invocation"] = raw_invocation
    task.metadata_json["execution_constraints"]["ability_authorization"]["revoked_at"] = now.isoformat()
    task.metadata_json["execution_constraints"]["ability_authorization"]["revoked_by"] = "operator"
    with pytest.raises(ToolRuntimeAuthorityError, match="current task-bound human approval"):
        authority.authorize(task=task, context=_context())

    task.metadata_json["execution_constraints"]["ability_authorization"]["revoked_at"] = None
    task.metadata_json["execution_constraints"]["ability_authorization"]["revoked_by"] = None
    task.metadata_json["execution_constraints"]["ability_authorization"]["expires_at"] = (
        now - timedelta(seconds=1)
    ).isoformat()
    with pytest.raises(ToolRuntimeAuthorityError, match="current task-bound human approval"):
        authority.authorize(task=task, context=_context())


def test_local_fixture_read_still_requires_manifest_approval_and_binds_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_promotion(monkeypatch)
    task = _task(
        action="research.verify_public_candidates",
        input_payload={
            "prospects": [],
            "collect_contacts": False,
            "local_fixture_only": True,
        },
    )
    authority = ToolRuntimeAuthority()
    manifest = ABILITY_MANIFESTS_BY_ACTION["research.verify_public_candidates"]

    with pytest.raises(ToolRuntimeAuthorityError, match="current task-bound human approval"):
        authority.authorize(task=task, context=_context())

    now = datetime.now(UTC)
    invocation = ToolInvocation.model_validate(task.metadata_json["tool_invocation"])
    task.metadata_json["execution_constraints"] = {
        "ability_authorization": AbilityAuthorizationV1(
            grant_id=uuid.uuid4(),
            tenant_id=task.tenant_id,
            task_id=task.id,
            ability_id=manifest.ability_id,
            manifest_fingerprint=manifest_fingerprint(manifest),
            allowed_action=manifest.action_name,
            invocation_sha256=tool_invocation_sha256(invocation),
            reason="reviewed local fixture read",
            approved_by="operator",
            approved_at=now,
            expires_at=now + timedelta(hours=1),
        ).model_dump(mode="json")
    }

    _, action, side_effect = authority.authorize(task=task, context=_context())

    assert action.name == "research.verify_public_candidates"
    assert side_effect == SideEffectClass.INTERNAL_READ

    task.metadata_json["tool_invocation"]["input"]["local_fixture_only"] = False
    with pytest.raises(ToolRuntimeAuthorityError, match="current task-bound human approval"):
        authority.authorize(task=task, context=_context())


def test_public_discovery_and_bound_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provider checks repeat after binding and reject a private candidate."""
    _allow_promotion(monkeypatch)
    authority = ToolRuntimeAuthority()
    search = _task(
        action="web.research",
        input_payload={"query": "Dallas library", "include_public_search": True, "public_only": True},
    )
    authority.authorize(task=search, context=_context())
    verify = _task(
        action="research.verify_public_candidates",
        input_payload={
            "binding_required": True,
            "context": {"source": "public_search"},
            "prospects": [{"source_scope": "public_search", "company": "Library"}],
        },
    )
    authority.authorize(task=verify, context=_context())
    verify.metadata_json["tool_invocation"]["input"]["prospects"][0]["source_scope"] = "tenant_internal"
    with pytest.raises(ToolRuntimeAuthorityError, match="current task-bound human approval"):
        authority.authorize(task=verify, context=_context())


def test_public_search_cannot_read_private_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.services.tools import standalone_actions as actions
    from backend.services.tools.schemas import ActionRuntimeContext

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("private source accessed")

    for name in (
        "resolve_record_store",
        "default_crm_client",
        "default_company_and_domain",
        "resolve_business_context",
    ):
        monkeypatch.setattr(actions, name, unexpected)
    monkeypatch.setattr(
        actions, "_fetch_public_search", lambda **kw: {"provider": "serpapi", "real": True, "results": []}
    )
    result = actions.web_research(
        ToolInvocation(
            action="web.research", input={"query": "Dallas library", "include_public_search": True, "public_only": True}
        ),
        ActionRuntimeContext(tenant_id="tenant", task_id=uuid.uuid4(), worker_id="worker", lease_id="lease"),
    )
    assert result.output["internal_records"] == result.output["crm_brain_matches"] == []
