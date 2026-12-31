"""Unit tests for lease-scoped ability world-state input binding."""

from __future__ import annotations

import uuid

import pytest

from backend.domain.enums import ExecutionTaskState
from backend.domain.execution_task import ExecutionTask
from backend.services.tools.mission_input_binding import (
    DependencyNotReadyError,
    apply_input_bindings,
    index_mission_tasks_by_node_key,
    pending_dependency_keys,
)
from backend.services.tools.schemas import RecordWriteInput


def _task(
    *,
    node_key: str,
    status: str,
    mission_id: uuid.UUID,
    tenant_id: str,
    output: dict | None = None,
    dependency_keys: list[str] | None = None,
    tool_input: dict | None = None,
    input_bindings: list[dict] | None = None,
) -> ExecutionTask:
    metadata: dict = {
        "graph_node_key": node_key,
        "dependency_keys": dependency_keys or [],
        "tool_invocation": {
            "schema_version": 1,
            "action": node_key.replace("ability-", "").replace("-", ".", 1) if False else "gtm.email_draft",
            "input": tool_input or {},
        },
        "input_bindings": input_bindings or [],
    }
    if output is not None:
        metadata["handler_result"] = {"output": output}
    return ExecutionTask(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        mission_id=mission_id,
        title=node_key,
        description="test",
        status=status,
        metadata_json=metadata,
    )


def test_pending_dependencies_when_upstream_incomplete() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    research = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.QUEUED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
    )
    draft = _task(
        node_key="ability-gtm-email_draft",
        status=ExecutionTaskState.QUEUED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-web-research"],
    )
    assert pending_dependency_keys(task=draft, mission_tasks=[research, draft]) == ["ability-web-research"]


def test_duplicate_node_prefers_completed_projection_with_structured_output() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    stale = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={},
    )
    usable = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={"prospect_candidates": [{"company": "Austin Forge Labs"}]},
    )

    indexed = index_mission_tasks_by_node_key([usable, stale])

    assert indexed["ability-web-research"].id == usable.id


def test_bind_prospect_candidates_into_draft_context() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    research = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={
            "prospect_candidates": [
                {
                    "prospect_id": "p1",
                    "company": "Fayetteville Roof Pros",
                    "domain": "fayroof.example",
                    "signals": ["top-rated local"],
                    "real": True,
                }
            ]
        },
    )
    draft = _task(
        node_key="ability-gtm-email_draft",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-web-research"],
        tool_input={
            "recipient": "pending.binding@invalid.local",
            "topic": "Introduction",
            "tone": "professional",
            "prospects": [],
            "context": {"binding_required": True, "industry": "roofing"},
        },
        input_bindings=[
            {
                "from_step": "ability-web-research",
                "output_path": "$.prospect_candidates",
                "input_path": "$.input.prospects",
            }
        ],
    )
    bound, audit = apply_input_bindings(
        tool_input=draft.metadata_json["tool_invocation"]["input"],
        task=draft,
        mission_tasks=[research, draft],
    )
    assert bound["prospects"][0]["company"] == "Fayetteville Roof Pros"
    assert bound["context"]["prospect_company"] == "Fayetteville Roof Pros"
    assert "Fayetteville Roof Pros" in bound["topic"]
    assert audit["prospect_count"] == 1
    assert bound["recipient"] == "pending.binding@invalid.local"


def test_bind_fails_closed_when_required_and_empty() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    research = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={"prospect_candidates": []},
    )
    draft = _task(
        node_key="ability-gtm-email_draft",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-web-research"],
        tool_input={
            "recipient": "pending.binding@invalid.local",
            "topic": "Introduction",
            "prospects": [],
            "context": {"binding_required": True},
        },
        input_bindings=[
            {
                "from_step": "ability-web-research",
                "output_path": "$.prospect_candidates",
                "input_path": "$.input.prospects",
            }
        ],
    )
    with pytest.raises(Exception) as excinfo:
        apply_input_bindings(
            tool_input=draft.metadata_json["tool_invocation"]["input"],
            task=draft,
            mission_tasks=[research, draft],
        )
    assert "binding_required" in str(excinfo.value).lower() or "no upstream" in str(excinfo.value).lower()


