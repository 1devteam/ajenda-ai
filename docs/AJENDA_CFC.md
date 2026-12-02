# AJENDA AI — DURABLE ENGINEERING & CODING STANDARD
## C.F.C. v1.0 — Architecture, Runtime, Evidence & Accountability
Status: APPROVED BY PROJECT OWNER — CANONICAL GOOGLE DRIVE STANDARD; REPOSITORY SYNC PENDING
Effective in Google Drive: 2026-12-02
Approved: 2026-12-02, by project owner in this conversation
Version: 1.0.0
Revision note: Initial formal adoption of the comprehensive architecture, engineering, runtime, evidence and accountability standard.
Project: 1devteam/ajenda-ai
Accountable standard owner: 1DevTeam L.L.C.
Intended scope: Human contributors, AI agents, automation, reviewers, maintainers and release operators who investigate, design, modify, test or deploy Ajenda.
Predecessor: “Ajenda C.F.C. — Conduct for Coding” (effective 2026-10-28). Preserved for history. The existing repository C.F.C. continues to govern repository edits until this approved standard is synchronized through a reviewed code change; no repository change is implied.


## PREFACE — THE FAILURE THIS STANDARD MUST PREVENT
Ajenda accumulated meaningful functionality and engineering work, yet successive efforts to “connect” existing capabilities sometimes introduced competing interpretation, coordination, evidence or permission paths. Local correctness, additional checks, more PRs and additional abstraction do not establish overall system coherence. This approved standard formalizes one simple rule: improve the established system, not a new system beside it.


A valid engineering action must preserve: (1) the user's intended meaning; (2) the rightful owner of each responsibility; (3) durable, tenant-correct system state; (4) the authorized execution path; (5) truthful evidence and outcomes; (6) recoverability; and (7) demonstrable function. These are concurrent obligations, not alternatives.


This standard explicitly rejects both reckless weakening of security and unexamined security accumulation. A security mechanism is justified by the boundary and threat it protects, not by the number of checks added. A control must not acquire unrelated planning, semantic, admission or execution authority.


## PART I — SCOPE, PRECEDENCE, VOCABULARY & HONESTY


### 1. STATUS AND DOCUMENT AUTHORITY
1.1 This is the owner-approved Ajenda engineering standard in Google Drive, version 1.0.0, effective 2026-12-02. It makes no claim that the repository, CI, runtime or contributors already comply with it. Adoption is not a production change, verified architecture migration or runtime simulation.
1.2 This standard establishes the approved policy direction. Until it is mirrored into the repository through a reviewed change, the existing repository C.F.C., AGENTS.md, and applicable repository contracts remain the enforceable code-change procedures. No requirement of the predecessor is silently waived; on conflict preserve the stricter valid safety/data-integrity boundary and obtain an explicit owner decision.
1.3 Every subsequent revision must identify its version, effective date, approving owner, approval record, predecessor archive, exact material changes and repository synchronization status. Subsequent revisions are not self-ratifying.
1.4 The document defines engineering conduct. It does not replace source-of-truth implementation, domain requirements, security obligations, customer commitments or law.
1.5 In a conflict: preserve the affected state, identify the precise incompatible clauses and affected runtime contract, obtain the responsible owner's resolution, and document the decision. Do not silently select the convenient requirement.
1.6 Normative words: MUST and MUST NOT are mandatory; SHOULD requires a documented technical reason to deviate; MAY denotes an option with no implied obligation.
1.7 Evidence status: DESIGN INTENT, HISTORICAL CLAIM, SOURCE INSPECTED, STATIC ANALYSIS, ISOLATED SIMULATION, CONTRACT TEST, REAL INTEGRATION, OBSERVED RUNTIME, and PRODUCTION OBSERVED are separate levels. Never collapse them.


### 2. PURPOSE AND SUCCESS
2.1 Ajenda must understand a user's authorized objective, determine appropriate work, coordinate it, execute through its established authority, observe the result, report honestly and learn only from qualified evidence.
2.2 System success means a legitimate, supported mission reaches its intended verified outcome. A “green” test suite is necessary where required but insufficient.
2.3 Do not trade away tenant integrity, durable data, audit truth or legitimate safety requirements to make a demonstration succeed.
2.4 Do not trade away legitimate supported functionality to simplify validation. A system that rejects every mission is not successfully governed.
2.5 The product must distinguish unsupported work, insufficient evidence, prohibited work, technical failure and successful verified negative outcomes. It must never synthesize unsupported facts simply to meet a requested quantity.


