# Ajenda AI — Project State Report

**Status:** Active · **Owner:** Engineering · **Last reviewed:** 2026-12-18 · **Source:** `fad996a`

[Recovered main at fad996a](https://github.com/1devteam/ajenda-ai/tree/fad996a7942b1cfe5150f36841c065867968afda) · Package `1.2.0` · Alembic head `0052_stripe_receipt_isolation`

## What the evidence establishes

[CI run 50231667359](https://github.com/1devteam/ajenda-ai/actions/runs/50231667359) reported ten successful jobs, including migration round-trip, integration tests and Live Runtime Proof. The [proof contract](validation/live-runtime-proof-release-gate.md) describes the assertions. The operator client uses local fixtures for five software companies and checks two blocked scopes. This establishes a working Compose path for those inputs. Public discovery, customer billing, production deployment and learning after restart require their own evidence.

[PR #762](https://github.com/1devteam/ajenda-ai/pull/762) brought corrective interpretation into the recovered baseline `f149e7a` at `2f7d9e9`. #763 updated frontend dependencies, #761 updated checkout and #765 installed project dependencies for the main CI proof client. #760 and #764 closed without merging. The [original qualification results](architecture/tgse-s1c20-qualification.md) describe an earlier candidate.

## Where to trace a mission

1. [Composition](../backend/services/mission_composition/service.py) produces a proposal. The [contract](../backend/services/mission_composition/contracts.py) declares schema 8, interpreter 44, job catalog 12 and capability resolver 11. The feedback loop validates withdrawals. An explicit prohibition can remove a proposed qualification while preserving research.
2. [Confirm and launch](architecture/COMPOSED_MISSION_IMPLEMENTATION_MAP.md) separate durable intent from execution. Review holds, blocked compilation and missing evidence each have different remedies.
3. [Queue dispatch](../backend/services/runtime_queue_dispatcher.py) stores dispatch intent and publishes after commit. [Maintenance](../backend/services/runtime_maintainer.py) retries due publication. A leased worker executes admitted tasks.
4. Compare task outputs with the mission lifecycle, runtime evidence and deliverable. Check requested counts, fields and provenance before claiming success. Business impact requires additional evidence.

## Tenant and deployment boundaries

- [Path classification](../backend/middleware/public_paths.py) separates authentication from tenant-header requirements. Global recovery requires `platform:operate`. Billing status requires `billing:read` and checkout and portal require `billing:manage`.
- [Migrations](architecture/SYSTEM_ARCHITECTURE.md) cover knowledge changes through 0048, Assurance at 0049, dispatch at 0050 and tenant and Stripe receipt isolation at 0051–0052. Check the deployed database separately with the authorized migration identity.
- [Restricted Compose](deployment/production-env-contract.md) separates API, worker, Assurance and migrator credentials. Kubernetes and Terraform/ECS still use shared or legacy credentials. Their manifests alone cannot establish equivalent isolation.
- [Customer staging](../ops/runbooks/paid-customer-loop-staging.md) checks signup and account reads. A live payment, email delivery or CRM mutation requires separately authorized provider testing.

## Open qualification — durable semantic learning

The [business-profile route](../backend/api/routes/business_profile.py) and [accepted knowledge application](../backend/services/knowledge/tenant_knowledge_application.py) use `BusinessProfileRepository.upsert_approved_fact`. The [interpreter entrypoint](../backend/services/mission_composition/interpretation/entrypoint.py) consumes approved tenant terminology. The [evidence bridge](../backend/services/tools/evidence_bridge.py) projects tool output lineage. Assurance assesses committed evidence and stores observations.

To qualify learning, trace an authorized correction through persisted source identity, activation, restart and a later interpretation. Verify supersession preserves unrelated facts, replay adds no independent support, stale writes and foreign tenants are rejected, and Assurance downtime cannot change the result. The fixture mission alone cannot answer these questions.