def test_research_report_binding_fails_closed_when_upstream_candidates_are_empty() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    research = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={"prospect_candidates": []},
    )
    synthesis = _task(
        node_key="ability-research-synthesize_report",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-web-research"],
        tool_input={"objective": "Compare competitors", "prospects": [], "binding_required": True},
        input_bindings=[
            {
                "from_step": "ability-web-research",
                "output_path": "$.prospect_candidates",
                "input_path": "$.input.prospects",
            }
        ],
    )
    synthesis.metadata_json["tool_invocation"]["action"] = "research.synthesize_report"

    with pytest.raises(Exception, match=r"binding_required|no upstream"):
        apply_input_bindings(
            tool_input=synthesis.metadata_json["tool_invocation"]["input"],
            task=synthesis,
            mission_tasks=[research, synthesis],
        )


def test_enrichment_binding_fails_before_handler_when_qualification_is_empty() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    qualify = _task(
        node_key="ability-sales-qualify",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={"qualified_prospects": []},
    )
    enrich = _task(
        node_key="ability-gtm-lead_enrich",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-sales-qualify"],
        tool_input={
            "company": "software (Austin)",
            "prospects": [],
            "context": {"binding_required": True, "industry": "software", "location": "Austin"},
        },
        input_bindings=[
            {
                "from_step": "ability-sales-qualify",
                "output_path": "$.qualified_prospects",
                "input_path": "$.input.prospects",
            }
        ],
    )
    enrich.metadata_json["tool_invocation"]["action"] = "gtm.lead_enrich"

    with pytest.raises(Exception, match=r"gtm\.lead_enrich|no upstream"):
        apply_input_bindings(
            tool_input=enrich.metadata_json["tool_invocation"]["input"],
            task=enrich,
            mission_tasks=[qualify, enrich],
        )


def test_bind_prospects_into_record_write_data_remains_schema_valid() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    research = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={"prospect_candidates": [{"company": "Acme Roofing", "domain": "acme.example"}]},
    )
    write = _task(
        node_key="ability-record-write",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-web-research"],
        tool_input={"record_type": "account", "data": {"industry": "roofing"}},
        input_bindings=[
            {
                "from_step": "ability-web-research",
                "output_path": "$.prospect_candidates",
                "input_path": "$.input.data.prospect_candidates",
            }
        ],
    )

    bound, _audit = apply_input_bindings(
        tool_input=write.metadata_json["tool_invocation"]["input"],
        task=write,
        mission_tasks=[research, write],
    )

    parsed = RecordWriteInput.model_validate(bound)
    assert parsed.data["prospect_candidates"][0]["company"] == "Acme Roofing"


def test_merge_keeps_enriched_contacts_when_qualify_also_binds() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    qualify = _task(
        node_key="ability-sales-qualify",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={"qualified_prospects": [{"prospect_id": "p1", "company": "Acme", "score": 70, "qualified": True}]},
    )
    enrich = _task(
        node_key="ability-gtm-lead_enrich",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={
            "enriched_prospects": [
                {
                    "prospect_id": "p1",
                    "company": "Acme",
                    "domain": "acme.example",
                    "contacts": [{"email": "a@acme.example", "simulated": True}],
                }
            ]
        },
    )
    draft = _task(
        node_key="ability-gtm-email_draft",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-sales-qualify", "ability-gtm-lead_enrich"],
        tool_input={
            "recipient": "pending.binding@invalid.local",
            "topic": "Introduction",
            "prospects": [],
            "context": {"binding_required": True, "industry": "saas"},
        },
        input_bindings=[
            {
                "from_step": "ability-gtm-lead_enrich",
                "output_path": "$.enriched_prospects",
                "input_path": "$.input.prospects",
            },
            {
                "from_step": "ability-sales-qualify",
                "output_path": "$.qualified_prospects",
                "input_path": "$.input.prospects",
            },
        ],
    )
    bound, _audit = apply_input_bindings(
        tool_input=draft.metadata_json["tool_invocation"]["input"],
        task=draft,
        mission_tasks=[qualify, enrich, draft],
    )
    assert len(bound["prospects"]) == 1
    assert bound["prospects"][0]["company"] == "Acme"
    assert bound["prospects"][0]["contacts"][0]["email"] == "a@acme.example"
    assert bound["prospects"][0]["score"] == 70


