# Graph Architecture Evidence Manifest (schema 2.0)

## Purpose

`graph-architecture-decision.json` is the consolidated PR-facing evidence artifact for Ajenda's canonical dependency graph system.

It does not replace the underlying graph, impact report, proof manifest, completeness report, PR invariant classifier, or the repository's authoritative CI gate. It composes their architecture evidence into one deterministic view for reviewers and automation.

The input chain is:

`PR diff -> graph impact -> proof selection -> completeness audit -> architecture evidence manifest`

The raw inputs remain available as separate artifacts so reviewers can inspect the full evidence behind the report.

## Run locally

Generate the prerequisite reports, then run:

`python scripts/validation/graph_architecture_decision.py --impact-report artifacts/graph-impact-report.json --proof-manifest artifacts/graph-proof-manifest.json --completeness-report artifacts/graph-completeness-report.json --json --output artifacts/graph-architecture-decision.json`

CI performs the same composition automatically in the canonical dependency-graph workflow.

## Evidence boundary

Schema 2.0 replaces `decision.architecture_disposition` with an `evidence` object:

- `evidence_only: true`: the manifest makes no architecture or repair decision.
- `integrity_valid`: whether the graph completeness result and proof manifest validate.
- `integrity_errors`: invalid evidence, including unknown gate names, unsafe or missing
  test paths, and failed canonical completeness checks.
- `review_reasons` and `warnings`: existing review obligations and structural observations,
  not instructions to change the architecture.
- `merge_authorization: not-determined` and `full_ci_required: true`: existing CI and
  accountable engineering review remain authoritative.

An invalid evidence manifest exits nonzero; no review obligation or topology measurement
alone produces an architecture disposition. The command and historical artifact filename
are retained for existing callers. Consumers must read schema 2.0 rather than infer a
verdict from the former `decision` object.

## Evidence fingerprints

The manifest records a SHA-256 fingerprint for each normalized JSON input:

- `artifacts/graph-impact-report.json`
- `artifacts/graph-proof-manifest.json`
- `artifacts/graph-completeness-report.json`

This makes the consolidated report traceable to the exact reports it summarizes without duplicating their full payloads.

## Impact summary

The manifest includes a compact architecture-impact view:

- changed repository files
- changed graph node IDs and source paths
- unmapped changed files
- relevant invariant IDs
- classifier risk-domain IDs
- affected semantic boundary nodes
- semantic prerequisite nodes

The full transitive graph traversal remains in `graph-impact-report.json`.

## Proof summary

The manifest includes:

- selected proof-bundle IDs
- required test paths
- required CI gate categories
- review-only gates
- manual-review obligations
- selective-CI full-suite fallback state and reasons

The evidence composer reuses the selective-CI proof-manifest validator. It therefore fails closed on unknown gates, unsafe paths, or selected test paths that do not exist in the repository.

## Completeness warnings

Topology observations are kept distinct from violations.

If the impacted graph context intersects a `semantic-only` relationship, the manifest records that relationship and emits a warning. `semantic-only` means the architectural relationship is explicitly evidenced but is not corroborated by static import reachability; it is not automatically drift.

If the impacted graph context intersects a static strongly connected component that crosses architectural boundaries, the manifest records the cycle and emits a warning. Cross-boundary cycles are architectural review evidence, not automatically a merge blocker.

This distinction prevents graph topology metrics from being misrepresented as policy or security violations.

## CI behavior

The canonical dependency-graph workflow produces five synchronized artifacts:

1. `docs/architecture/dependency-graph.v1.json`
2. `artifacts/graph-impact-report.json`
3. `artifacts/graph-proof-manifest.json`
4. `artifacts/graph-completeness-report.json`
5. `artifacts/graph-architecture-decision.json`

The completeness audit is allowed to write its report even when integrity fails. The evidence composition step records invalid evidence and fails validation. It does not decide whether the architecture should change. Artifact upload runs even after failure so the available evidence is retained for diagnosis.

## Authority boundary

The architecture evidence manifest is a diagnostic report, not an architecture, repair, or merge authority.

It must never be used to bypass required CI, branch protection, live-runtime requirements, security checks, or explicit human review. Future selective-CI work may consume the manifest, but any reduction of broad regression coverage requires separate evidence and policy approval.
