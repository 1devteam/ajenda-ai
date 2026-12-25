# TGSE-022 Architecture 01 repository realization

Status: **candidate development branch; known generalization defects remain**. 2026-12-24.

Base: `fad996a7942b1cfe5150f36841c065867968afda` (main, PR #762 already included). Exact executable simulation package SHA256 `c30f601f5f8e435ec63c41e62cd51e31ba14133fbb3adbf9f79cf0328365881b`. Byte-for-byte comparison against main: 1,032 source/config matches, 54 changed files, 34 new files; no missing existing source/config. All 1,120 manifest-pinned files match the simulation exactly after transfer. No frontend, deployment, migration, environment template, or CI edits. Alembic head remains 0052.

## UPG/LAP and preserved ownership

The change materializes the already-run candidate without adding corrective behavior against the 30-mission findings. Existing composition route → intent/lexical/grouping → job catalog → plan compiler/action inputs → acceptance contract → ExecutionCoordinator → queue dispatch/lease → TaskDispatcher → existing tools → durable artifacts and acceptance. Knowledge context and runtime information observation are bounded helpers rather than new planners or governors. Public-only review refinement is limited to validated public-only external reads without credentials, required permissions or elevated manifest risk, checked by the existing coordinator and runtime authority. Dependency readiness, withdrawal, cancellation and queue residue are reconciled through the existing coordinator and worker/lease ownership. GRAFT does not participate in runtime authority.

Pitfalls and invariants: preserve existing tenant and credential protections, review grants and actual action scope, no stale/partial source facts presented as verified, no retry duplicate external effects, no alternate queue authority, no hidden completion. All unchanged source/settings files and existing non-source main paths preserved. No live account access, deployment, production data changes or migration reset.

GRAFT baseline: 2,168 nodes, 6,175 edges, 539 changed nodes, 469 upstream consumers, 297 downstream dependencies, 273 impacted tests, 34 additions absent from baseline. Candidate: 2,260 nodes, 6,680 edges, 631 changed nodes, 469 upstream consumers, 297 downstream dependencies, 303 impacted tests, 11 relevant invariants, zero unmapped paths. Proof selector: 304 required tests, two required gates, one review gate; separately record execution rather than claiming all selected proof passed.

## Simulation checkpoint

- 636 native tests, 144 additional connector/acceptance/sales/draft regression tests, original ten fixture business objectives independently fulfilled on cloud and locally reproduced by the owner.
- [Thirty-mission generalization run](tgse-022-generalization.md): 30 receipts, 14 independently fulfilled, 13 with checked explicit restrictions preserved; 13 composition blocks, one 422 confirmation exception, two runtime misses. Nine reviewed synthetic CRM writes and readbacks verified. These are genuine open development findings: address them at original owners, not by admitting unfamiliar instructions without evidence.
- Fixture transport and synthetic review remain outside application source. No real provider or authentication-role qualification claimed.

## Repository proof

On the reconciled repository worktree: **701 focused unit tests passed**; original batch **10/10 independently fulfilled**, 10 receipts, no export errors, M04 approved fixture write/readback qualified. Contract drift, runtime authority inventory, migration seed contract and ability rollout validators all exited zero. Broad unit/contract/deployment run has two observed failing cases so far; full result and root investigation are outstanding. Ruff static check reports 129 findings (mostly import ordering, compound statements and Unicode); format check reports 63 files. These were preserved rather than altering the qualified candidate bytes without a new proof pass. Remaining graph manual review: known governed-egress and tenant-isolation baseline violations, route-service-injection policy drift; no claim that these are corrected. Full authenticated role/provider, production release and all graph-selected integration proof remain outstanding.

This is a development realization for review, not a production release or a claim of unrestricted mission readiness. Do not merge until reviewed and applicable blocking proof is reconciled. Full isolated runtime evidence retained outside the repository.
