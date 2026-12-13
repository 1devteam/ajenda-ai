"""Failure evidence must be fresh, mission-scoped, and non-authoritative."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "deploy/scripts/operator-mission-proof.py"
SHELL = ROOT / "deploy/scripts/live-runtime-proof.sh"
MISSION_ID = "proof-mission"


@pytest.fixture
def proof(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("operator_proof_diagnostics", SOURCE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "RUNTIME_EVIDENCE_OUTPUT", str(tmp_path / "evidence.json"))
    monkeypatch.setattr(module, "INSTRUCTION", "Find five companies using local fixture data only.")
    monkeypatch.setattr(module, "create_tenant_session", lambda **_: ("proof-tenant", "test-key"))
    monkeypatch.setattr(module, "assert_blocked_composition", lambda **_: None)
    monkeypatch.setattr(module.urllib.request, "urlopen", lambda *_, **__: SimpleNamespace(read=lambda: b'id="root"'))
    return module


def install_responses(
    proof: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    *,
    launch: dict[str, Any] | Exception,
    evidence: dict[str, Any] | Exception,
    status: str = "planned",
) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def request(method: str, base: str, path: str, **kwargs: Any) -> dict[str, Any]:
        calls.append((method, path))
        if path == "/v1/missions/compose":
            return {"proposal_id": "proof-proposal", "ready_to_start": True}
        if path.endswith("/confirm"):
            return {"mission_id": MISSION_ID, "runtime_queued": False}
        if path.endswith("/launch"):
            if isinstance(launch, Exception):
                raise launch
            return launch
        if path.endswith("/runtime-evidence"):
            if isinstance(evidence, Exception):
                raise evidence
            return evidence
        if path.endswith("/lifecycle"):
            return {"mission": {"status": status}}
        if path.endswith("/deliverable"):
            raise proof.ProofFailure("HTTP 404")
        raise AssertionError(f"unexpected call: {method} {path}")

    monkeypatch.setattr(proof, "request", request)
    return calls


@pytest.mark.parametrize("queued", [[], ["task-one"]])
def test_launch_blocker_retains_evidence_without_approval(
    proof: ModuleType, monkeypatch: pytest.MonkeyPatch, queued: list[str]
) -> None:
    evidence = {"mission_id": MISSION_ID, "task_flows": [{"status": "pending_review"}]}
    calls = install_responses(
        proof,
        monkeypatch,
        launch={"queued_task_ids": queued, "blockers": [{"code": "policy_review_required"}]},
        evidence=evidence,
    )
    with pytest.raises(proof.ProofFailure, match="launch returned"):
        proof.main()
    assert json.loads(Path(proof.RUNTIME_EVIDENCE_OUTPUT).read_text()) == evidence
    assert calls[-1] == ("GET", f"/v1/missions/{MISSION_ID}/runtime-evidence")
    assert sum(path.endswith("/launch") for _, path in calls) == 1
    assert not any("approve" in path for _, path in calls)


def test_launch_http_failure_retains_primary_failure(proof: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    evidence = {"mission_id": MISSION_ID, "task_flows": []}
    install_responses(proof, monkeypatch, launch=proof.ProofFailure("HTTP 503"), evidence=evidence)
    with pytest.raises(proof.ProofFailure, match="HTTP 503"):
        proof.main()
    assert json.loads(Path(proof.RUNTIME_EVIDENCE_OUTPUT).read_text()) == evidence


@pytest.mark.parametrize("wrong_mission", [False, True])
def test_unavailable_or_wrong_mission_evidence_does_not_hide_blocker(
    proof: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wrong_mission: bool
) -> None:
    evidence = {"mission_id": "wrong-mission"} if wrong_mission else proof.ProofFailure("HTTP 503")
    install_responses(proof, monkeypatch, launch={"queued_task_ids": []}, evidence=evidence)
    with pytest.raises(proof.ProofFailure, match="launch returned no queued task IDs"):
        proof.main()
    assert not Path(proof.RUNTIME_EVIDENCE_OUTPUT).exists()
    assert "launch failure evidence unavailable" in capsys.readouterr().err


@pytest.mark.parametrize("status", ["running", "failed", "blocked", "cancelled", "dead_lettered"])
def test_polling_failure_or_timeout_preserves_latest_projection(
    proof: ModuleType, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    evidence = {"mission_id": MISSION_ID, "mission_status": status}
    install_responses(proof, monkeypatch, launch={"queued_task_ids": ["task-one"]}, evidence=evidence, status=status)
    times = iter([0.0, 0.0, 2.0])
    monkeypatch.setattr(proof, "TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(proof, "time", SimpleNamespace(monotonic=lambda: next(times), sleep=lambda _: None))
    with pytest.raises(proof.ProofFailure, match=r"terminal deliverable|terminal failure"):
        proof.main()
    assert json.loads(Path(proof.RUNTIME_EVIDENCE_OUTPUT).read_text()) == evidence


def test_preexisting_projection_cannot_be_reused(proof: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    output = Path(proof.RUNTIME_EVIDENCE_OUTPUT)
    output.write_text("old evidence")
    calls = install_responses(proof, monkeypatch, launch={}, evidence={})
    with pytest.raises(proof.ProofFailure, match="already exists"):
        proof.main()
    assert not calls
    assert output.read_text() == "old evidence"


def test_wrong_mission_cannot_replace_valid_projection(proof: ModuleType) -> None:
    evidence = {"mission_id": MISSION_ID, "mission_status": "running"}
    proof.persist_runtime_evidence(evidence, mission_id=MISSION_ID)
    with pytest.raises(proof.ProofFailure, match="does not match"):
        proof.persist_runtime_evidence({"mission_id": "wrong-mission"}, mission_id=MISSION_ID)
    assert json.loads(Path(proof.RUNTIME_EVIDENCE_OUTPUT).read_text()) == evidence


def test_shell_rejects_stale_evidence_before_compose(tmp_path: Path) -> None:
    docker = tmp_path / "docker"
    marker = tmp_path / "docker-called"
    docker.write_text('#!/bin/sh\ntouch "$DOCKER_MARKER"\nexit 1\n')
    docker.chmod(0o700)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    evidence = output_dir / "runtime-evidence.json"
    evidence.write_text("old evidence")
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "DOCKER_MARKER": str(marker),
        "AJENDA_PROOF_GRAFT_OUTPUT_DIR": str(output_dir),
        "AJENDA_PROOF_GRAFT_IMPACT_REPORT": str(output_dir / "graph-impact-report.json"),
        "AJENDA_PROOF_GRAFT_RUNTIME_EVIDENCE": str(evidence),
        "AJENDA_PROOF_GRAFT_RUNTIME_IMPACT": str(output_dir / "graph-runtime-impact.json"),
    }
    result = subprocess.run(["bash", str(SHELL)], env=env, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "proof output already exists" in result.stderr
    assert not marker.exists()
    assert evidence.read_text() == "old evidence"


def test_shell_joins_failed_proof_evidence_without_running_assurance(tmp_path: Path) -> None:
    marker = tmp_path / "docker-calls"
    docker = tmp_path / "docker"
    docker.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOCKER_MARKER"\ncase "$*" in *"redis-cli PING"*) echo PONG;; esac\n'
    )
    curl = tmp_path / "curl"
    curl.write_text("#!/bin/sh\nexit 0\n")
    python = tmp_path / "python"
    python.write_text("""#!/bin/sh