### 3. THE PRIDE PROTOCOL
3.1 Before work: read the relevant implementation completely, including the full error trace or exact failure evidence; search all call sites and affected instances; map upstream/downstream contracts; identify original owners; understand competing causes; plan the complete solution.
3.2 During work: change the owning implementation coherently; preserve invariants; avoid incidental rewrites; write production-grade types, readable interfaces, tests and documentation; consider scale, failures, concurrency, compatibility and security.
3.3 After work: execute applicable proof, inspect outputs and persisted readback, document constraints, review every changed line, and report what was not tested.
3.4 PRIDE is evaluated by the proportion of proper engineering actions, not by speed or volume. A stated target of 95%+ is an improvement goal, not a license to omit any mandatory step.
3.5 If an action was improper: acknowledge it, describe the correct action, redo the work at its rightful boundary and preserve the lesson. Do not stack patches on an unverified misunderstanding.


## PART II — CANONICAL ARCHITECTURE & OWNERSHIP


### 4. ONE RESPONSIBILITY, ONE AUTHORITATIVE OWNER
4.1 Before adding behavior, name the decision, the source of truth, the responsible component, producer(s), consumer(s), persisted identity, version, validation, and effect.
4.2 Search for ALL current mechanisms performing the same job, including historical paths, fallbacks, feature flags, legacy endpoints and background jobs.
4.3 Distinguish compatible adapters, genuine defense-in-depth, orthogonal checks and competing architecture. Similar code is not proof of duplication; a shared ability to veto, mutate or define the same truth may be.
4.4 A new owner MUST be justified with an explicit gap, a bounded responsibility, an interface contract, why existing owners cannot satisfy the need, a migration/deprecation plan and evidence of non-interference with adjacent owners.
4.5 Prohibit second planners, duplicate runtime governors, independent mission interpreters, alternate evidence truth stores, bypass execution routes, unnecessary learning authorities and shadow systems that can mutate or veto canonical state.
4.6 Version existing contracts when necessary; preserve proven functionality. A new wrapper does not become authoritative by virtue of being new.
4.7 Treat existing functional lineage as evidence to preserve, not as proof that old behavior is flawless. Assess both legacy capability and legitimate later advances.


### 5. SEPARATE THE INTELLIGENCE FUNCTIONS
5.1 Understanding determines the meaning of the user's instruction: objectives, subjects, scope, polarity, constraints, quantities, timeframe, evidence requirements, deliverables and clarification needs.
5.2 Work determination decides which tasks, actions and deliverables can satisfy that meaning.
5.3 Coordination establishes dependencies, readiness and sequencing for selected work.
5.4 Governance/authorization determines which specific operations may execute under established policy, tenant and permission conditions.
5.5 Worker runtime performs authorized operations via the canonical task, queue, lease and dispatcher path.
5.6 Evidence/observation records what actually occurred. Evaluation compares outcomes with the original accepted objective. Learning qualification determines what can be reused.
5.7 Each layer may consume explicit outputs from other layers, but MUST NOT silently reinterpret an earlier authority's decision or invent missing upstream truth.
5.8 Cross-layer reconciliation MUST report the first divergence at the boundary where meaning or ownership was lost. Do not treat a planning inability as evidence that the user instruction was semantically misunderstood.


### 6. INTERPRETER, SEMANTIC LATTICE AND FEEDBACK LOOP
6.1 One canonical mission interpretation owner must produce a versioned, reproducible semantic receipt. Include clause IDs, target/subject bindings, action polarity, constraints, provenance, ambiguous fields and a stable identity/fingerprint where appropriate.
6.2 Retain distinct relationships among clauses, outcomes, targets, negative requirements and deliverable fields. A correct summary is insufficient if relational structure is lost.
6.3 The semantic lattice, knowledge context, model-derived proposals and feedback providers may supply candidate interpretations or explicit conflicts; they do not independently authorize execution.
6.4 Feedback must be bounded, deterministic with fixed inputs as far as practicable, schema-versioned, and validated before acceptance. Providers cannot mutate the input object implicitly or create a second unbounded reasoning loop.
6.5 Validate version, provider identity, provenance, trust scope, clause references, allowed fields and compatibility. Reject invalid or contradictory advisory output without erasing valid intent.
6.6 An optional interpreter diagnosis MUST NOT become an admission veto unless that authority was deliberately specified and proved. Technical diagnostic failure must have its own honest classification.
6.7 Conversation references and corrections require explicit provenance and appropriate scope; stale or unrelated memory must not silently replace the user's current instruction.
6.8 Distinguish natural-language mission intake from direct typed-action requests. Both retain their established authorization boundaries; do not force all typed actions through a language interpreter or let free-text work masquerade as an already reviewed typed action.
6.9 Include counterexamples in interpretation proofs: negation, comparative shopping, named entities, plural candidate discovery, zero-result cases, relative locations, pronouns and multi-clause objectives.


