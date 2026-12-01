"""Advisory objective interpretation must never decide structured admission."""

from __future__ import annotations

from unittest.mock import patch

from backend.services.mission_composition.interpretation.entrypoint import (
    build_objective_interpretation_snapshot,
    optional_objective_interpretation_snapshot,
)


def test_optional_snapshot_preserves_original_authority_contract() -> None:
    instruction = "Find three companies in Austin, Texas. Do not send emails."
    snapshot = optional_objective_interpretation_snapshot(
        instruction,
        profile=None,
        source_kind="direct_intake",
    )
    assert snapshot is not None
    assert snapshot == build_objective_interpretation_snapshot(
        instruction,
        profile=None,
        source_kind="direct_intake",
    )
    assert snapshot["interpretation_usage"] == "diagnostic_only"
    assert snapshot["grants_execution_authority"] is False


def test_optional_snapshot_absent_on_interpreter_value_error() -> None:
    with patch(
        "backend.services.mission_composition.interpretation.entrypoint.build_objective_interpretation_snapshot",
        side_effect=ValueError("invalid semantic advice"),
    ):
        snapshot = optional_objective_interpretation_snapshot(
            "Valid structured mission objective",
            source_kind="direct_intake",
        )
    assert snapshot is None


def test_optional_snapshot_absent_on_unexpected_interpreter_exception() -> None:
    with patch(
        "backend.services.mission_composition.interpretation.entrypoint.build_objective_interpretation_snapshot",
        side_effect=RuntimeError("unavailable optional interpreter"),
    ):
        snapshot = optional_objective_interpretation_snapshot(
            "Valid structured mission objective",
            source_kind="vertical_template",
        )
    assert snapshot is None


def test_optional_profile_failure_is_contained_without_inventing_semantics() -> None:
    calls = []

    def broken_profile_loader() -> object:
        calls.append("attempt")
        raise RuntimeError("optional profile retrieval failed")

    snapshot = optional_objective_interpretation_snapshot(
        "Valid structured mission objective",
        source_kind="direct_intake",
        profile_loader=broken_profile_loader,
    )
    assert calls == ["attempt"]
    assert snapshot is None


def test_diagnostic_failure_does_not_log_instruction_or_profile(caplog: object) -> None:
    from pytest import LogCaptureFixture

    assert isinstance(caplog, LogCaptureFixture)
    secret = "confidential-mission-instruction"
    with patch(
        "backend.services.mission_composition.interpretation.entrypoint.build_objective_interpretation_snapshot",
        side_effect=RuntimeError(secret),
    ):
        assert (
            optional_objective_interpretation_snapshot(
                secret,
                source_kind="ability_action",
            )
            is None
        )
    assert secret not in caplog.text
    assert "diagnostic_objective_interpretation_failed" in caplog.text
