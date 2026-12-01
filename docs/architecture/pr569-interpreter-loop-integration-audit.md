# PR569 interpreter loop: source integration and extension audit

**Authoritative baseline:** `recovery/pr569-base` at `b92c26e1508e15ab68a411009f5b6e9fff035fda`.

**Scope:** Verify source wiring, functional boundaries, downstream consumers, and future extension compatibility. This audit is **not** a production-readiness assessment, a new planner, or a historical post-569 feature import. The branch `audit/pr569-interpreter-loop-contracts` is isolated.

## Verified source-level contract map

| Owner | Producer / input contract | Consumer / output contract | Boundary |
| --- | --- | --- | --- |
| Structured mission intake | `backend/api/routes/mission.py` objective and tenant profile | `interpretation.entrypoint.build_objective_interpretation_snapshot` | Read-only diagnostic; structured constraints and approvals remain route-owned |
| Vertical templates | `backend/api/routes/vertical_ops.py` template objective | Same snapshot entrypoint | Template selection and task application remain route-owned |
| Ability-runtime route | `backend/api/routes/ability_runtime.py` generated action objective | Same snapshot entrypoint | Existing selected action remains authoritative |
| Freeform composition | `MissionCompositionService.compose` raw instruction and tenant profile | `interpret_instruction_with_profile` returns typed intent, alias provenance, conflicts | Composition, not interpreter, owns downstream orchestration |
| Profile bridge | `interpretation/entrypoint.py` approved facts and tenant aliases | `intent_interpreter.interpret_instruction` with `SemanticSelection` | No direct service, repository, worker, or execution import |
| Interpreter | `intent_interpreter.py::_interpret_instruction_pass` | Typed `MissionIntent`, confidence, readiness | Interpretation only; no job selection |
| Bounded feedback | `interpretation/feedback_loop.py::interpret_with_semantic_feedback` | Accepted or rejected passes and final `MissionIntent` | Source scope and authority locked; maximum three passes |
| Semantic lattice | `semantic_lattice/resolver.py::build_semantic_selection` | Concepts, aliases, provenance, job-binding diagnostics | Pre-job `validate_job_bindings=False`; post-job true |
| Coverage / epistemic | `coverage.assess_coverage`, `epistemic.build_epistemic_context` | Assessment and evidence budget | Independent consumer |
| Business job routing | `capability_resolver.route_jobs_for_intent` | `BusinessJob` definitions and dependencies | Jobs are not granted by feedback |
| Capability resolution | `capability_resolver.resolve_jobs` | `AbilitySelection`, missing connections | Charter and credential gates remain independent |
| Planning | `plan_compiler` and `intelligence_envelope` | Steps, graph preview, gaps | Proposal only; worker and governance remain separate |

Evidence: the source audit scans all of the named files and records exact module import consumers and dependencies in `artifacts/PR569_LOOP_INTEGRATION_AUDIT.json` from GitHub Actions.

## Bounded feedback logic

1. A first pass builds `MissionIntent` from the original raw instruction and optional approved profile context.
2. The lattice considers canonical outcomes and existing semantic evidence, without prematurely validating jobs.
3. A new interpretation pass runs only if concept information changes or feedback contains grounded outcome hints.
4. The candidate is rejected on repeated state, unsupported feedback, removed outcomes, readiness regression, or changes to immutable source-derived scope and authority.
5. The loop records the pass decision and returns a typed intent. It does **not** select jobs, queue tasks, write the database, or execute actions.

### Source contract protection

The baseline protection guarded target entities, quantities, policies, constraints, and prohibitions but omitted important context/authority fields. Controlled typed-candidate probes reproduced inappropriate acceptance of changes to `approval_preference` and `context_requirements`.

The isolated audit branch extends the existing guard to `raw_instruction`, `normalized_instruction`, `quantity_provenance`, `forbidden_outcomes`, `approval_preference`, `budget_limits`, `context_requirements`, and `deliverable_request` as well as the previously protected fields. No new feedback owner or downstream authority was introduced.

The probe uses mocked candidate return values *only to drive the existing real feedback decision function through otherwise hard-to-trigger contract mutation states*. The 20 natural-language simulations invoke the real interpreter and job-routing modules without mocks.

## Known behavior and limitations

- Twenty distinct non-executing mission simulations ran on the recovery code. Structural invariants passed in all twenty. A stricter semantic fidelity check passed nineteen; the negative/positive split instruction lost the positive qualification request: `Do not assess lead quality for roofing companies. Assess lead quality for plumbers in Austin.` This is a **confirmed semantic interpretation gap**.
- The semantic feedback mechanism currently recognizes explicit qualification/lead-quality feedback. It is not a generic capability-discovery or adaptive learning mechanism.
- The bounded loop reports convergence even when interpretation produces no work. Readiness and the subsequent composition status are separate contracts; **converged does not mean mission complete**.
- The main extension boundary is currently a direct call to `_semantic_outcome_feedback`. A versioned, typed feedback-provider interface is needed before attaching independent semantic or contextual modules.
- Planner, ability, execution, and governance feedback must remain distinct. A future reconciliation component should produce typed gap observations but not mutate the interpreter's authority or execute actions.

## Extension requirements (future work, not automatically approved)

Any new feedback provider must specify:

- Stable, versioned input: original instruction digest, current `MissionIntent`, immutable source scope, lattice/provenance read model, pass index, and selected non-authoritative context.
- Stable, versioned output: evidence-backed proposed outcome additions, unresolved meaning, provenance/source spans, confidence and conflict diagnostics. No jobs, credentials, action grants, or runtime state.
- Deterministic merge and rejection: no removal of existing explicit outcomes; no authority or source-scope mutation; bounded operation and no cycles; conflicting evidence is recorded, not silently overwritten.
- Compatibility: existing function signatures and downstream `MissionIntent` consumers retained; unknown provider output fails closed; provider addition does not alter current behavior unless enabled.
- Independent observation: Shadow records actual input/output and resolution, rather than writing interpretation or execution decisions.

**Architectural decision:** Keep `interpretation/entrypoint.py`, `feedback_loop.py`, `intent_interpreter.py`, and `semantic_lattice/resolver.py` under their existing owners. Do not move planner or execution logic into the interpreter.

## Evidence and verification status

- GitHub CI runs the entire source map and twenty direct interpreter scenarios, writing a JSON trace artifact.
- Synthetic guard probes are distinctly labeled in the artifact.
- The audit reports both source wiring status and semantic/extension gaps; a passing source check does not hide semantic failures.
- Live mission execution, database state, credentials, and real worker behavior are outside this phase.
- The PR560-to-main historical feature investigation is **deferred** until this source-loop contract and extensibility foundation is validated.

## Required next actions

1. Review the GitHub Actions result at the exact audit SHA.
2. Add contract assertions for all protected fields and provider-failure behavior before any provider extension.
3. Resolve clause-scoped negation without weakening contradictory-command safety.
4. Introduce a typed, optional feedback-provider interface in a separate coherent change; prove that the default path has unchanged behavior.
5. Confirm no upstream route or downstream ability/planner imports have shifted ownership; then promote the integrated baseline by reviewed PR.