### 7. RUNTIME AUTHORITY — NO COMPETING EXECUTION SPINE
7.1 Preserve the real runtime sequence: mission/plan/task graph → authorized materialization → queue admission → execution task → worker lease → dispatcher → tool invocation/action registry → durable completion, evidence and audit.
7.2 Each transition has one owner. Readiness previews, declarative records and UI state cannot enqueue work or execute handlers.
7.3 Reuse canonical admission and dispatcher contracts; compatibility routes may adapt inputs/output but may not create independent execution or authorization authorities.
7.4 State transitions must be explicit and testable, including planned, queued, claimed, running, pending review, blocked, completed, failed, dead-lettered and recovery states as defined by the current domain.
7.5 Queue authority and DB truth must remain consistent under retry, duplicate request, worker crash, lease expiry, dead-letter and post-commit cleanup failure.
7.6 The actual dispatcher action result and persisted state must agree. A provider success response cannot alone complete a mission.
7.7 No observer, graph analyzer, report writer, UI projection or optional semantic helper may acquire a veto over correctly authorized execution.


### 8. AUTHORITY CLASSES AND GOVERNANCE SCOPE
8.1 Preserve the explicit classes declarative, read_model, governed_mutation and runtime_authoritative as classifications of permissions/effects, not independent services that compete for control.
8.2 RuntimeGovernor assesses global execution/provisioning posture. PolicyGuardian assesses applicable compliance and human-review constraints. The established admission and tool authorities apply concrete task/action decisions. Each is bounded.
8.3 A control must disclose: threat/invariant, owner, enforcement site, input, output, denied behavior, approval/recovery path, logging and evidence of legitimate allowed operation.
8.4 Runtime security may deny unauthorized or unsafe effects, but should not redefine user meaning, select jobs, invent targets, calculate business success or suppress evidence.
8.5 A “security fix” that blocks an ordinary authorized mission is incomplete unless the legitimate use case was intentionally removed by approved product policy or is demonstrably unsafe.
8.6 When two gates apply, document their independent predicates and precedence; if they check the same predicate, reconcile into the rightful owner rather than layering unexplained policy.
8.7 Disabling security due to a failed test is forbidden. Relocating a duplicative decision while preserving its underlying protection is permissible only after source tracing, approval and proof.
8.8 Control metadata and a policy ledger must describe runtime truth; declaration alone does not grant or revoke actual authorization.


## PART III — SECURITY, TENANCY, PRIVACY & SUPPLY CHAIN


### 9. IDENTITY AND TENANT ISOLATION
9.1 Authenticate requests and associate them with a trustworthy principal. Authorization is evaluated using trusted tenant/principal context, never solely user-supplied IDs or frontend controls.
9.2 Enforce tenant ownership in API, service, repository, DB/RLS, cache, queue, worker, evidence, retrieval and provider credential paths.
9.3 Tenant sessions must activate the appropriate database context; testing against a superuser or RLS-bypass role cannot prove production tenant isolation.
9.4 Required tests: same-tenant permitted, foreign-tenant denied, missing context denied, background-worker scope, administrative scope and records with mixed historical ownership.
9.5 Use least privilege and explicit separation of migrator, bootstrap, API, worker and assurance credentials. Document rare elevated access and audit its usage.
9.6 Do not rewrite tenant ownership or bypass RLS to make a mission pass.


### 10. CREDENTIALS, PROVIDERS AND EXTERNAL SIDE EFFECTS
10.1 Secrets must be encrypted at rest and protected in transit; no raw credentials in task metadata, evidence, logs, UI messages, CI output or screenshots.
10.2 Resolve secrets at the runtime boundary that needs them. Enforce tenant scope, provider/type, expiration, revocation, trusted destination and permitted side-effect classification.
10.3 Classify read, internal write, external read, external write, send and publish according to real transport behavior, not a label or requested intent.
10.4 Authorization must be bound to the actual action and finalized arguments. Review approval of a draft does not authorize a silently changed payload.
10.5 Preserve human approval where required, including unambiguous pending, approved, denied, expired and revoked states.
10.6 External requests must enforce safe methods, destination and redirect policy, DNS/SSRF protections, bounded responses, transport authenticity and appropriate credentials.
10.7 Security conditions at network egress must not become a separate mission scheduler; action success must not become self-authorizing.
10.8 Use minimal real provider proof and isolated fixtures; never send unapproved email, payment, publish, CRM mutation or external contact during tests.


### 11. APPLICATION AND DEPENDENCY SECURITY
11.1 Apply appropriate request validation, output encoding, injection defenses, secure session/cookie behavior, CSRF protection where relevant, rate limits and abuse controls.
11.2 Threat-model significant changes, recording assets, entrypoints, trust boundaries, attacker capabilities, mitigations and residual risks.
11.3 Use pinned/reproducible dependency constraints, review licenses, provenance, advisories and transitive exposure. Security exceptions require expiry, owner and documented mitigation.
11.4 No hardcoded production keys; redact and rotate compromised secrets. Protect deployment and CI credentials.
11.5 Never claim regulatory compliance from a configuration flag, a unit test or generic middleware; connect each legal/contractual obligation to actual applicability and observed control.


