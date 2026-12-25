# Live Runtime Proof Release Gate

**Status:** Active · **Owner:** Engineering · **Last reviewed:** 2026-12-18 · **Source:** `fad996a`

[Main CI](../../.github/workflows/ci.yml) runs this job on pushes to `main` after integration, migration safety and Docker builds. [Run 50231667359](https://github.com/1devteam/ajenda-ai/actions/runs/50231667359) completed the proof successfully. A PR check alone does not establish that the main-push job ran.

## Local reproduction

Use a fresh checkout with Git history including `HEAD^`, Python 3.12, Bash, curl, grep and local Docker Compose v2. Use a private, isolated host with free service ports. The proof exposes a staging verification token and uses logging email. The preparer targets the local Unix socket. Use the same local daemon for the shell script and clear conflicting Compose, proof and application overrides first.

From the repository root in a clean shell, run the following as one block. The subshell stops on failure. The proof restarts its selected project, so never point it at an operational stack.

```bash
(
  set -eu
  git rev-parse --verify HEAD^ >/dev/null
  python3.12 -m venv .venv
  source .venv/bin/activate
  python -m pip install -e .
  export DOCKER_HOST=unix:///var/run/docker.sock
  unset DOCKER_CONTEXT
  export AJENDA_PROOF_COMPOSE_PROJECT_NAME="ajenda-ci-local-$(date +%s)-$$"
  export AJENDA_PROOF_COMPOSE_ENV_FILE="$(mktemp -d)/proof.env"
  export AJENDA_OPERATOR_MISSION_PROOF=1
  export AJENDA_PROOF_TIMEOUT_SECONDS=120
  export AJENDA_OPERATOR_PROOF_EXPECTED_PROSPECT_COUNT=5
  export AJENDA_OPERATOR_PROOF_INSTRUCTION="Find five software development companies in Austin using local fixture data only."
  printf 'Project %s, interpolation file %s\n' "$AJENDA_PROOF_COMPOSE_PROJECT_NAME" "$AJENDA_PROOF_COMPOSE_ENV_FILE"
  python deploy/scripts/prepare-live-proof.py
  bash deploy/scripts/live-runtime-proof.sh
)
```

Save the printed project name and path for teardown. [Preparation](../../deploy/scripts/prepare-live-proof.py) refuses existing project resources and an existing interpolation file. It generates separate private API, worker, Assurance and migrator files, validates the rendered Compose configuration and provisions roles through a disposable container. The generated files contain secrets. Keep them private and outside version control.

## What the gate asserts

1. [The shell script](../../deploy/scripts/live-runtime-proof.sh) validates Compose, stops the selected project without removing volumes, and starts db, Redis, migrate, API, worker, Assurance, frontend, Prometheus and the OpenTelemetry collector. It checks root and versioned health/readiness, PostgreSQL and Redis. It builds a GRAFT impact report using `HEAD^` and `HEAD` by default.
2. `AJENDA_OPERATOR_MISSION_PROOF=1` is mandatory. [The operator client](../../deploy/scripts/operator-mission-proof.py) checks the frontend mount and uses HTTP APIs. It expects unsupported Seattle dental research and insufficient Dallas HVAC capacity to stay blocked. It seeds local CRM data for the positive fixture case, confirms without queueing, launches and handles required reviews.
3. The client checks the task results, mission acceptance, runtime reconciliation, evidence and complete deliverable. The default case requires five prospects with company names and websites. It does not establish a live web search or a browser-driven checkout.
4. The script joins runtime evidence with static impact. Inspect the client failure even when a joined report exists. A missing evidence file also fails the gate. The join is diagnostic.
5. Assurance runs once against persisted evidence. The script checks metric names for completed tasks, active leases, worker utilization and Assurance snapshots and contradictions. It verifies Prometheus readiness and target health. Metric presence alone cannot establish zero contradictions or drained queues.

The [manual workflow](../../.github/workflows/live-runtime-proof.yml) has separate setup. At this revision it lacks the explicit editable install added to main CI by #765. Verify its own run before relying on it. See the [validation matrix](live-runtime-matrix.md) for independent scenario obligations.

## Stopping the proof

The local block leaves the stack available for [customer HTTP checks](../../ops/runbooks/paid-customer-loop-staging.md). CI stops it in an always-run step. In the same checkout, set the two variables to the exact values printed earlier and verify the project before stopping it.

```bash
docker compose -p "${AJENDA_PROOF_COMPOSE_PROJECT_NAME:?set the printed project}" \
  --env-file "${AJENDA_PROOF_COMPOSE_ENV_FILE:?set the printed path}" \
  -f deploy/compose/docker-compose.prod.yml down --remove-orphans
```

This retains database volumes. Protect the interpolation file and the four process files while retained data is needed.

## Standalone echo diagnostics under restricted database identities

`staging-runtime-proof.sh` (one task) and `staging-scale-proof.sh` (25 tasks by
 default) share a diagnostic consumer, `staging-echo-proof.py`. Use only an
 already provisioned, dedicated proof Compose deployment. Set
 `AJENDA_PROOF_DISPOSABLE=1`, an explicit `AJENDA_PROOF_COMPOSE_PROJECT_NAME`
 (`ajenda-ci-*`, `ajenda-proof-*`, or retained `ajenda-h052-*`), and the
 matching Compose and interpolation files. No default operational target is
 permitted. The proof retains synthetic records. The worker's actual settings
 select a fresh tenant in multi-tenant mode or its unused configured pin in
 single-tenant mode; existing tenants are refused. API and worker connected
 identities and database/queue routing are checked before seeding. The API
 uses existing quota, tenant-session and admission owners; the real worker
 executes the tasks. The API reads back exact outputs, durable dispatches,
 released leases and drained queues. No provider actions are invoked.

These diagnostics do not replace the operator mission release gate or establish
 provider readiness. The older opt-in plugin, experience and capstone direct
 execution diagnostics require separate API/worker consumer reconciliation;
 do not claim restricted-role compatibility merely from the echo proof.
