#!/usr/bin/env bash
# Single-task diagnostic through the same proof consumer as the scale proof.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AJENDA_SCALE_PROOF_TASK_COUNT=1 \
  AJENDA_PROOF_TIMEOUT_SECONDS="${AJENDA_PROOF_TIMEOUT_SECONDS:-60}" \
  bash "$SCRIPT_DIR/staging-scale-proof.sh"
echo 'PASS: runtime proof complete'