## PART IV — DATABASE, DISTRIBUTED STATE & RELEASE COHERENCE


### 12. SCHEMA AND MIGRATION INTEGRITY
12.1 Application code, migrations, workers, assurance and deployed release artifacts must be compatible with the actual durable schema. Record exact release SHA and expected Alembic head.
12.2 The authorized migrator applies schema changes. API, worker and assurance do not improvise migrations, stamp revision history, recreate tables or silently skip schema checks.
12.3 Test additions, backfills, dual-read/write transitions if necessary, constraints, indexes, RLS, grants, foreign keys, defaults, historical nulls, populated DB migration and the planned downgrade/roll-forward behavior.
12.4 Never reset, truncate, replace or edit production databases to hide a failed migration. Destructive changes require explicit owner authorization, backup verification, data impact analysis and restoration proof.
12.5 Read schema and privileges from the actual target environment. A successful migration in another database or an old container is not sufficient.
12.6 Migration contract must include: source version, target version, compatibility window, backfill method, rollback condition, verification query, access roles, deployment order and failure response.


### 13. DURABILITY, RETRY AND RECOVERY
13.1 Design all stateful actions with transactions, idempotency and uniqueness at the correct persistence boundary.
13.2 Specify canonical ownership when DB and queue operations straddle transaction boundaries. Do not assume atomicity across systems.
13.3 Handle duplicate delivery, concurrent workers, lost acknowledgements, lease loss, timeout, cancellation, partial failure, process restart, provider success before DB failure and recovery replay.
13.4 External side effects require a strategy for exactly-once business intent or safe at-least-once processing, not a claim of exactly-once network delivery without proof.
13.5 Persist positive and negative reconciliation outcomes with actionable reason codes. Never report terminal success without required durable evidence.
13.6 Use bounded retries, exponential/backoff or explicit scheduling where appropriate, dead-letter management, visibility and operator recovery paths. Avoid unbounded recursion, repeated spontaneous retries and hidden fix loops.
13.7 Preserve queue and database invariants under failure injection; verify fresh-session readback and duplicate protection.


### 14. PERFORMANCE, SCALE AND OPERABILITY
14.1 Set measurable latency, throughput, reliability and cost requirements for critical paths before optimization.
14.2 Avoid N+1 database queries, unnecessary repeated interpretation/model calls, unbounded graphs, blocking I/O in async paths, memory growth and unbounded retry storms.
14.3 Provide capacity limits, request/task timeouts, pagination, backpressure, queue depth visibility and degradation modes that retain data safety.
14.4 Release changes require health and readiness evidence, resource sizing, structured logs/metrics/traces, failure alerting and operational runbooks appropriate to the change.
14.5 Performance claims require measurements with representative inputs and environments; benchmarks must disclose limitations.


## PART V — EVIDENCE, BUSINESS TRUTH & LEARNING


### 15. EVIDENCE DISCIPLINE
15.1 Differentiate source hit, page read, candidate identity, verified subject, observation, inferred qualification, accepted assessment, action result, outcome and impact. They are not interchangeable.
15.2 Attach source IDs, time bounds, tenant/subject ownership, transformations, qualification/version and evidence lineage to claims as relevant.
15.3 Represent zero verified matches, provider unavailable, destination blocked, malformed result, insufficient evidence and explicit negative evidence as different outcomes.
15.4 Evidence requirements must survive intake, interpretation, compilation, execution, persistence, deliverable generation and acceptance.
15.5 The system must not manufacture candidates, counts, contacts, metrics, business claims or provenance to meet a target.
15.6 Keep source observation separate from observer interpretation. Causal inference must not be asserted from recurring correlation alone.
15.7 Evidence readers, dashboards and research tools may summarize records; they cannot alter the history to fit a desired conclusion.


### 16. KNOWLEDGE, MEMORY AND LEARNING
16.1 Learning must be based on independently established outcomes and governed promotion; observation alone does not automatically become verified reusable knowledge.
16.2 Preserve subject identity, temporal validity, source freshness, supersession, evidence quality, applicability and review state.
16.3 Memory retrieval and qualification may inform proposed work but cannot confer action authorization.
16.4 Learning consolidation must be durable and replay-safe; late signals cannot disappear into already claimed/running consolidation work.
16.5 Track false positives, contradictions, stale information, invalid assumptions, regression and catastrophic forgetting where relevant.
16.6 System knowledge and human/operator decision authority remain distinct. A model's confidence is not a substitute for source evidence.


