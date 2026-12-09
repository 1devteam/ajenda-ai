# H052 corrective implementation record

Base: `bb2f4ad36bdeb542ab9b8357b8dbdeffad21bb6a`, tree
`b08f2e38e7a59931c309d20d0968c7d368d978c4`, branch `advancement/e01-security`.
Initial checkout clean. H051 qualification is retained, not rerun as discovery.
No operational database changes, pushes, deployments or historical migration edits authorized.

## UPG/LAP: OIDC tenant activation

Responsibility: `OidcLoginService.complete_login` verifies provider identity, resolves
membership and issues the customer session with a durable audit event. Existing
`activate_tenant_session` owns transaction-local tenant context.
Source finding: activation was inside the pending-verification branch; active
members skipped it. Membership linking/activation mutate ORM state; audit append
flushes the session. Context must therefore be established after identity/member
resolution and subject consistency validation, before tenant lookup/session/audit.
Dependencies: member, tenant, auth-session and audit repositories; ID token
validator; tenant session utility; OIDC routes and integration tests.
Pitfalls: wrong subject, absent membership, pending/active/linked members, tenant
unavailable, context failure, stale transaction and audit flush failure.
Invariants: no issuance without successful context activation; context derives
from resolved membership; existing authentication rejection paths remain intact.
Proof: regression matrix for active/pending and linked/unlinked members with
ordering assertions, failure injection, existing auth suites and isolated PG proof.
No new authentication or authorization owner is introduced.

## UPG/LAP: migration graph scanner

Responsibility: existing semantic inventory reports forward migration RLS state;
it does not authorize runtime work. Source finding: whole-file regex scans include
downgrade bodies, only match unqualified tables, accumulate policies without
removal, and require admin_bypass for completeness.
Dependencies: graph builder, impact/proof selection, semantic hardening tests,
all historical migrations and architecture graph artifact.
Pitfalls: SQL operation order, quoted/schema-qualified identifiers, loop templates,
helper functions, policy removal/recreation, downgrade-only strings and comments.
Invariants: forward state excludes downgrade effects; removals change final state;
public-qualified names map to existing table nodes; tenant RLS completeness never
requires an administrative bypass. Static inventory is not database execution proof.
Proof: synthetic migration fixtures testing opposing upgrade/downgrade behavior,
ordered policy removal, qualified relations and the repository graph gates.

Initial GRAFT graph: 1703 nodes, 4922 edges. Explicit seeds: OIDC service and
semantic inventory scanner; no unmapped files, 32 impacted tests, three relevant
invariants. Raw analysis: `/tmp/h052-impact-initial.json` and
`/tmp/h052-proof-initial.json`. Graph selections include optional live-provider
suites; these do not substitute for isolated database security proof.

## First implementation unit: qualification

- OIDC context now activates for every resolved, subject-consistent member before
  tenant lookup, session issuance and audit append. Pending activation is preserved.
- Scanner consumes upgrade SQL in source order, resolves literal loop/helper
  arguments, normalizes public-qualified identifiers, handles policy removal and
  RLS disabling/unforcing. It excludes downgrade-only changes. Administrative
  bypass is no longer a completeness requirement.
- `python -m pytest tests/unit/services/test_oidc_login_service.py tests/unit/services/test_oidc_refresh_single_use.py tests/unit/auth/test_oidc_flow_contract.py tests/contract/api/test_oidc_auth_routes.py tests/unit/validation/test_graph_semantic_hardening.py -q`: **35 passed**, exit 0; no skips.
- `python -m pytest tests/integration/auth/test_oidc_login_service_real.py -q -ra`:
  **5 passed**, exit 0; isolated PostgreSQL 16 Alpine and Redis 7 Alpine via
  testcontainers. This fixture uses an elevated test role and does NOT prove
  restricted-role RLS enforcement. Provider token exchange/validation are mocked.
- Targeted Ruff check passed; modified Python files formatted.
- Graph rebuild: 1703 nodes, 4924 edges. `graph_completeness_audit.py`: integrity
  PASS, 21 semantic findings (existing findings remain visible).
- Initial focused run failed on the pending-member test's MagicMock `session.info`
  masquerading as an existing tenant binding. Corrected the fixture to use the
  empty dictionary of a fresh SQLAlchemy Session; production binding checks remain.
- Raw local outputs: `/tmp/h052-focused.log`, `/tmp/h052-oidc-integration.log`,
  `/tmp/h052-graph-build.log`, `/tmp/h052-graph-audit.log`.

