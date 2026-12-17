"""Unit tests for optional linguistic normalization helpers."""

from __future__ import annotations

from backend.services.mission_composition.intent_interpreter import interpret_instruction
from backend.services.mission_composition.interpretation.normalize import normalize_instruction_text
from backend.services.mission_composition.interpretation.spelling import apply_spelling_candidates


def test_builtin_spelling_corrects_competors() -> None:
    text, corrections, components = apply_spelling_candidates("research competors in austin")
    assert "competitors" in text.lower()
    assert any(c.original.lower() == "competors" for c in corrections)
    assert "spelling_builtin" in components


def test_protected_tokens_not_rewritten() -> None:
    text, corrections, _ = apply_spelling_candidates("connect Gmail and HubSpot CRM")
    assert "Gmail" in text or "gmail" in text.lower()
    assert not any(c.original.lower() in {"gmail", "hubspot", "crm"} for c in corrections)


def test_normalize_preserves_urls_and_emails() -> None:
    raw = "Research https://example.com/acme for owner@acme.example competors"
    result = normalize_instruction_text(raw, spelling_enabled=True)
    assert "https://example.com/acme" in result.normalized
    assert "owner@acme.example" in result.normalized
    assert "competitors" in result.normalized.lower()


def test_normalize_strips_markdown_quote_prefixes_without_losing_text() -> None:
    raw = "> Research competitors.\n  > Use public sources only."
    result = normalize_instruction_text(raw, spelling_enabled=False)

    assert result.normalized == "Research competitors. Use public sources only."
    assert "strip_markdown_quote_prefix" in result.components_active


def test_interpreter_records_spelling_component() -> None:
    intent = interpret_instruction(
        "research roofing companies in austin identify three competors",
        spelling_enabled=True,
        fuzzy_enabled=False,
    )
    assert "research_prospects" in intent.requested_outcomes
    assert "spelling_builtin" in intent.components_active or "regex_core" in intent.components_active


def test_interpreter_works_with_linguistic_helpers_disabled() -> None:
    intent = interpret_instruction(
        "Research three roofing companies in Austin and draft introductions. Do not send.",
        spelling_enabled=False,
        fuzzy_enabled=False,
    )
    assert "research_prospects" in intent.requested_outcomes
    assert "prepare_outreach" in intent.requested_outcomes
    assert intent.send_policy.mode == "forbid"


def test_literal_placeholders_survive_url_and_email_protection() -> None:
    instruction = (
        "Review __PROT_0__ and __PROT0_0__ beside "
        "https://example.test/__PROT_0__ and owner@example.test."
    )
    result = normalize_instruction_text(instruction, spelling_enabled=False)
    assert result.original == instruction
    assert result.normalized == instruction


def test_multiple_protected_values_restore_in_one_pass() -> None:
    instruction = "Use __PROT_0__ https://one.test/a https://two.test/b and owner@example.test"
    assert normalize_instruction_text(instruction, spelling_enabled=False).normalized == instruction