### 17. DELIVERABLES, ACCEPTANCE AND CUSTOMER TRUTH
17.1 Represent requested artifacts explicitly, including required fields, subjects, minimum/maximum counts, formats, citations and completion criteria.
17.2 Keep deliverable projection (what is required) separate from materialization (what was produced) and acceptance (whether verified outputs meet requirements).
17.3 Reopen and read results from durable task/output records, not solely a transient in-memory status.
17.4 A completed task does not automatically imply completed mission acceptance; a mission may have partial, blocked or verified empty output.
17.5 If a supported goal cannot be fulfilled, explain precisely whether the cause was unsupported ability, missing source evidence, authorization, runtime failure or unsatisfied criteria.
17.6 Customer-facing status, UI and reports must not portray assumed work as executed or provisional candidates as verified.


## PART VI — GRAPH, OBSERVERS & ARCHITECTURE RECONCILIATION


### 18. GRAFT+ AS ANALYTICAL INSTRUMENT
18.1 Use the canonical graph and its source version to map dependencies, owners, inbound/outbound contract effects, related tests, invariants, dead/unreachable paths and impact radius.
18.2 State exactly which graph, commit, artifact, seeds, operations, traversal, depth and analysis results were used. Separate graph-native outputs from later source conclusions.
18.3 Verify graph completeness and mapping freshness. Static imports, code references and semantic graph edges represent different evidence classes.
18.4 Graph suggestions do not outrank source implementation or independently authorize changes.
18.5 Before changing ownership, establish actual runtime reachability and producer/consumer relationships; a graph path alone is not execution proof.
18.6 Refactors must preserve external behavior, dependency topology intent, registry initialization, imports, test discoverability and runtime integration.


### 19. SHADOW, ASSURANCE AND NON-INTERFERENCE
19.1 Observer components are independent of the work they inspect. Observation may record evidence or identify discrepancy, but must not silently modify task truth, block mission admission or become the worker's evidence collector.
19.2 Assurance makes only the decisions granted by its verified authority contract; do not assume every “assurance” label grants a global runtime veto.
19.3 Preserve independence: compare observer enabled vs disabled using the same mission input and version; authoritative outputs must be equivalent except explicit observer artifacts.
19.4 Separate critical audit persistence from best-effort diagnostic telemetry. A dropped Shadow trace must not be mislabeled loss of canonical audit evidence.
19.5 Observe after commit where required; ensure observation failure cannot roll back canonical execution unless a mandatory, explicitly owned audit integrity requirement says otherwise.
19.6 Every proposed observer-side enforcement change requires documented threat, approved authority, source-level integration and differential runtime proof.


### 20. HISTORICAL INVESTIGATION AND ARCHITECTURE RECOVERY
20.1 Do not treat PR order as proof of causality. Compare actual PR patches, base/merge commits, branch targets, ancestry and included changes.
20.2 Classify each change as new capability, needed extension, integration, maintenance, replacement, duplicated owner, competing authority, or unmerged experiment. Multiple labels may apply.
20.3 Compare historical working capability, current recovery baseline and later candidates at exact pinned refs; protect baseline data and branches.
20.4 Preserve good advances without blindly porting their file organization or introducing new control paths.
20.5 Evaluate alternate explanations and multi-boundary causality; avoid solving one mission's symptom by hardcoding its text or special-casing the fixture.
20.6 Record first divergence in accepted meaning, planned action, authority decision, actual tool output, durable result and acceptance, rather than attributing the visible last failure to its most recent patch.
20.7 No rollback, rewrite or direct main merge merely to speed recovery without explicit approval and proof of preserved functional baseline.
20.8 The next integration decision depends on a reconciled ownership and contract matrix, not on a count of commits or “green” PRs.


## PART VII — CODE QUALITY, DESIGN AND CHANGE PRACTICE


### 21. IMPLEMENTATION QUALITY
21.1 Type-hint public Python interfaces; use typed domain models, explicit errors, sensible immutable value objects and narrow protocols for external dependencies.
21.2 Document nontrivial public contracts, invariants and failure modes through concise docstrings; avoid comments that merely restate code or become stale.
21.3 Keep modules responsibility-focused, dependency direction deliberate and import side effects controlled; avoid hidden globals, circular dependencies and ambiguous registries.
21.4 Prefer meaningful names and stable APIs over churn. Do not rename or relocate implementation solely for aesthetic symmetry.
21.5 Validate inputs at trust boundaries and outputs at contractual boundaries; avoid redundant validations that disagree on truth.
21.6 Keep deterministic logic separated from non-deterministic providers when feasible. Explicitly control randomness, model versions, time, timezone, locale and network dependencies in tests.
21.7 Handle errors with typed, attributable and safe messages; never swallow exceptions to make completion appear successful.
21.8 Keep interfaces accessible and honest. UX cannot compensate for missing durable readback.
21.9 Avoid broad catch-and-continue behavior on correctness-critical operations. Never silently weaken safety or validation to satisfy a fixture.
21.10 Avoid speculative frameworks and “future-proof” abstractions whose owner, consumer, activation and proof do not exist.