def _email_send_task(
    *,
    mission_id: uuid.UUID,
    tenant_id: str,
    draft_output: dict,
    binding_required: bool = True,
) -> tuple[ExecutionTask, ExecutionTask]:
    draft = _task(
        node_key="ability-gtm-email_draft",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output=draft_output,
    )
    send = ExecutionTask(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        mission_id=mission_id,
        title="send",
        description="test",
        status=ExecutionTaskState.RUNNING.value,
        metadata_json={
            "graph_node_key": "ability-gtm-email_send",
            "dependency_keys": ["ability-gtm-email_draft"],
            "tool_invocation": {
                "schema_version": 1,
                "action": "gtm.email_send",
                "input": {
                    "to": "pending.binding@invalid.local",
                    "subject": "Introduction — Ajenda",
                    "body": "Prepared by mission composition; requires bound recipient and human review before send.",
                    "context": {
                        "binding_required": binding_required,
                        "binding_source": "upstream_enriched_prospects",
                    },
                },
            },
            "input_bindings": [
                {
                    "from_step": "ability-gtm-email_draft",
                    "output_path": "$.introduction_drafts",
                    "input_path": "$.input.context.introduction_drafts",
                }
            ],
        },
    )
    return draft, send


def test_email_send_fails_closed_on_placeholder_draft_recipient() -> None:
    from backend.services.tools.mission_input_binding import InputBindingError

    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    draft, send = _email_send_task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        draft_output={
            "introduction_drafts": [
                {
                    "recipient": "pending.binding@invalid.local",
                    "recipient_bound": False,
                    "subject": "Hello Acme",
                    "body": "Personalized draft body for Acme.",
                    "artifact_id": "pitch_email-abc",
                    "company": "Acme",
                }
            ],
        },
    )
    with pytest.raises(InputBindingError, match=r"introduction_drafts|gtm\.email_send|recipient"):
        apply_input_bindings(
            tool_input=send.metadata_json["tool_invocation"]["input"],
            task=send,
            mission_tasks=[draft, send],
        )


@pytest.mark.parametrize(
    "recipient",
    [
        "ops@northwind-logistics.example",
        "ops@test",
        "ops@local",
        "ops@localhost",
        "ops@foo.test",
    ],
)
def test_email_send_rejects_reserved_placeholder_recipients(recipient: str) -> None:
    from backend.services.tools.mission_input_binding import InputBindingError

    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    draft, send = _email_send_task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        draft_output={
            "introduction_drafts": [
                {
                    "recipient": recipient,
                    "recipient_bound": True,
                    "subject": "Hello",
                    "body": "Body",
                    "artifact_id": "pitch_email-ex",
                }
            ],
        },
    )
    with pytest.raises(InputBindingError, match=r"gtm\.email_send|recipient|introduction_drafts"):
        apply_input_bindings(
            tool_input=send.metadata_json["tool_invocation"]["input"],
            task=send,
            mission_tasks=[draft, send],
        )


def test_email_send_binds_when_draft_has_deliverable_recipient() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    draft, send = _email_send_task(
        mission_id=mission_id,
        tenant_id=tenant_id,
        draft_output={
            "introduction_drafts": [
                {
                    "recipient": "ops@acme-roofing.com",
                    "recipient_bound": True,
                    "subject": "Hello Acme",
                    "body": "Personalized draft body for Acme.",
                    "artifact_id": "pitch_email-abc",
                    "company": "Acme",
                }
            ],
        },
    )
    bound, audit = apply_input_bindings(
        tool_input=send.metadata_json["tool_invocation"]["input"],
        task=send,
        mission_tasks=[draft, send],
    )
    assert bound["to"] == "ops@acme-roofing.com"
    assert bound["subject"] == "Hello Acme"
    assert "Personalized draft body" in bound["body"]
    assert bound["artifact_id"] == "pitch_email-abc"
    assert bound["context"]["recipient_bound"] is True
    assert audit["action"] == "gtm.email_send"


