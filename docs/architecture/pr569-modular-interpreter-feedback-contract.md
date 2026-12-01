# PR569 interpreter feedback: modular extension contract v1

## Owner and scope

The interpreter remains the only owner of `MissionIntent` construction. The semantic lattice resolves meaning, not jobs. Composition and planning continue to own job routing, dependency resolution and proposal building. Execution, permissions, credentials, policy enforcement and worker state are **outside** the feedback extension interface.

The canonical route is unchanged unless an explicit `feedback_providers` argument is supplied. No global registry, import-time plugin discovery or dynamic network provider is introduced.

## Contract

`backend/services/mission_composition/interpretation/feedback_contract.py` defines:

- `FeedbackContext` — schema v1, original instruction, pass number, a **deep snapshot** of the current `MissionIntent`, and the semantic selection. Each extension gets its own copy.
- `FeedbackProvider` — a synchronous protocol exposing `propose(context) -> FeedbackProposal`.
- `FeedbackProposal` — schema v1, stable provider identity and semantic version, optional candidate outcome IDs, verbatim instruction source text, concept provenance, and an explicit execution-authority boolean constrained to false by validation.
- `validated_hints` — checks source inclusion, lattice grounding, unique canonical outcomes and authority before handing hints to the existing interpreter.

The built-in qualification feedback is adapted to this contract while preserving the existing `_semantic_outcome_feedback` recognition and the three-pass bounded loop.

Accepted interpretation passes retain `feedback_provider_ids` alongside outcome hints in `InterpretationPassTrace`, so an extension contribution is attributable without migrating existing records. Already-accepted outcomes are filtered from later suggestions to prevent artificial feedback cycles.

A provider output is only advisory. Hints are applied to a **new interpreter pass using the original raw instruction**. The candidate must retain existing outcomes, readiness and protected source/authority fields or the feedback loop rejects the candidate. Unrecognized hints cannot become jobs unless the current deterministic interpreter can map them.

## Source contracts

Upstream: `interpret_instruction(instruction, *, profile_context, spelling_enabled, fuzzy_enabled, semantic_selection, feedback_providers=())` and `interpret_instruction_with_profile(instruction, *, profile, feedback_providers=())`.

Downstream: unchanged `MissionIntent` and `InterpretationPassTrace` consumed by coverage, epistemic evaluation, `route_jobs_for_intent`, `resolve_jobs`, the lattice's **post-job** binding validation, the plan compiler and composition intelligence envelope.

No new field is required in existing stored `MissionIntent` records. Existing routes and composition call the default behavior, so extension providers have no effect unless explicitly supplied.

## Failure boundaries and compatibility

- Duplicate provider IDs or invalid version/output/authority/provenance reject the feedback pass.
- Exceptions from opt-in providers are contained and produce a rejected pass; prior accepted intent survives.
- Independent snapshots prevent providers from rewriting each other's context or the accepted intent.
- Unknown canonical outcomes are rejected before the interpreter is called.
- No provider may supply jobs, credentials, execution steps, permission grants or mutations: those fields are not part of the strict `FeedbackProposal` schema.
- No automatic retries, persistence or I/O in the extension orchestration. Provider implementations must obey the same purity boundary and are reviewed before registration.
- The feedback loop remains capped at three passes. A provider that cannot resolve new meaning does not cause an additional unbounded cycle.

## Validation scope

`tests/unit/services/test_interpreter_feedback_extensions.py` exercises a genuine opt-in provider (`audit lead quality`), baseline equivalence, shared tenant-aware entrypoint, invalid proposals, duplicate registrations, provider exceptions and attempted context mutation. Existing historical interpreter/lattice/compose tests and the mission-contract gate must continue to pass.

Known earlier semantic gap: mixed negative and positive qualification requests can lose the positive clause. That repair remains separate and is not hidden by this extension contract.

## Future expansion

Providers can be added as isolated modules implementing `FeedbackProvider`, with version, deterministic behavior and source evidence. They must be explicitly registered by an interpretation owner—not by the planner, ability selector, worker or a route. A future reconciliation system may consume separate planner/ability gap observations, but this v1 interface intentionally does not accept runtime authority or execution results.

Before admitting a provider, audit its upstream data source, privacy/tenant scope, latency and determinism, and ensure it cannot mutate accepted state or trigger side effects. This is a modularity foundation, not blanket authorization for arbitrary plugins.