### 22. WORK ENTRY AND CHANGE DESIGN
22.1 Verify repository, remote, branch, exact SHA, clean/dirty worktree, source tree, active PRs, open incidents, migration head and target environment before stateful edits.
22.2 Read applicable AGENTS.md, active C.F.C., PROJECT_SPEC.md, architecture contracts, full relevant implementation, tests, call sites, configuration, migrations and previous decisions.
22.3 Produce an explicit UPG/LAP record for nontrivial work: objective, current behavior, authority owner, gap, evidence, affected producers/consumers, hazards, alternatives, invariant matrix, proof obligations and expected recovery.
22.4 Use GRAFT+ for dependency/impact/test discovery where available and meaningful; verify it represents the actual commit and does not substitute for source reading.
22.5 Define acceptance criteria before coding: what must work, remain unchanged, fail closed and be observable.
22.6 Design coherent updates to contracts, implementations, persistence, tests, deployment and documentation together. Avoid passing a failing test by adjusting only the test.
22.7 Create minimal, reviewable changes in the correct owner. “Smallest coherent change” means complete effect within a bounded responsibility, not a one-line workaround.
22.8 Preserve unrelated work. Do not reset, delete, force push, rewrite migrations or manipulate somebody else's PR without authorization.


### 23. TEST STRATEGY — PROOF OF BEHAVIOR, NOT JUST PRESENCE
23.1 Define positive and negative contract tests for each changed boundary. Include malformed inputs, absent dependencies, partial results, replay, foreign-tenant requests, stale leases and review rejection as applicable.
23.2 Test the actual integration when mocks suppress risk: PostgreSQL RLS roles, Redis queue semantics, worker leases, HTTP transport, credential encryption, schema migration and real API/worker route wiring.
23.3 Controlled simulation must record a fixture, pinned SHA, exact commands, expected transitions and actual durable outcomes. A hypothetical scenario is not a run.
23.4 Differential tests compare before/after behavior with identical permitted inputs and supported environmental equivalence, including observer on/off and alternative policy paths.
23.5 Regression proof must cover the whole affected producer-consumer chain, not just the changed module.
23.6 Functional missions must exercise user meaning → plan → admitted runtime → evidence → deliverable → acceptance. Include canonical successful read-only business research, internal CRM read-only, authorized writes, valid-empty, unsupported and prohibited variants.
23.7 Verify that tests can fail for the intended bug; inspect assertions, fixtures, skips, mocks, fallbacks and expected-failure classifications.
23.8 Run focused checks, graph-selected checks, relevant integration suites and broader CI gates as risk warrants. Record every check's result and proof scope.
23.9 Do not claim exhaustive coverage without defining the tested population and known exclusions.


### 24. QUALITY GATES AND RELEASE
24.1 Before merge: code review, source/contract verification, targeted tests, security/schema/tenant impact review, ABI/API compatibility and documentation accuracy.
24.2 Before staging/release: approved artifact identity, expected schema revision, backup/restore strategy, migration order, role/RLS verification, runtime readiness and rollback/roll-forward decision.
24.3 Require real mission proof for user-visible behavior changes; if no environment exists, mark the candidate awaiting integration proof, not accepted production capability.
24.4 Stop deployment when a mandatory control or proof fails. Never relabel failed as optional without an accountable contract decision.
24.5 For high-impact changes use independent review, controlled rollout, canary/staging evidence and monitorable acceptance where practical.
24.6 Record release outcome and post-release behavior; detect regressions rather than declaring success at merge time.


### 25. GIT, PR AND COLLABORATION DISCIPLINE
25.1 Maintain an explicit branch and PR ownership log. Inspect open/merged/closed PR state and merge ancestry before starting a new pass.
25.2 Prefer coherent PRs with a clear responsibility boundary and associated tests. Avoid a long stream of reactive patches that obscures root cause.
25.3 Do not stack unvalidated changes under failing CI or move an unrelated branch head to disguise source provenance.
25.4 Document rationale for any changed architecture, alternatives considered, actual acceptance proof and migration effects.
25.5 Distinguish source-diff findings from PR body assertions, author intention and runtime fact.
25.6 Do not merge to “keep moving” when a known critical invariant is unverified or failing. Conversely, avoid unnecessary approval layers for low-risk work.
25.7 Resolve and reconcile overlapping PRs rather than opening duplicate implementations of the same responsibility.


## PART VIII — DOCUMENTATION, REPORTING, AND ACCOUNTABILITY


