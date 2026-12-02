"""Read-only adversarial witnesses for historical Ajenda admission duplication.

These tests intentionally describe *observed implementation behavior*, not
desirable product invariants. They must not be merged as permanent acceptance
tests. Keep the validation-only PR unmerged; change each witness to the desired
contract in the implementation PR after architectural adjudication.
"""

from __future__ import annotations

import ast
from pathlib import Path

from backend.services.mission_intake_quality import mission_requires_clarification


_REPO_ROOT = Path(__file__).resolve().parents[3]
_COMPOSITION = _REPO_ROOT / "backend" / "services" / "mission_composition"


def _literal_acceptance_fields(path: Path) -> frozenset[str]:
    """Read all literal fields of the canonical-looking acceptance dictionary."""
    module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    matches: list[frozenset[str]] = []
    for node in ast.walk(module):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=True):
            if not isinstance(key, ast.Constant) or key.value != "acceptance_contract":
                continue
            if not isinstance(value, ast.Dict):
                continue
            fields = frozenset(
                field.value
                for field in value.keys
                if isinstance(field, ast.Constant) and isinstance(field.value, str)
            )
            matches.append(fields)
    assert len(matches) == 1, f"Expected one literal acceptance contract in {path}: {len(matches)}"
    return matches[0]


def test_normal_ready_mission_passes_clarification_predicate() -> None:
    """Positive control: the queue-language check allows ordinary ready text."""
    objective = "Find three Austin software companies and prepare a sourced report."
    assert not mission_requires_clarification(
        objective=objective,
        context={"composition": {"interpretation_ready": True, "instruction": objective}},
    )


def test_ready_mission_quote_still_triggers_clarification_veto_witness() -> None:
    """Observed false-veto predicate: quoted diagnostic data overrides typed ready state.

    This proves the helper's capability to veto, not that a particular
    production mission was denied.
    """
    objective = (
        "Find three Austin software companies and write a report on customer "
        "complaints quoting the log line 'I cannot compose this mission reliably'."
    )
    assert mission_requires_clarification(
        objective=objective,
        context={"composition": {"interpretation_ready": True, "instruction": objective}},
    )


def test_confirm_compile_maintain_distinct_acceptance_schema_witness() -> None:
    """Observed duplicated contract builder: compile omits a confirm field."""
    confirmed = _literal_acceptance_fields(_COMPOSITION / "confirmation_phase.py")
    compiled = _literal_acceptance_fields(_COMPOSITION / "compile_phase.py")
    assert confirmed - compiled == {"require_observed_contacts"}
    assert not (compiled - confirmed)
    assert len(confirmed) == 17
    assert len(compiled) == 16


def test_worker_absent_field_defaults_to_contact_review_witness() -> None:
    """Worker defaults a missing compile-only acceptance key to True."""
    rollup = (_REPO_ROOT / "backend" / "services" / "worker_runtime_rollup.py").read_text(
        encoding="utf-8"
    )
    assert 'acceptance_contract.get("require_observed_contacts", True) is True' in rollup
