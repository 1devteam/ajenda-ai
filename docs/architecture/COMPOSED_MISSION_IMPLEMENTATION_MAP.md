# Composed mission implementation map

**Status:** Active · **Owner:** Engineering · **Last reviewed:** 2026-12-18 · **Source:** `fad996a`

A confirmed mission can remain planned until launch. The [mission route](../../backend/api/routes/mission.py) implements that transition in `launch_mission`.

```mermaid
flowchart TD
    A[Compose] --> B[Proposal]
    B --> C[Confirm]
    C --> D[Planned mission]
    D --> E[Explicit launch]
    E --> F{Compile ready?}
    F -->|No| G[422 COMPILE_NOT_READY]
    F -->|Yes| H[Graph admission]
    H --> I[Materialize tasks]
    I --> J[Queue admission]
    J --> K[Review hold]
    K -->|Approved| L[Dispatch after commit]
    J -->|Eligible| L
    L --> M[Leased worker and dispatcher]
    M --> N[Evidence and deliverable]
```

## Trace the transition

1. `POST /v1/missions/compose` interprets the instruction, evaluates coverage and can save proposal history. Resolve readiness gaps before confirmation.
2. `POST /v1/missions/proposals/{proposal_id}/confirm` persists mission intake, plan and graph metadata. [MissionCompositionService.confirm](../../backend/services/mission_composition/service.py) returns `runtime_queued=false`.
3. `POST /v1/missions/{mission_id}/launch` requires `MISSION_MANAGE`, `RUNTIME_OPERATE` and `EXECUTION_QUEUE`. It calls `compile_for_mission(persist=True)`. Recompilation can supersede older materialization and cancel stale planned tasks. A non-ready result stops launch before admission.
4. Launch calls `admit_mission_graph_to_runtime`, `materialize_mission_runtime_tasks` and `_admit_mission_runtime_queue` in order. Compare `queued_task_ids`, `pending_review_task_ids` and blockers. Review holds must be resolved through the authorized review path.
5. [ExecutionCoordinator](../../backend/services/execution_coordinator.py) uses [RuntimeQueueDispatchService](../../backend/services/runtime_queue_dispatcher.py) to persist dispatch state. Eligible messages publish after the outer transaction commits. The maintainer retries due dispatches. Check the tenant, task and dispatch generation before diagnosing a missing message.
6. WorkerLoop and WorkerRuntimeService claim and execute under lease through TaskDispatcher. The old POST claim/start/run bridge handlers return HTTP 410 after permission checks. GET readbacks preserve historical metadata.

## Read the result

Compare `GET /v1/missions/{mission_id}` with its `/lifecycle`, `/runtime-evidence` and `/deliverable` views. Trace the same tenant, mission, graph and tasks. A projection cannot grant execution authority. Verify acceptance and the requested fields independently of task completion.

The [operator proof](../../deploy/scripts/operator-mission-proof.py) exercises the path and checks negative cases. The [release gate](../validation/live-runtime-proof-release-gate.md) explains its limits.
