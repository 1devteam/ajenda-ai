"""Exercise the real checkpoint writer and subprocess lifecycle, not runtime tasks."""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

PATH = Path(__file__).resolve().parents[3] / "scripts/validation/graft_plus_gate.py"
SPEC = importlib.util.spec_from_file_location("ajenda_graft_gate_diagnostics", PATH)
assert SPEC is not None and SPEC.loader is not None
GATE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = GATE
SPEC.loader.exec_module(GATE)


@pytest.mark.parametrize(("code", "status"), [(0, "passed"), (7, "failed")])
def test_checkpoint_preserves_real_exit_and_tails(tmp_path: Path, code: int, status: str) -> None:
    report: dict[str, Any] = {"status": "incomplete", "steps": []}
    output = tmp_path / "nested" / "receipt.json"
    command = [
        sys.executable,
        "-c",
        f"import sys; print('x'*6000+'OUT'); print('ERR', file=sys.stderr); sys.exit({code})",
    ]
    step = GATE._run("sample", command, report=report, output=output)
    saved = json.loads(output.read_text())
    assert saved["status"] == "incomplete"
    assert saved["steps"] == [step]
    assert step["command"] == command
    assert step["returncode"] == code
    assert step["status"] == status
    assert len(step["stdout_tail"]) <= 4000
    assert step["stdout_tail"].endswith("OUT\n")
    assert step["stderr_tail"].endswith("ERR\n")


def test_launch_failure_is_preserved(tmp_path: Path) -> None:
    output = tmp_path / "receipt.json"
    report: dict[str, Any] = {"steps": []}
    with pytest.raises(FileNotFoundError):
        GATE._run("missing", [str(tmp_path / "missing")], report=report, output=output)
    saved = json.loads(output.read_text())
    assert saved["status"] == "incomplete"
    assert saved["steps"][0]["status"] == "failed"
    assert saved["steps"][0]["returncode"] is None
    assert "FileNotFoundError" in saved["steps"][0]["error"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX signal and process-group proof")
def test_running_heartbeat_and_interrupted_receipt(tmp_path: Path) -> None:
    output = tmp_path / "receipt.json"
    child_file = tmp_path / "child.pid"
    program = """
import importlib.util, signal, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("gate", sys.argv[1])
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
signal.signal(signal.SIGTERM, gate._interrupt)
report = {"status": "incomplete", "steps": []}
try:
    gate._run("long", [sys.executable, "-u", "-c", "import os,time,pathlib,sys; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); print('CHILD_STARTED'); time.sleep(60)", sys.argv[3]], report=report, output=Path(sys.argv[2]), heartbeat_seconds=0.05)
except KeyboardInterrupt:
    sys.exit(130)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", program, str(PATH), str(output), str(child_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if output.exists() and child_file.exists():
                saved = json.loads(output.read_text())
                step = saved["steps"][0]
                if step["status"] == "running" and step["elapsed_seconds"] > 0:
                    assert saved["status"] == "incomplete"
                    assert step["returncode"] is None
                    break
            time.sleep(0.02)
        else:
            pytest.fail("running heartbeat was not observed")
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 130, (stdout, stderr)
        assert "still running" in stdout
        saved = json.loads(output.read_text())
        assert saved["status"] == "incomplete"
        step = saved["steps"][0]
        assert step["status"] == "interrupted"
        assert step["returncode"] == -signal.SIGTERM
        assert "CHILD_STARTED" in step["stdout_tail"]
        with pytest.raises(ProcessLookupError):
            os.kill(int(child_file.read_text()), 0)
    finally:
        if process.poll() is None:
            process.terminate()
            process.communicate(timeout=10)