### 26. DOCUMENT AND EVIDENCE LIFECYCLE
26.1 Keep canonical specifications, active designs, current findings, historical investigations, simulations, runtime artifacts and superseded drafts visibly separated.
26.2 Every dated finding must state source revision, date, evidence class, confidence or scope limitations, owner, status and exact next verification.
26.3 Preserve original historical records; mark SUPERSEDED, ARCHIVED, UNVERIFIED or FROZEN instead of silently altering history.
26.4 Delete only with explicit authorization and evidence that no needed provenance or unresolved findings remain.
26.5 Do not copy obsolete design assumptions into current plans as facts. Link to canonical source and newer findings.
26.6 Keep documents concise to navigate but exhaustive in critical requirements and proof attachments; split appendices as needed rather than repeating contradictory advice.


### 27. MANDATORY REPORTING
27.1 Report: verified runtime, verified source findings, changed artifacts, tests run with results, failed/unverified issues and the actual remaining blocker.
27.2 Include exact ref/commit, dirty worktree status, touched file list, migrations, external effects, tool/CI environment and source references.
27.3 “Not run,” “not accessible,” “not verified,” “historical,” and “simulated” are explicit states. Never imply more evidence than exists.
27.4 Do not fabricate repository access, tests, successful deployments, monitoring, credentials, source citations, graph outputs or customer outcomes.
27.5 Disclose all material contradictions and failed experiments. A partial but honest result is preferable to a falsely complete report.


### 28. REVIEWER AND MAINTAINER OBLIGATIONS
28.1 Reviewers must challenge ownership, sources, failure paths, hidden dependencies, proof validity and whether the change creates an independent authority.
28.2 A reviewer must not approve solely because CI is green or the implementation looks clean.
28.3 Engineers must respond to counterevidence by revising the diagnosis, not defending the original proposal.
28.4 Escalate unresolved architecture/security conflicts with the exact code paths, affected scenario and competing owner claims.
28.5 Human judgment and accountability remain essential for destructive data operations, sensitive authorization changes, live external side effects and production release.


### 29. RECUSAL, EXCEPTIONS AND FAILURE RESPONSE
29.1 Stop the unsafe portion of work when source, ownership, environment, permission or indispensable proof cannot be established. Preserve state and report the exact impediment.
29.2 Proportional exceptions for low-risk documentation or mechanical maintenance may use reduced tests when justified, but cannot waive truthfulness or source provenance.
29.3 Core tenant isolation, credential protection, runtime authorization, durable data integrity and evidence honesty cannot be bypassed by informal exception.
29.4 Any approved deviation needs an accountable owner, scope, justification, compensating control, review date and expiration.
29.5 When a change causes regression: acknowledge it, isolate, preserve evidence, restore a verified state if authorized, identify first divergence and correct the established owner. Do not disguise it as “expected” behavior.


## PART IX — OPERATIONAL CHECKLISTS & ACCEPTANCE PROTOCOL


### 30. REQUIRED CHANGE RECORD (NONTRIVIAL CHANGES)
Change ID / PR:
Repository, branch, base SHA, head SHA, merge SHA (if applicable):
Working tree state:
User/business objective:
Current source-verified behavior:
Actual issue, counterexample and rejected alternative explanations:
Correct owner and canonical contract:
Producers, consumers, event IDs, persistence identities:
Graph artifact/ref, seeds, traversal, affected tests (if used):
Security and authorization effects:
Tenant, schema, credential, queue and network effects:
Data/version compatibility and rollout/rollback:
Implementation plan:
Files actually changed:
Focused tests / integration / real runtime results:
Negative and counterfactual tests:
Functional mission outcome and acceptance:
Review decisions:
Open risks, unverified behavior, next accountable action:


### 31. MANDATORY AUTHORITY-CHANGE QUESTIONNAIRE
For every added policy check, security gate, manifest, charter, grant, approval or guard:
A. What threat or invariant is protected?
B. Who already owns that decision?
C. Why is the existing owner insufficient?
D. Does the proposed code determine intent, plan work, authorize execution, or merely validate a local resource?
E. Can it independently deny an otherwise permitted operation?
F. Is that denial reachable from the normal mission path?
G. Does a second gate decide the same predicate differently?
H. What successful ordinary behavior does it preserve?
I. What malicious/unauthorized behavior does it deny?
J. What concrete test proves both outcomes using the real boundary?
K. Can any observer or diagnostic layer influence this control?
L. How is it removed, migrated or reconciled if redundant?
No approval without answers for material enforcement changes.


