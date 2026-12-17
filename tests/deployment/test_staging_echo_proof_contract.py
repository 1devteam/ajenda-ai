"""Diagnostic proof callers must preserve actual process and tenant authority."""

from __future__ import annotations

import os
import runpy
import subprocess
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "deploy/scripts"
PROOF = runpy.run_path(str(SCRIPTS / "staging-echo-proof.py"))


def test_worker_tenant_selection() -> None:
    a = PROOF["select_tenant"]("multi", "default")
    b = PROOF["select_tenant"]("multi", "default")
    assert isinstance(a, uuid.UUID) and a != b
    assert PROOF["select_tenant"]("single", str(a)) == a
    with pytest.raises(ValueError):
        PROOF["select_tenant"]("single", "default")
    with pytest.raises(ValueError):
        PROOF["select_tenant"]("unknown", str(a))


def test_queue_target_excludes_credentials() -> None:
    assert PROOF["queue_target"]("redis://name:secret@redis:6379/0") == ("redis", "redis", 6379, "/0")
    with pytest.raises(RuntimeError):
        PROOF["queue_target"]("http://redis:6379/0")


@pytest.mark.parametrize("body", ["", "gauge 1\ngauge 2", "gauge -1", "gauge 1 extra", "# TYPE gauge gauge\nother 1"])
def test_missing_or_ambiguous_metrics_rejected(body: str) -> None:
    with pytest.raises(RuntimeError):
        PROOF["metric_value"](body, "gauge")


def test_metric_observation() -> None:
    assert PROOF["metric_value"]("# TYPE gauge gauge\ngauge 12\nother 3\n", "gauge") == 12


@pytest.fixture
def proof_env(tmp_path: Path) -> dict[str, str]:
    docker = tmp_path / "docker"
    docker.write_text("""#!/bin/bash
set -euo pipefail
printf '%s\\n' \"$*\" >> \"$CALL_LOG\"
cat >/dev/null
if [[ \"$*\" == *'exec -T worker python - --worker' ]]; then
  [[ \"${FAIL_WORKER:-0}\" == 0 ]] || exit 7
  echo '{"database":["ajenda","127.0.0.1"],"queue":["redis","redis",6379,"/0"],"mode":"multi","tenant":"default"}'
else
  [[ \"${FAIL_API:-0}\" == 0 ]] || exit 8
fi
""")
    docker.chmod(0o700)
    env_file = tmp_path / "proof.env"
    env_file.touch()
    return {
        "PATH": f"{tmp_path}:{os.defpath}",
        "CALL_LOG": str(tmp_path / "calls"),
        "AJENDA_PROOF_COMPOSE_FILE": str(ROOT / "docker-compose.yml"),
        "AJENDA_PROOF_COMPOSE_ENV_FILE": str(env_file),
        "AJENDA_PROOF_COMPOSE_PROJECT_NAME": "ajenda-ci-test",
        "AJENDA_PROOF_DISPOSABLE": "1",
    }


@pytest.mark.parametrize(("script", "count"), [("staging-runtime-proof.sh", 1), ("staging-scale-proof.sh", 25)])
def test_wrappers_use_same_authority_and_explicit_project(proof_env: dict[str, str], script: str, count: int) -> None:
    proc = subprocess.run(["bash", str(SCRIPTS / script)], env=proof_env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    calls = Path(proof_env["CALL_LOG"]).read_text().splitlines()
    assert len(calls) == 2
    assert all("compose -p ajenda-ci-test" in line for line in calls)
    assert "exec -T worker python - --worker" in calls[0]
    assert "exec -T api python - --worker-identity" in calls[1]
    assert f"--count {count}" in calls[1]


@pytest.mark.parametrize(
    "change",
    [
        {"AJENDA_PROOF_DISPOSABLE": "0"},
        {"AJENDA_PROOF_COMPOSE_PROJECT_NAME": "operational"},
        {"AJENDA_PROOF_COMPOSE_PROJECT_NAME": ""},
    ],
)
def test_unsafe_project_refused_before_docker(proof_env: dict[str, str], change: dict[str, str]) -> None:
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "staging-scale-proof.sh")], env={**proof_env, **change}, capture_output=True
    )
    assert proc.returncode != 0
    assert not Path(proof_env["CALL_LOG"]).exists()


@pytest.mark.parametrize(("flag", "calls"), [("FAIL_WORKER", 1), ("FAIL_API", 2)])
def test_failed_process_cannot_report_pass(proof_env: dict[str, str], flag: str, calls: int) -> None:
    proc = subprocess.run(
        ["bash", str(SCRIPTS / "staging-runtime-proof.sh")],
        env={**proof_env, flag: "1"},
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "PASS:" not in proc.stdout
    assert len(Path(proof_env["CALL_LOG"]).read_text().splitlines()) == calls
