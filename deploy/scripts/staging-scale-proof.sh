#!/usr/bin/env bash
# Diagnostic proof for a dedicated, already provisioned Compose deployment.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="${AJENDA_PROOF_COMPOSE_FILE:-deploy/compose/docker-compose.prod.yml}"
ENV_FILE="${AJENDA_PROOF_COMPOSE_ENV_FILE:-deploy/compose/.env.prod}"
PROJECT="${AJENDA_PROOF_COMPOSE_PROJECT_NAME:?Explicit disposable proof project required}"
TASK_COUNT="${AJENDA_SCALE_PROOF_TASK_COUNT:-25}"
PROOF_TIMEOUT_SECONDS="${AJENDA_PROOF_TIMEOUT_SECONDS:-120}"
PROOF_POLL_SECONDS="${AJENDA_PROOF_POLL_SECONDS:-2}"

# Do not default to the operational Compose project.
[[ "${AJENDA_PROOF_DISPOSABLE:-0}" == 1 ]] || { echo 'Explicit disposable proof opt-in required' >&2; exit 1; }
case "$PROJECT" in
  ajenda-ci-*|ajenda-proof-*|ajenda-h052-*) ;;
  *) echo 'Refusing non-proof Compose project' >&2; exit 1 ;;
esac
[[ -f "$ENV_FILE" && -f "$COMPOSE_FILE" ]] || { echo 'Missing proof configuration' >&2; exit 1; }
compose() {
  docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}
# Resolve the worker tenant policy from its actual running process, not interpolation.
WORKER_IDENTITY=$(compose exec -T worker python - --worker < "$SCRIPT_DIR/staging-echo-proof.py")
compose exec -T api python - --worker-identity "$WORKER_IDENTITY" --count "$TASK_COUNT" \
  --timeout "$PROOF_TIMEOUT_SECONDS" --poll "$PROOF_POLL_SECONDS" < "$SCRIPT_DIR/staging-echo-proof.py"
echo 'PASS: staging scale proof complete'
