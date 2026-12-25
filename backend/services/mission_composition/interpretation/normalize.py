"""Instruction normalization: whitespace, protected tokens, optional spelling."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from backend.services.mission_composition.interpretation.lexical import quoted_spans
from backend.services.mission_composition.interpretation.spelling import (
    SpellingCorrection,
    apply_spelling_candidates,
)

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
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
        return _EMAIL_RE.sub(_protect, _URL_RE.sub(_protect, value))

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

    if protected:
        # A single restoration pass cannot reinterpret text inside a restored URL.
        protected_pattern = re.compile(rf"{re.escape(prefix)}\d+__")
        text = protected_pattern.sub(lambda match: protected[match.group(0)], text)

    return NormalizationResult(
        original=original,
        normalized=text,
        spelling_corrections=corrections,
        components_active=components,
    )
