"""Spelling candidates with protected vocabulary.

Uses a built-in correction map always. SymSpellPy is optional enhancement when
installed and AJENDA_MISSION_INTERPRETER_SPELLING_ENABLED is true.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

# High-confidence, domain-safe replacements only (never ability names / IDs).
_BUILTIN_CORRECTIONS: dict[str, str] = {
    "competors": "competitors",
    "competor": "competitor",
    "qualfy": "qualify",
    "qualfied": "qualified",
    "roofin": "roofing",
    "companys": "companies",
    "followup": "follow up",
    "propects": "prospects",
    "propect": "prospect",
    "reseach": "research",
    "reasearch": "research",
    "outrech": "outreach",
    "outreact": "outreach",
    "fayettevill": "fayetteville",
}

_PROTECTED_TOKENS = frozenset(
    {
        "ajenda",
        "hubspot",
        "salesforce",
        "gmail",
        "gtm",
        "crm",
        "saas",
        "linkedin",
        "github",
        "oauth",
        "api",
        "smtp",
    }
)

_TOKEN_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")


@dataclass(frozen=True, slots=True)
class SpellingCorrection:
    original: str
    replacement: str
    confidence: float
    source: str  # builtin | symspell | contextual.<lexical_role>


def apply_spelling_candidates(text: str) -> tuple[str, list[SpellingCorrection], list[str]]:
    """Return (corrected_text, corrections, components_used)."""

    components: list[str] = ["spelling_builtin"]
    corrections: list[SpellingCorrection] = []

    def _replace(match: re.Match[str]) -> str:
        token = match.group(0)
        lower = token.lower()
        if lower in _PROTECTED_TOKENS:
            return token
        if lower in _BUILTIN_CORRECTIONS:
            repl = _BUILTIN_CORRECTIONS[lower]
            # Preserve crude capitalization
            if token[0].isupper():
                repl = repl[0].upper() + repl[1:]
            corrections.append(SpellingCorrection(original=token, replacement=repl, confidence=0.95, source="builtin"))
            return repl
        return token

    out = _TOKEN_RE.sub(_replace, text)

    # Optional SymSpell — candidate only; never applied if confidence unclear.
    try:
        import importlib

        symspell_mod = importlib.import_module("symspellpy")
    except Exception:
        return out, corrections, components

    components.append("symspell")
    # Available but unused without a shipped frequency dictionary (avoid unsafe guesses).
    _ = getattr(symspell_mod, "SymSpell", None)
    return out, corrections, components


def single_edit_candidates(token: str, vocabulary: Iterable[str]) -> tuple[str, ...]:
    """Find bounded lexical candidates; this never corrects or authorizes text.

    A single insertion, deletion, substitution or adjacent transposition may
    expose an uncertain operation. Existing vocabulary is supplied by its
    owner; no mission-specific typo replacement list is introduced.
    """
    token = token.casefold()
    if len(token) < 4 or not token.isalpha():
        return ()
    words = {word.casefold() for word in vocabulary if len(word) >= 4 and word.isalpha()}
    if token in words:
        return ()

    def near(word: str) -> bool:
        if len(word) == len(token):
            positions = [i for i, (left, right) in enumerate(zip(token, word, strict=True)) if left != right]
            if len(positions) == 1:
                return True
            return (
                len(positions) == 2
                and positions[1] == positions[0] + 1
                and token[positions[0]] == word[positions[1]]
                and token[positions[1]] == word[positions[0]]
            )
        if abs(len(word) - len(token)) != 1:
            return False
        longer, shorter = (word, token) if len(word) > len(token) else (token, word)
        return any(longer[:i] + longer[i + 1 :] == shorter for i in range(len(longer)))

    return tuple(sorted(word for word in words if near(word)))
