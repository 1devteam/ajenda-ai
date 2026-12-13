#!/usr/bin/env bash
set -euo pipefail

export AJENDA_DATABASE_URL="${AJENDA_DATABASE_URL:-postgresql+psycopg://ajenda_test:ajenda_test@localhost:5432/ajenda_test}"
export AJENDA_QUEUE_URL="${AJENDA_QUEUE_URL:-redis://localhost:6379/0}"
export AJENDA_ENV="${AJENDA_ENV:-test}"
export AJENDA_LOG_LEVEL="${AJENDA_LOG_LEVEL:-WARNING}"
export AJENDA_LOG_JSON="${AJENDA_LOG_JSON:-false}"
export AJENDA_APP_NAME="${AJENDA_APP_NAME:-Ajenda AI Test}"
export AJENDA_OIDC_ISSUER="${AJENDA_OIDC_ISSUER:-}"
export AJENDA_OIDC_AUDIENCE="${AJENDA_OIDC_AUDIENCE:-ajenda-api}"
export AJENDA_QUEUE_ADAPTER="${AJENDA_QUEUE_ADAPTER:-redis}"
export AJENDA_RATE_LIMIT_REQUESTS="${AJENDA_RATE_LIMIT_REQUESTS:-10000}"
export AJENDA_RATE_LIMIT_WINDOW_SECONDS="${AJENDA_RATE_LIMIT_WINDOW_SECONDS:-60}"
export AJENDA_REDACT_KEYS="${AJENDA_REDACT_KEYS:-password,secret,token,api_key,authorization,cookie,set-cookie}"

# Use the existing integration fixture owner. Historical downgrade tests
# must never touch a caller-provided database or the current-head fixture.
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != "--migration-only" ) ]]; then
  echo "Usage: $0 [--migration-only]" >&2
  exit 2
fi

report_dir="$(mktemp -d)"
trap 'rm -rf -- "$report_dir"' EXIT
python -m pytest \
  tests/integration/db/test_durable_dispatch_recovery_migration_real.py \
  tests/contract/saas/test_gtm_catalog_seed_semantics.py \
  -v --tb=short -m "integration and not live" --timeout=120 \
  --junitxml="$report_dir/migration.xml"

# Pytest may exit zero when Docker-dependent fixtures skip. A skipped
# migration proof must not qualify the release gate.
python - "$report_dir/migration.xml" <<'PYTHON'
import sys
import xml.etree.ElementTree as ET

cases = list(ET.parse(sys.argv[1]).getroot().iter("testcase"))
if len(cases) != 3 or any(
    case.find(tag) is not None for case in cases for tag in ("skipped", "failure", "error")
):
    raise SystemExit("Migration safety requires all three real PostgreSQL cases to pass")
print("PASS: historical round trips and forward-only security migration safety")
PYTHON

if [[ $# -eq 0 ]]; then
  python -m pytest tests/integration/ -v --tb=short -m "integration and not live" --timeout=60
fi