def test_bind_raises_dependency_not_ready() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    research = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
    )
    draft = _task(
        node_key="ability-gtm-email_draft",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-web-research"],
        tool_input={"recipient": "pending.binding@invalid.local", "context": {}},
        input_bindings=[
            {
                "from_step": "ability-web-research",
                "output_path": "$.prospect_candidates",
                "input_path": "$.input.prospects",
            }
        ],
    )
    with pytest.raises(DependencyNotReadyError):
        apply_input_bindings(
            tool_input=draft.metadata_json["tool_invocation"]["input"],
            task=draft,
            mission_tasks=[research, draft],
        )


def test_verified_public_research_empty_outcome_preserves_source_lineage() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    research = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={
            "prospect_candidates": [],
            "include_public_search": True,
            "public_search_real": True,
            "valid_empty_result": {
                "classification": "valid_empty",
                "reason": "completed discovery found no company sources",
            },
        },
    )
    research.metadata_json["tool_invocation"]["action"] = "web.research"
    verifier = _task(
        node_key="ability-research-verify_public_candidates",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-web-research"],
        tool_input={"prospects": [], "binding_required": True, "collect_contacts": False},
        input_bindings=[
            {
                "from_step": "ability-web-research",
                "output_path": "$.prospect_candidates",
                "input_path": "$.input.prospects",
            }
        ],
    )
    verifier.metadata_json["tool_invocation"]["action"] = "research.verify_public_candidates"

    bound, audit = apply_input_bindings(
        tool_input=verifier.metadata_json["tool_invocation"]["input"],
        task=verifier,
        mission_tasks=[research, verifier],
    )
    assert bound["prospects"] == []
    assert bound["context"]["valid_empty_upstream"][0]["source_task_id"] == str(research.id)
    assert audit["valid_empty_upstream"][0]["source_action"] == "web.research"


