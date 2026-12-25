"""Instruction normalization: whitespace, protected tokens, optional spelling."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from backend.services.mission_composition.interpretation.lexical import OPAQUE_IDENTIFIER_PATTERN, quoted_spans
from backend.services.mission_composition.interpretation.spelling import (
    SpellingCorrection,
    apply_spelling_candidates,
)

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# Explicit identifier punctuation and conventional corporate designators
# establish literal boundaries, not a prediction that an arbitrary word is a name.
_OPAQUE_ID_RE = re.compile(OPAQUE_IDENTIFIER_PATTERN)
_CORPORATE_NAME_RE = re.compile(
    r"(?<![\w])(?:[A-Z][A-Za-z0-9&'\u2019-]*[ \t]+){1,6}(?:LLC|LLP|PLC|Inc\.?|Corp\.?|Ltd\.?|LTD)\b"
)
_WS_RE = re.compile(r"\s+")
_MARKDOWN_QUOTE_PREFIX_RE = re.compile(r"(?m)^\s*>\s?")


@dataclass(slots=True)
class NormalizationResult:
    original: str
    normalized: str
    spelling_corrections: list[SpellingCorrection] = field(default_factory=list)
    components_active: list[str] = field(default_factory=list)


def normalize_instruction_text(
    instruction: str,
    *,
    spelling_enabled: bool = True,
    protect_identifiers: bool = True,
    contextual_correction: bool = True,
    fragment_binding: bool = True,
    named_crm_binding: bool = True,
) -> NormalizationResult:
    """Preserve meaning while applying safe whitespace + optional spelling fixes.

    Quoted literals, URLs and emails are protected (not spelling-corrected).
    Whitespace and markdown outside literals may be normalized. Original
    instruction is always retained by the caller for audit.
    """

    original = instruction
    text = instruction.strip()
    components: list[str] = ["regex_core", "normalize_whitespace"]
    protected: dict[str, str] = {}
    # Allocate an unused bounded-length namespace in one scan. Counting
    # occupied numeric namespaces avoids repeated scans of adversarial text.
    occupied = {match.group(1) for match in re.finditer(r"__PROT([0-9]*)_", text)}
    prefix = "__PROT_"
    if "" in occupied:
        index = 0
        while str(index) in occupied:
            index += 1
        prefix = f"__PROT{index}_"

    def _protect_value(value: str) -> str:
        token = f"{prefix}{len(protected)}__"
        protected[token] = value
        return token

    def _protect(match: re.Match[str]) -> str:
        return _protect_value(match.group(0))

    # Protect original spans before any rewrite. Resolve URLs/emails only in
    # the unquoted segments so a protection token never nests inside another.
    parts: list[str] = []
    start = 0

    def protect_unquoted(value: str) -> str:
        if not protect_identifiers:
            # Historical v45 and earlier used exactly this two-stage protection.
            return _EMAIL_RE.sub(_protect, _URL_RE.sub(_protect, value))
        # Protect the original source in one pass, never match inserted placeholders.
        literal_pattern = re.compile(
            rf"(?i:{_URL_RE.pattern})|{_EMAIL_RE.pattern}|{_CORPORATE_NAME_RE.pattern}|{_OPAQUE_ID_RE.pattern}"
        )
        return literal_pattern.sub(_protect, value)

    for span in quoted_spans(text):
        parts.append(protect_unquoted(text[start : span.start]))
        parts.append(_protect_value(span.text))
        start = span.end
    parts.append(protect_unquoted(text[start:]))
    text = "".join(parts)
    text, quote_prefix_count = _MARKDOWN_QUOTE_PREFIX_RE.subn("", text)
    text = _WS_RE.sub(" ", text)
    if quote_prefix_count:
        components.append("strip_markdown_quote_prefix")

    corrections: list[SpellingCorrection] = []
    if spelling_enabled:
        text, corrections, spell_components = apply_spelling_candidates(text)
        components.extend(spell_components)
        if contextual_correction and protect_identifiers:
            from backend.services.mission_composition.interpretation.lexical import contextual_spelling_candidates

            (
                text,
                contextual,
            ) = contextual_spelling_candidates(text)
            corrections.extend(contextual)
            if contextual:
                components.append("spelling_contextual")

    if fragment_binding and not protected:
        from backend.services.mission_composition.interpretation.lexical import bind_fragment_relations

        bound = bind_fragment_relations(text)
        if bound != text:
            text = bound
            components.append("fragment_relation_binding")

    if protected:
        # A single restoration pass cannot reinterpret text inside a restored URL.
        protected_pattern = re.compile(rf"{re.escape(prefix)}\d+__")
        text = protected_pattern.sub(lambda match: protected[match.group(0)], text)

    if named_crm_binding:
        from backend.services.mission_composition.interpretation.lexical import bind_named_crm_read

        # Bind from the original literal, before spelling can alter an identity.
        bound = bind_named_crm_read(original)
        if bound != original:
            text = bound
            corrections = []
            components.append("named_crm_relation_binding")

    return NormalizationResult(
        original=original,
        normalized=text,
        spelling_corrections=corrections,
        components_active=components,
    )


def normalize_interpretation_source(instruction: str, *, spelling_enabled: bool | None = None) -> NormalizationResult:
    """Resolve the interpreter's feature flag at its shared lexical boundary."""
    if spelling_enabled is None:
        try:
            from backend.app.config import get_settings

            spelling_enabled = bool(get_settings().mission_interpreter_spelling_enabled)
        except Exception:
            spelling_enabled = True
    return normalize_instruction_text(instruction, spelling_enabled=spelling_enabled)


def verified_normalization(
    original: str,
    normalized: str,
    *,
    protect_identifiers: bool = True,
    contextual_correction: bool = True,
    fragment_binding: bool = True,
    named_crm_binding: bool = True,
) -> NormalizationResult | None:
    """Re-derive source provenance; never trust a supplied normalized string.

    Both supported feature configurations are deterministic. Historical
    receipts need not reflect the current process's settings. This is a
    reproduction of the existing owner, not independent semantic inference.
    """
    for enabled in (True, False):
        result = normalize_instruction_text(
            original,
            spelling_enabled=enabled,
            protect_identifiers=protect_identifiers,
            contextual_correction=contextual_correction,
            fragment_binding=fragment_binding,
            named_crm_binding=named_crm_binding,
        )
        if result.normalized == normalized:
            return result
    return None