set -eu
case "$1" in
  *operator-mission-proof.py)
    printf '{"mission_id":"proof-mission"}\\n' > "$AJENDA_OPERATOR_PROOF_RUNTIME_EVIDENCE_OUTPUT"
    exit 1;;
  *graph_impact_analysis.py|*graph_runtime_impact.py)
    while [ "$#" -gt 0 ]; do
      if [ "$1" = --output ]; then shift; printf '{}\\n' > "$1"; exit 0; fi
      shift
    done;;
esac
exit 2
""")
    for command in (docker, curl, python):
        command.chmod(0o700)
    output_dir = tmp_path / "output"
    compose = tmp_path / "compose.yml"
    compose.touch()
    compose_env = tmp_path / "compose.env"
    compose_env.touch()
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "DOCKER_MARKER": str(marker),
        "AJENDA_PROOF_COMPOSE_FILE": str(compose),
        "AJENDA_PROOF_COMPOSE_ENV_FILE": str(compose_env),
        "AJENDA_PROOF_GRAFT_OUTPUT_DIR": str(output_dir),
        "AJENDA_PROOF_GRAFT_IMPACT_REPORT": str(output_dir / "graph-impact-report.json"),
        "AJENDA_PROOF_GRAFT_RUNTIME_EVIDENCE": str(output_dir / "runtime-evidence.json"),
        "AJENDA_PROOF_GRAFT_RUNTIME_IMPACT": str(output_dir / "graph-runtime-impact.json"),
        "AJENDA_OPERATOR_MISSION_PROOF": "1",
    }
    result = subprocess.run(["bash", str(SHELL)], env=env, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "joined GRAFT artifact preserved" in result.stderr
    assert "live operator runtime proof passed" not in result.stdout
    assert (output_dir / "graph-runtime-impact.json").exists()
    assert "assurance_loop" not in marker.read_text()
