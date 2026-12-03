from pathlib import Path

import pytest

from backend.services.runtime_admission_coverage import (
    RUNTIME_ADMISSION_COVERAGE,
    validate_runtime_admission_coverage,
)


def test_runtime_admission_coverage_is_unique_and_fail_closed() -> None:
    validate_runtime_admission_coverage()

    ids = [boundary.boundary_id for boundary in RUNTIME_ADMISSION_COVERAGE]
    assert len(ids) == len(set(ids))
    assert all(boundary.fail_closed for boundary in RUNTIME_ADMISSION_COVERAGE)
    assert {"mission.graph_runtime_admission", "mission.runtime_queue_admission", "worker.dispatcher"} <= set(ids)
    admission = next(
        item for item in RUNTIME_ADMISSION_COVERAGE if item.boundary_id == "mission.graph_runtime_admission"
    )
    assert "evaluate_admission_integrity" not in admission.source_tokens
    assert "GRAFT admission integrity" not in admission.integrity_controls
    assert "rejected outcome review blocks runtime admission" in admission.source_tokens
    assert "materialization graph reference does not match current task graph" in admission.source_tokens


def test_runtime_admission_coverage_rejects_missing_source(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="source is missing"):
        validate_runtime_admission_coverage(repo_root=tmp_path)