Remaining: forward isolation migration; controlled provisioning and historical
backfill prerequisites; consumer-derived process ACLs; restricted-role consumer
qualification; deployment credential separation; full required local gates.
This record does not claim H052 completion.

## Restricted-login OIDC proof

`tests/integration/auth/test_oidc_tenant_context_real.py` exercises four combinations
of active/pending and linked/unlinked membership. Each case uses a real PostgreSQL
login with no ownership, role memberships, DDL authority or RLS bypass. Explicit
per-operation auth grants and a forced audit tenant policy isolate this proof from
unfinished provisioning work. The test verifies actual connected authority, empty
initial tenant context, successful callback, committed session/audit, own-tenant
readback, and no audit visibility without context or with another tenant context.
Provider exchange/identity claims remain fixtures; SQL and persistence are real.
Cleanup restores the original audit RLS flags in the disposable database.

Command: `python -m pytest tests/integration/auth/test_oidc_tenant_context_real.py -o addopts='-ra'`.
Result: **4 passed in 13.26s**, no skips, exit 0. Explicit GRAFT changed-file impact
maps the new integration test with no unmapped files. The test is proof of the
OIDC correction, not proof that migration 0051 or production grants exist.

## Broader gates on the implementation unit

- `mypy backend/`: PASS, 448 source files (unused configuration section note).
- `contract_drift_check.py`, `runtime_authority_inventory_check.py`,
  `migration_seed_contract_check.py`, `ability_rollout_contract_check.py`,
  `graft_plus_graft1st_reconciliation_check.py`: PASS.
- Full Ruff lint: FAIL, two import-order findings in unchanged
  `backend/api/routes/operations.py` and `tests/unit/api/test_admin_approve_review.py`.
- Full Ruff format check: FAIL, 15 unchanged files listed in `evidence/format.txt`.
- `graft_plus_gate.py --base-ref bb2f4ad3 --head-ref HEAD --skip-graph-tests
  --output /tmp/h052-graft-gate.json`: 7/8 steps passed. Graph-validator tests are
  included in the full nonintegration suite, so this wrapper did not repeat them.
  Mission contract subgate fails two unchanged CRM interpretation cases:
  `crm-deal-records-no-implied-public-observation` adds `observe_contacts`, and
  `internal-crm-readback-no-implied-qualification` adds `qualify_prospects`.
  GRAFT reconciliation, graph build, admission/drift controls, impact, proof
  selection, completeness and architecture decision all pass.
- Targeted investigation of full-suite setup errors:
  `python -m pytest tests/unit/observability/test_platform_metrics_scope.py -o addopts='-ra'`:
  two setup errors. Installed SQLAlchemy **2.0.25** cannot compile PostgreSQL UUID
  columns for the SQLite fixture. Neither the fixture nor its production consumer
  was changed in this unit. No test was skipped or weakened to hide these errors.

Raw qualification outputs are preserved under `evidence/`. The H051 checkpoint
remains an ancestor; its reported workstation qualification is not invalidated or
relabelled by this environment's separate gate results.


## Final recorded qualification state for the completed unit

`python -m pytest tests/unit/ tests/contract/ tests/deployment/ -m 'not integration' -o addopts='-ra'`:
**3328 passed, 10 failed, 2 setup errors, 1 deselected, zero skipped**, 362.66s,
exit 1. Ten health/system contract cases fail at the unchanged vector-readiness
startup assertion; two metrics setup errors are the UUID/SQLite incompatibility
above. Full raw output remains `/tmp/h052-nonintegration.log`; its failure summary
and raw-output SHA-256 are committed. No dependency credentials or operational
configuration were changed to force these gates green.

Local implementation commits: `81479a9a` (OIDC and scanner), `1f3a7d10`
(restricted-login integration proof and qualification record). This unit changes
only the established OIDC orchestration and GRAFT scanner; it introduces no new
runtime owner or authorization path. Tests and evidence are listed above.

**H052 is incomplete.** No forward primary isolation migration, production role
provisioning, process privilege matrix, or deployment credential split has been
implemented. Historical role creation and cross-tenant migration 0031 backfill
remain unresolved prerequisites. Clean/populated migration paths, orphan
visibility, API/worker/Assurance/migrator production ACLs, remaining restricted
consumers, migration round trips and separated deployment contracts remain
unqualified. The recorded isolated audit policy belongs only to the test fixture
and must not be mistaken for deployed migration behavior.

No push, deployment, operational database change, PR569 change, new checkout,
or historical migration modification was performed. H051 remains in ancestry.
