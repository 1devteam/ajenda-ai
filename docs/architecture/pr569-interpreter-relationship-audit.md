# PR569 Interpreter: Relationship-Continuity Architecture Audit

**State:** Source-backed architectural investigation and executable evidence, not a semantic remediation.  
**Target:** `recovery/pr569-base` at source baseline `82edfe50de8608cad4d7a300c139b1cf0b8e8f7c`.  
**Evidence:** [GitHub Actions run 46638343421](https://github.com/1devteam/ajenda-ai/actions/runs/46638343421), artifact `pr569-interpreter-relationship-evidence`, produced by `scripts/validation/audit_pr569_interpreter_relationships.py`.  
**Execution mode:** 20 independent real interpreter→`MissionCompositionService(db=None).compose` observations. No DB writes, queue, worker, network call, or external side effect. Production AST references searched independently.

## Decision and scope

The failure is **not** a specific failed qualification mission. The system currently does not represent a durable, explicit, typed relationship between a source clause, its polarity, the outcome requested or forbidden, and the target to which the outcome applies. Existing flat projections can be interpreted differently at successive stages. The solution must address relational continuity across the whole interpretation and composition architecture; patching a regex or adding more phrase examples cannot prove this property.

This evidence does not justify prematurely changing the SQL database, worker, action registry or governed execution system. It establishes a defect in the **interpretation-to-composition data contract**, whose downstream effect requires guarding before execution is admitted.

## Source ownership / functional path

1. `interpretation/entrypoint.py::interpret_instruction_with_profile` reads approved profile context and tenant terminology, builds a semantic selection, calls the canonical interpreter. Structured routes can use the optional diagnostic adapter; freeform composition remains strict.
2. `intent_interpreter.py::_interpret_instruction_pass` normalizes text, classifies instruction-wide verbs and policies, extracts quantities and entities, creates outcome evidence, segments and classifies clauses, and emits `MissionIntent`.
3. `semantic_lattice/resolver.py::build_semantic_selection` resolves concepts, evidence and bindings without granting execution permission.
4. `interpretation/feedback_loop.py::interpret_with_semantic_feedback` recomputes lattice meaning and obtains typed advisory providers; re-enters the original interpreter, validates candidates, protects a source-derived field set, records pass traces and final state. The source check and schema boundary were strengthened by PR #740.
5. `interpretation/feedback_contract.py::validated_hints` checks provider ID/version and normalized inclusion of `source_text` in the full instruction, plus concept membership in the **global** semantic selection. It cannot yet prove clause-local polarity, entity, or outcome support.
6. `mission_composition/service.py::compose` consumes global intent outcomes and entities. It creates coverage/epistemic assessment, calls `route_jobs_for_intent`, resolves actions under existing charter/connection gates, plans steps, builds an intelligence envelope, and computes separate readiness and proposal status.
7. `capability_resolver.py::route_jobs_for_intent` selects jobs from `intent.requested_outcomes` and draws available inputs from `intent.target_entities`; it does not receive a typed (outcome, clause, target, polarity) relation.
8. `action_inputs.py::_compact_research_query` and `action_inputs.py::_target_bits` directly use `intent.target_entities[0]` to construct execution tool inputs (observed around lines 237 and 281). This is the concrete **first-entity collapse** downstream of any multi-entity interpretation; it is a data-transport vulnerability to invalid semantics, even with an unchanged planner.
9. `plan_compiler.py` and future worker execution consume selected jobs and typed target inputs; repairing upstream meaning cannot silently rewrite action registry, charter, credential or runtime ownership.

## Source-level representation gap

- `MissionIntent` has `requested_outcomes`, `target_entities`, `forbidden_canonical_outcomes`, `forbidden_actions`, `interpreted_clauses`, `semantic_units`, `interpretation_evidence`, `interpretation_passes` as **separate collections**.
- `InterpretedClause` has `clause_id`, `text`, `status`, `material`, `mapped_outcomes`, `reason` — **no polarity or entity binding**. `TargetEntity` has no clause/outcome reference.
- The observed model does not expose `outcome_scope_bindings` / `clause_entity_bindings` / equivalent canonical typed relation. An outcome may therefore reach job routing without an auditable answer to **which affirmative source text authorizes this action on which target**.
- The existing trace reports accepted or rejected feedback provider hints, but not an immutable source-to-target relation governing each hint.

### AST coverage snapshot (production `backend/**/*.py`)

The executable audit enumerates each field reference and named call site with source filename and line number. Measured counts include `requested_outcomes`: **66 references in 10 files**; `target_entities`: **28 in 7**; `requested_quantity`: **24 in 5**; `interpreted_clauses`: **5 in 4**; `interpretation_ready`: **5 in 3**; `forbidden_actions`: **9 in 3**; `send_policy`: **12 in 6**. These AST counts are static attribute appearances, **not confirmed dynamic execution edges** or a claim of all consumers outside Python.

## Measured cross-domain behavior (20 observations; zero runtime errors)

These are captured outputs, **not 20 semantic passes**. All were deterministic, Pydantic-round-trippable and carried non-authoritative composition-envelope classification. Those technical invariants can pass while semantic relations are wrong.

1. `affirmative_qualification`: `Assess lead quality for roofing companies in Austin.` yielded research+qualification jobs, but parsed target industry as **`lead quality for roofing`** instead of roofing. Interpretation was marked ready.
2. `negation_only`: `Do not assess lead quality for roofing companies in Austin.` yielded **research** jobs and was marked ready, despite the single clause being a prohibition rather than an affirmative research request.
3. `two_complete_entity_scopes`: `Do not assess lead quality for roofing companies in Dallas. Assess lead quality for plumbers in Austin.` yielded a research job and parsed location **`Dallas. Assess`**. Interpretation was marked ready, demonstrating cross-sentence source contamination.
4. `both_targets_positive`: two separate positive requests for different cities produced a research+qualification proposal but extracted a single contaminated target scope, including location **`Dallas. Assess`**. Interpretation was marked ready.
5. `scope_with_exception`: `Research roofing companies in Dallas but only plumbers in Austin.` yielded a ready research proposal targeting **`Dallas but only plumbers`**, rather than a resolved exclusive scope.
6. `negative_then_positive_entity` and its inverse: no target entities or jobs were produced, marked not ready. The reverse order did not restore the intended meaning.
7. `affirmative_only`: `Assess lead quality for plumbers in Austin.` returned no outcomes and was not ready. Thus a problem extends beyond negation and cannot be fixed only by the global feedback negation regex.
8. `crm_read_only`: parsed `read_crm`, no job assignments, interpretation-ready true. This illustrates why interpreter readiness and composition readiness must be distinguished.
9. Other cases traversed draft/send, approval, internal CRM write, public contacts, quantities and product comparison; inspect the complete JSON before altering any consumer. The measured `no_diagnostic_authority` condition verifies the envelope's `authority_class="read_model"`, **not comprehensive execution-safety proof**.

**Conclusion:** The currently evidenced defects span affirmative recognition, prohibition polarity, entity extraction, multi-sentence isolation, exclusive scope, and readiness. Treat them as one relational-contract failure with multiple symptoms, not five independent string bugs.

## Required canonical contract, before behavior edits

Introduce a versioned **source-grounded interpretation relation** owned by the interpreter. Each executable or forbidden relationship must include:

- stable instruction digest / source offsets; clause ID and exact original span;
- intent effect (`request`, `forbid`, `conditional`, or `unresolved`) and normalized outcome/policy;
- target binding(s) via stable typed entity identities, **explicitly distinguishing unbound, not-applicable and ambiguous**;
- action/outcome evidence and semantic concept provenance, including whether the assertion is directly explicit or inferred;
- scoped quantity or constraints only where tied to the same relationship;
- consistency/conflict assessment and whether it can be projected into the legacy flat contract without widening scope.

Invariants:

1. No positive work or target can originate solely in a prohibitive/conditional clause.
2. A negative clause cannot erase a distinct positive clause without a matched scope relation.
3. A positive outcome cannot be attached to an entity from a different clause implicitly.
4. Global policies (send/write/publish/credential/charter) must remain separate from clause-specific business exclusion, with their existing authority intact.
5. Ambiguous or cross-target relations must block promotion to executable composition; clarify rather than coerce one target.
6. Feedback providers may propose only evidence-bound, compatible relations, never target rewrites, permission grants, or authority to pick jobs.
7. Existing `MissionIntent` external consumers, integration interfaces and historic single-scope behavior must remain compatible where the relationship is representable.
8. Every accepted feedback pass must preserve original scope/source relations unless a source-backed reconciliation rule explicitly proves equivalence. Candidate validation alone is insufficient.
9. The planner must receive a proven relation or fail closed; a flat outcome/target projection must not be used where it loses scope.
10. Each step must remain testable end-to-end with source-of-truth evidence, absence of side effects before approval, and negative tests.

### Engineering order (one coherent architecture change; no case-by-case patches)

**A. Source/consumer contract adjudication.** Use the archived AST inventory to identify exact request/forbid/entity/quantity/approval producers and their consumers in `service`, `capability_resolver`, `plan_compiler`, source-integration and API. Identify allowed compatibility projections and unsupported multi-target execution explicitly.

**B. Typed relational source representation.** Model the above relation with Pydantic and explicit schema version, strict offsets, target identities, clause polarity and extension provenance. Keep the old fields as generated compatibility projections rather than independent sources of truth. Do not infer a target from proximity across sentence boundaries.

**C. One reconciler, single ownership.** Source-aware extraction and semantic lattice suggestions feed **one** reconciliation step. It derives positive/negative decisions, conflict status and typed entities, and refuses unbound scopes. No new behavior should bypass this step through a legacy alias or feedback-provider path.

**D. Downstream authority and planning alignment.** Route only reconciled, explicitly scoped outcomes; preserve the old ability selection, charter, quotas, credentials, approvals and runtime system. Prove the existing planner cannot materialize work against a forbidden/other-scope entity.

**E. System-wide proof.** Expand this 20-case matrix to varied industries, entity order, pronouns, qualifiers, clauses, negation/approval combinations, CRM and non-CRM paths. Add graph reachability, mutation/property-based proof, typed backward compatibility and real nonexecuting mission compositions. Verify both successful and deliberately blocked behavior; do not define success as “all 20 jobs execute”.

## Separation of established from unproven

**Established:** the exact source representation gap, its named downstream consumers, and the 20 measured results above.  
**Not yet established:** that every possible dynamic consumer has been mapped, that all ambiguous cases can be reconciled without a clarification, that the current runtime would execute those wrongly proposed jobs, or that any future relational schema will be backward compatible without tests.  
**Not modified:** operational interpretation, SQL database, worker, `main`, governance charter and runtime dispatch.

## Sign-off status

**Architecture NOT ready for semantic behavior expansion.** A high-quality fix must establish clause→outcome→target continuity and prove that downstream cannot reinterpret flattened scope. This audit is intended to govern that correction, not be mistaken for it.