### 32. RUNTIME SIMULATION MINIMUM MATRIX
S01 Normal operational read-only task completes with durable evidence.
S02 Degraded dependency allows authorized in-flight drain but blocks relevant provisioning.
S03 Restricted/recovery state prevents prohibited launch with traceable reason.
S04 Required human review remains pending until valid approval.
S05 Foreign-tenant access, credential resolution and queue claims fail closed.
S06 Authorized side-effect class executes; unauthorized class cannot.
S07 Queue enqueue/ack/lease failure preserves DB truth without duplicate external effect.
S08 Plan/task graph/materialization remain non-executing until canonical admission.
S09 Shadow/GRAFT toggled does not alter mission or runtime authority.
S10 Multi-clause intent, targets, prohibitions, quantity and deliverables survive the whole chain.
S11 Verified-zero versus provider-failure are faithfully distinguished.
S12 Canonical business mission succeeds within its supported providers and produces a verified report.
S13 Optional interpreter feedback failure cannot silently change accepted meaning or deny unrelated permitted work.
S14 Schema/role mismatch prevents serving incompatible runtime without damaging durable data.
S15 Source/knowledge applicability uses correct subject, tenant and freshness bounds.
All cases require actual execution record (SHA, command, environment, inputs, logs, persisted outputs, assertion verdict) before being reported PASS.


### 33. DEFINITION OF DONE
A change is DONE only when:
- Its actual objective and intended user-visible effect are described accurately.
- The rightful owner and integration path were established.
- The code, contracts, tests, migrations and docs are coherently updated.
- No competing authority or unowned decision was introduced.
- Applicable security, tenant, schema and runtime invariants were proved.
- Appropriate positive, negative, failure and functional scenarios were run.
- Evidence is attributable to exact source and execution environment.
- Known failures, unavailable proof and remaining risks are reported.
- The promised file/PR/deployment output exists and is verified.
If a necessary proof is unavailable, label the result “IMPLEMENTED — NOT YET VERIFIED,” not DONE.


### 34. APPROVED STANDARD — REPOSITORY TRANSITION AND MAINTENANCE
Post-approval implementation steps:
1. Perform a documented clause-by-clause crosswalk against the predecessor C.F.C.; retain the stronger valid safeguards and flag conflicts for an explicit recorded owner decision.
2. Obtain source-level confirmation for references to runtime architecture and authoritative ownership on the intended baseline. Document divergences rather than rewriting history.
3. Review for redundant process burdens and for any control that could encourage competing enforcement authority.
4. Synchronize this owner-approved Google Drive standard to the repository's controlled canonical C.F.C. location through normal code review, preserving version history and reference links. Before that merge, do not claim the repository standard was replaced.
5. Add a concise machine-readable PR/release checklist and testable architecture sentinels where appropriate. Do not turn prose requirements into a separate executable governor.
6. Run representative audit/recovery PRs against the standard and adjust ambiguous clauses.
7. Owner approval for this Google Drive standard occurred on 2026-12-02. Preserve the predecessor as historical evidence; mark repository implementation completed only when a reviewed revision is merged and verified.


## IMPLEMENTATION / VERIFICATION QUESTIONS — ADOPTION DOES NOT CLOSE THEM
Q1. Which specific source file is authoritative for the adopted C.F.C. on the current recovery branch? Verify it and AGENTS.md at the chosen SHA.
Q2. What is the exact contract owner for cross-cutting charter / ability grant / PolicyGuardian precedence? Source and runtime proof needed.
Q3. Which mission entrypoints require a canonical semantic receipt, and which are legitimate independently authorized typed actions?
Q4. Which audit and observer records are mandatory versus best-effort; where can loss be tolerated?
Q5. Which existing CI/runtime scenario gates are available and actually runnable in the current isolated recovery environment?
Q6. How will coding-standard compliance be reviewed without inventing a separate control-plane authority?


## SOURCE, APPROVAL & VERSION LINEAGE
Prior Ajenda C.F.C. (repository sync pending): https://docs.google.com/document/d/1KTMgj6iT24YAVfknCoC3M34dhQbSoPIqzN61ZRAjvfA/edit
Existing PRIDE audit protocol: https://docs.google.com/document/d/16RZH3aM3rgHMBKtF4b2j1mpEuioBWKHiH5Ieu0Uw5r8/edit
Early authority draft register: https://docs.google.com/document/d/1-TB1VJUHUus9PN8lymq41XjlFMS2Xt_9HUGhY2xeGqk/edit
Historical PR #328 source anchor: https://github.com/1devteam/ajenda-ai/pull/328
Recovery AGENTS.md and PROJECT_SPEC.md reviewed by connector from recovery/pr569-base in this drafting pass.
Historical mission runtime architecture map: docs/product/mission-runtime-architecture-map.md (source exists at both PR328 historical head and current recovery ref; behavior/wording evolved).
This owner-approved policy document is not evidence that every requirement is implemented or that runtime simulations have passed. No Ajenda repository files, branches, database objects, worker containers or production controls were modified through this Google Drive approval.