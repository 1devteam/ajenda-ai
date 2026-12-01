# Frozen PR569 vs integrated recovery: measured lifecycle compatibility

**Evidence date:** 2026-12-01. **Repository:** `1devteam/ajenda-ai`.

## Exact code under evaluation

- Frozen PR569: `f995ab9098b6837ac38978ffb0ae1a37a43ab9b8`
- Integrated recovery: `4727f4ead0b72debc7de9a08f41a855bae99a6c5`
- GitHub commit comparison: 34 commits ahead, zero behind; 33 changed files.
- Dual-checkout GitHub Actions execution: [46620240393](https://github.com/1devteam/ajenda-ai/actions/runs/46620240393), **passed**.

Audit uses two independent, pinned checkouts and launches separate Python processes with revision-specific import roots. No live database, worker, external tool, or provider is accessed. The results are archived as `pr569-frozen-current-differential-evidence`.

## Measured mission lifecycle

- **16/16** source-executed `MissionCompositionService(db=None).compose()` scenarios completed without Python errors on each revision.
- **16/16** proposals successfully serialized, typed-round-tripped and read back from the revision's in-process proposal store (per-run fields in the archived evidence).
- **15/16** scenarios preserved the checked proposal contracts (`status`, policies, forbidden/allowed actions, approval gates, job assignments, readiness and schema/readback). One scenario intentionally acquired new work.
- **5/5** selected mocked API and composition lifecycle tests passed on **each revision**. They exercise direct intake, vertical-template apply, ability-runtime quota/admission, compose-confirm graph creation, and graph-materialization metadata. This proves selected contract paths, **not real database/queue delivery**.
- Legacy and canonical lattice selectors returned identical values **within each revision** for all **5/5** tested cases. Cross-revision outputs differed in three cases; the known alias and semantic-resolution changes are therefore observable. These checks do not prove equality for all vocabulary combinations.

### Observed qualification behavior delta

Instruction: `Assess lead quality for roofing companies in Austin.`

- Frozen requested outcomes: `research_prospects`. Current: `research_prospects`, `qualify_prospects`.
- Frozen jobs: `research.discover_prospects`, `research.observe_sources`.
- Current adds job `sales.qualify_prospects`.
- Frozen proposed allowed actions: `research.observe_contacts`, `web.research`.
- Current adds `sales.qualify`.
- The `sales.qualify_prospects` job and `sales.qualify` action mapping already exist in **the unchanged frozen job catalog and capability resolver**. No new runtime implementation was introduced.
- This is an intentionally expanded interpretation of an explicit user qualification request. It is **not equivalence**: mission proposal behavior differs. The test did not authorize or execute an external action.

### Verified forward compatibility, broken rollback

Four independent proposal records were produced by each revision and cross-loaded using `MissionCompositionRecord.model_validate()`:

- **Current reader of frozen records: 4/4 succeeded.**
- **Frozen reader of current records: 0/4 succeeded.**
- All failures include exact nested Pydantic `extra_forbidden` errors on `intent.interpretation_passes`, `intent.interpretation_stop_reason`, and `intent.semantic_evidence_omitted_count`.
- Three records also returned `intelligence_envelope` validation errors, which require separate cause classification before implementing a rollback adapter.
- In `proposal_store.py` the durable record is serialized with `record.model_dump(mode="json")` and read back with `MissionCompositionRecord.model_validate()`. This store implementation is unchanged across revisions.
- Consequently **rolling back the interpreter binary while retaining newer serialized proposals is not safe without an explicit compatibility strategy**. The failure was observed in the model deserializer, not verified on a live PostgreSQL rollback.

### Source-reverified unchanged downstream owners

Identical blob SHA across frozen/current:

`capability_resolver.py`, `job_catalog.py`, `plan_compiler.py`, `structured_planner.py`, `coverage.py`, `intelligence_envelope.py`, `proposal_store.py`, `mission_repository.py`, `execution_task_repository.py`, `mission_runtime_projection.py`, `vertical_know_how.py`, `deliverable_runtime_state.py`, `shadow_preview.py`, `deliverable_contract.py`.

This verifies *source identity*, not full runtime behavior identity, because input meaning has changed.

## Admission behavior risks (source-verified; not yet differentially triggered)

The current structured mission, vertical-template, and ability-runtime creation routes now call `build_objective_interpretation_snapshot`. On a `ValueError`, they return 422 before proceeding. Frozen PR569 did not contain these new pre-mutation interpretation calls.

Although the resulting snapshots declare `interpretation_usage="diagnostic_only"`, an interpreter error can now block a mission that would previously continue through ordinary typed intake. The five selected entry-point tests succeeded on both revisions under ordinary inputs; **differential admission failure conditions were not exercised**. This is a distinct compatibility risk.

## Remaining blind spots and next engineering gate

1. Trace all route validation exceptions and distinguish ordinary invalid inputs from diagnostic interpretation failures; prove a diagnostic-only read model cannot inadvertently deny otherwise valid structured input unless this is explicitly intended.
2. Define a versioned, downgrade-safe proposal serializer/adapter; retest current-to-frozen record readback, including the additional intelligence-envelope validation errors. Preserve exact interpretation provenance without rewriting original authority fields.
3. Re-run the same two-revision test harness with a broader semantic corpus after fixing clause-scoped negation.
4. Prove actual transactional confirmation, tenant-isolated persisted proposal readback, task graph materialization, and queue admission under disposable database/worker test infrastructure **before claiming full runtime parity**.

**Decision:** The integrated recovery preserves the principal legacy downstream implementations and selected lifecycle contracts. One affirmative-qualification capability expansion is confirmed. Frozen-binary rollback compatibility is **definitively broken at the model-deserialization boundary**. No full live-runtime parity or broad legacy admission equivalence is claimed.

**Branch policy:** This audit adds only observer code and evidence; it does not change `recovery/pr569-base` operational code or `main`. Historical post-569 capability recovery remains deferred.