def test_provider_failure_never_becomes_valid_empty_verification() -> None:
    mission_id = uuid.uuid4()
    tenant_id = str(uuid.uuid4())
    research = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={
            "prospect_candidates": [],
            "include_public_search": True,
            "public_search_real": False,
            "search_error": "provider unavailable",
        },
    )
    research.metadata_json["tool_invocation"]["action"] = "web.research"
    verifier = _task(
        node_key="ability-research-verify_public_candidates",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-web-research"],
        tool_input={"prospects": [], "binding_required": True, "collect_contacts": False},
        input_bindings=[
            {
                "from_step": "ability-web-research",
                "output_path": "$.prospect_candidates",
                "input_path": "$.input.prospects",
            }
        ],
    )
    verifier.metadata_json["tool_invocation"]["action"] = "research.verify_public_candidates"

    with pytest.raises(Exception, match="public search provider did not return evidence"):
        apply_input_bindings(
            tool_input=verifier.metadata_json["tool_invocation"]["input"],
            task=verifier,
            mission_tasks=[research, verifier],
        )


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.parametrize("mixed", [False, True])
def test_public_discovery_scope_survives_provider_binding(
    monkeypatch: pytest.MonkeyPatch, empty: bool, mixed: bool
) -> None:
    from backend.services.abilities.catalog import ABILITY_MANIFESTS_BY_ACTION
    from backend.services.abilities.runtime_governance import manifest_requires_human_approval
    from backend.services.tools import standalone_actions
    from backend.services.tools.action_registry import get_default_action_registry
    from backend.services.tools.schemas import ActionRuntimeContext, ToolInvocation

    tenant_id = str(uuid.uuid4())
    mission_id = uuid.uuid4()
    # Exercise the real producer and binder; only the external transport is isolated.
    monkeypatch.setattr(
        standalone_actions,
        "_fetch_public_search",
        lambda **_: {
            "provider": "serpapi",
            "real": True,
            "results": [] if empty else [{"title": "Public archives", "url": "https://archives.example"}],
        },
    )
    source_invocation = ToolInvocation(
        action="web.research",
        input={
            "query": "public archives",
            "include_public_search": True,
            "public_only": True,
            "local_fixture_only": False,
        },
    )
    research = _task(
        node_key="ability-web-research",
        status=ExecutionTaskState.COMPLETED.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
    )
    result = standalone_actions.web_research(
        source_invocation,
        ActionRuntimeContext(tenant_id=tenant_id, task_id=research.id, worker_id="worker", lease_id="lease"),
    )
    output = result.output
    if mixed:
        # Contradict the claimed public scope with observed internal records.
        output["source_partitions"]["tenant_internal"]["record_count"] = 1
    research.metadata_json["tool_invocation"] = source_invocation.model_dump(mode="json")
    research.metadata_json["handler_result"] = {"output": output}
    verification = _task(
        node_key="ability-research-verify_public_candidates",
        status=ExecutionTaskState.RUNNING.value,
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=["ability-web-research"],
        tool_input={
            "prospects": [],
            "binding_required": True,
            "local_fixture_only": False,
            "collect_contacts": False,
            "context": {"source": "public_search"},
        },
        input_bindings=[
            {
                "from_step": "ability-web-research",
                "output_path": "$.prospect_candidates",
                "input_path": "$.input.prospects",
            }
        ],
    )
    verification.metadata_json["tool_invocation"]["action"] = "research.verify_public_candidates"
    bound, audit = apply_input_bindings(
        tool_input=verification.metadata_json["tool_invocation"]["input"],
        task=verification,
        mission_tasks=[research, verification],
    )
    assert audit["bindings_applied"]
    assert bound["context"]["source_provider"] == output["source"]
    invocation = ToolInvocation(action="research.verify_public_candidates", input=bound)
    definition = get_default_action_registry().get(invocation.action)
    assert (
        manifest_requires_human_approval(
            ABILITY_MANIFESTS_BY_ACTION[invocation.action],
            invocation=invocation,
            effective_side_effect_class=definition.side_effect_for(invocation),
        )
        is mixed
    )


def test_materialized_generation_never_binds_historical_predecessor() -> None:
    tenant_id, mission_id = str(uuid.uuid4()), uuid.uuid4()
    predecessor_key = "ability-web-research"
    old = _task(
        node_key=predecessor_key,
        status="completed",
        mission_id=mission_id,
        tenant_id=tenant_id,
        output={"prospect_candidates": [{"company": "Historical evidence"}]},
    )
    new = _task(node_key=predecessor_key, status="queued", mission_id=mission_id, tenant_id=tenant_id)
    consumer = _task(
        node_key="ability-gtm-email_draft",
        status="queued",
        mission_id=mission_id,
        tenant_id=tenant_id,
        dependency_keys=[predecessor_key],
        input_bindings=[
            {"from_step": predecessor_key, "output_path": "$.prospect_candidates", "input_path": "$.input.prospects"}
        ],
        tool_input={
            "prospects": [],
            "recipient": "pending.binding@invalid.local",
            "topic": "Introduction",
            "context": {"binding_required": True},
        },
    )
    old.metadata_json.update(graph_version=1, graph_fingerprint="first", materialization_version=1, admission_version=1)
    for item in (new, consumer):
        item.metadata_json.update(
            graph_version=2, graph_fingerprint="second", materialization_version=2, admission_version=2
        )
    tasks = [old, new, consumer]
    assert pending_dependency_keys(task=consumer, mission_tasks=tasks) == [predecessor_key]
    with pytest.raises(DependencyNotReadyError):
        apply_input_bindings(
            tool_input=consumer.metadata_json["tool_invocation"]["input"], task=consumer, mission_tasks=tasks
        )
    new.status = "completed"
    new.metadata_json["handler_result"] = {"output": {"prospect_candidates": [{"company": "Current evidence"}]}}
    bound, _ = apply_input_bindings(
        tool_input=consumer.metadata_json["tool_invocation"]["input"], task=consumer, mission_tasks=tasks
    )
    assert [item["company"] for item in bound["prospects"]] == ["Current evidence"]
