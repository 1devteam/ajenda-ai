"""Structured lexical classification used alongside the deterministic interpreter.

This is an additive bridge away from unbounded regex growth. It classifies
language into bounded verb/source/entity/operation dimensions; it proposes no
outcomes, abilities, credentials, or runtime work.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from backend.services.mission_composition.semantic_lattice.definitions import (
        SemanticSelection,
        TenantSemanticOverride,
    )

LexicalVerb = Literal["read", "discover", "qualify", "write", "send", "unknown"]
LexicalSource = Literal["internal_crm", "hubspot", "salesforce", "public", "unknown"]
LexicalEntity = Literal["records", "prospects", "contacts", "pipeline", "unknown"]
LexicalOperation = Literal["read", "research", "mutation", "unknown"]


@dataclass(frozen=True, slots=True)
class LexicalFrame:
    """Bounded interpretation facts; all fields are non-authoritative."""

    verb: LexicalVerb = "unknown"
    source: LexicalSource = "unknown"
    entity: LexicalEntity = "unknown"
    operation: LexicalOperation = "unknown"
    internal_crm_read: bool = False


_READ = re.compile(r"\b(?:read|check|list|show|query|review|inspect|summari[sz]e|compare|rank)\b", re.I)
_DISCOVER = re.compile(r"\b(?:research|discover|find|search)\b", re.I)
_QUALIFY = re.compile(r"\b(?:qualify|score|rank|rate|grade)\b", re.I)
_WRITE = re.compile(r"\b(?:create|update|mutate|write|delete|remove|change)\b", re.I)
_SEND = re.compile(r"\b(?:send|deliver|dispatch|publish)\b", re.I)
_INTERNAL_CRM = re.compile(
    r"\b(?:ajenda(?:['\u2019]s)?\s+)?internal\s+(?:ajenda\s+)?crm\b|\bajenda(?:['\u2019]s)?\s+crm\b", re.I
)
_HUBSPOT = re.compile(r"\bhubspot\b", re.I)
_SALESFORCE = re.compile(r"\bsalesforce\b", re.I)
_PROSPECTS = re.compile(r"\b(?:prospects?|leads?|companies)\b", re.I)
_CONTACTS = re.compile(r"\bcontacts?\b", re.I)
_PIPELINE = re.compile(r"\b(?:pipeline|deals?|opportunities)\b", re.I)
_RECORDS = re.compile(r"\brecords?\b", re.I)


# Narrow experimental retrieval relation: a positive read/find verb and a
# named internal source in the same clause. Do not derive a read merely from
# a global CRM mention elsewhere in the request.
_CLAUSE_BOUNDARY = re.compile(r"[.!?]+(?=\s|$)|[;\n]+|\b(?:but|however|then|instead)\b", re.I)
_NEGATION = re.compile(r"\b(?:do\s+not|don['\u2019]?t|never|without|no)\b", re.I)
# A quantity bound is not a prohibition on the retrieval operation.
_QUANTITY_AWARE_NEGATION = re.compile(r"\b(?:do\s+not|don['\u2019]?t|never|without|no(?!\s+more\s+than\b))\b", re.I)
_RETRIEVAL = re.compile(r"\b(?:read|review|inspect|check|list|show|query|find|search|retrieve|pull)\b", re.I)
_STORED_SOURCE = re.compile(r"\b(?:from|stored\s+in|saved\s+in|held\s+in|recorded\s+in)\s+", re.I)


@dataclass(frozen=True, slots=True)
class QuotedSpan:
    """Offsets are in the normalized instruction, not executable content."""

    start: int
    end: int
    text: str
    closed: bool = True


def quoted_spans(text: str, *, incomplete: bool = True) -> tuple[QuotedSpan, ...]:
    """Scan balanced quote delimiters without treating possessives as quotes.

    Unbalanced quotations retain an explicit unresolved span. The legacy
    v29 projection is available for validation of its historical receipts.
    """
    pairs = {'"': '"', "'": "'", "“": "”", "\u2018": "\u2019", "`": "`"}
    spans: list[QuotedSpan] = []
    index = 0
    while index < len(text):
        opening = text[index]
        if opening not in pairs or (index and text[index - 1] == "\\"):
            index += 1
            continue
        if opening in {"'", "\u2018"} and index and text[index - 1].isalnum():
            index += 1
            continue
        closing = pairs[opening]
        end = index + 1
        while end < len(text):
            if text[end] == closing and text[end - 1] != "\\":
                if closing in {"'", "\u2019"} and end + 1 < len(text) and text[end + 1].isalnum():
                    end += 1
                    continue
                break
            end += 1
        if end < len(text):
            spans.append(QuotedSpan(index, end + 1, text[index : end + 1]))
            index = end + 1
        elif incomplete:
            spans.append(QuotedSpan(index, len(text), text[index:], False))
            break
        else:
            index += 1
    return tuple(spans)


def directive_text(text: str, *, incomplete: bool = True) -> str:
    """Mask literal content while preserving all original character offsets."""
    chars = list(text)
    for span in quoted_spans(text, incomplete=incomplete):
        chars[span.start : span.end] = " " * (span.end - span.start)
    return "".join(chars)


def quoted_evidence_values(text: str) -> dict[str, tuple[str, str | None]]:
    values: dict[str, tuple[str, str | None]] = {}
    for index, span in enumerate(quoted_spans(text)):
        prefix = f"quoted_relations.{index}."
        values[prefix + "text"] = (span.text[:1000], span.text[:1000])
        values[prefix + "start"] = (str(span.start), None)
        values[prefix + "end"] = (str(span.end), None)
        values[prefix + "closed"] = ("true" if span.closed else "false", None)
    return values


def partition_clause_polarity(text: str, *, quantity_aware: bool = True) -> tuple[list[str], list[str]]:
    """Expose positive and negative clause portions without changing the original.

    This bounded lexical observation is shared by semantic consumers, not a
    decision about permission. Contrastive boundaries terminate negation scope.
    Coordinated prohibitions remain together until such a boundary.
    """
    positive: list[str] = []
    negative: list[str] = []
    for clause in _CLAUSE_BOUNDARY.split(text):
        negation = (_QUANTITY_AWARE_NEGATION if quantity_aware else _NEGATION).search(clause)
        head = clause[: negation.start()] if negation else clause
        if head.strip(" ,"):
            positive.append(head.strip(" ,"))
        if negation:
            negative.append(clause[negation.start() :].strip(" ,"))
    return positive, negative


def positive_clause_text(text: str) -> str:
    """Keep separators between positive spans so patterns cannot cross clauses."""
    return ". ".join(partition_clause_polarity(text)[0])


_QUALIFICATION_PROHIBITION = re.compile(
    r"(?:please\s+)?(?:do\s+not|don['\u2019]?t|never)\s+(?:qualify|score|rank|rate|grade)"
    r"\s+(?:(?:the|these|those)\s+)?(?:them|prospects?|leads?|companies|competitors?|accounts?|records?)",
    re.I,
)


def qualification_prohibition_observations(
    text: str, terms: tuple[str, ...] = ()
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Separate standalone exclusions from unresolved scoped or questioned ones.

    Inspect the source boundary, not merely the text before punctuation.
    Conditional or qualified exclusions cannot justify a global withdrawal.
    """
    masked = directive_text(text)
    conditional = bool(conditional_observations(text))
    standalone: list[str] = []
    unresolved: list[str] = []
    patterns = (
        _QUALIFICATION_PROHIBITION,
        *(
            re.compile(r"(?:please\s+)?(?:do\s+not|don['\u2019]?t|never)\s+" + _evaluation_object_pattern(term), re.I)
            for term in terms
            if term
        ),
    )
    start = 0
    boundaries = [(m.start(), m.end(), m.group()) for m in _CLAUSE_BOUNDARY.finditer(masked)]
    for left, right, separator in [*boundaries, (len(masked), len(masked), "")]:
        clause = masked[start:left].strip(" ,")
        original = text[start:left].strip(" ,")
        start = right
        if not any(pattern.match(clause) for pattern in patterns):
            continue
        if (
            not conditional
            and "?" not in separator
            and original == clause
            and any(pattern.fullmatch(clause) for pattern in patterns)
        ):
            standalone.append(clause)
        else:
            unresolved.append(original)
    return tuple(dict.fromkeys(standalone)), tuple(dict.fromkeys(unresolved))


def qualification_prohibition_spans(text: str, terms: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Return only independently grounded whole-clause prohibitions."""
    return qualification_prohibition_observations(text, terms)[0]


def source_first_internal_retrieval(clause: str) -> bool:
    """Observe a leading source phrase followed by a retrieval operation."""
    source = _INTERNAL_CRM.search(clause)
    if source is None:
        return False
    prefix, tail = clause[: source.start()], clause[source.end() :]
    verb = r"(?:retrieve|read|review|inspect|check|list|show|query|find|search|pull)\b"
    if re.fullmatch(r"\s*(?:from|using|with|in)\s+(?:only\s+)?(?:the\s+)?", prefix, re.I):
        return bool(re.match(r"\s*(?:only\s*)?[,;:]?\s*(?:please\s+)?" + verb, tail, re.I))
    if re.fullmatch(r"\s*(?:the\s+)?", prefix, re.I):
        return bool(re.match(r"\s+is\s+(?:the\s+)?(?:only|sole)\s+source\s*[:,]\s*(?:please\s+)?" + verb, tail, re.I))
    return False


def _internal_retrieval(clauses: list[str]) -> bool:
    """Recognize source-bound retrieval, not a generic discovery/write command."""
    for clause in clauses:
        source = _INTERNAL_CRM.search(clause)
        if source is None:
            continue
        before_source = clause[: source.start()]
        if source_first_internal_retrieval(clause):
            return True
        verb = _RETRIEVAL.search(before_source)
        if verb is None:
            continue
        if _READ.fullmatch(verb.group()) or _STORED_SOURCE.search(before_source[verb.end() :]):
            return True
    return False


def source_relation_spans(text: str) -> list[tuple[str, str]]:
    """Return explicit, positive source/operation spans for the bounded CRM/public case.

    Preserve separate requested operations. A website output field alone is not
    a public research request. This is evidence, not an executable scope or grant.
    """
    spans: list[tuple[str, str]] = []
    for clause in partition_clause_polarity(directive_text(text))[0]:
        # Only split coordinated independently named operations, not noun lists.
        parts = re.split(
            r"\s+and\s+(?=(?:separately\s+)?(?:read|review|inspect|list|query|find|research|discover|search|retrieve|pull)\b)",
            clause,
            flags=re.I,
        )
        for part in parts:
            if _internal_retrieval([part]) and not _WRITE.search(part):
                spans.append(("internal_crm", part))
            if (
                _DISCOVER.search(part)
                and re.search(
                    r"\b(?:public\s+(?:sources?|data|records?|web)|(?:the\s+)?internet|(?:the\s+)?web)\b", part, re.I
                )
                and not _INTERNAL_CRM.search(part)
            ):
                spans.append(("public", part))
            elif re.search(r"\b(?:research|discover)\b", part, re.I) and not any(
                pattern.search(part) for pattern in (_INTERNAL_CRM, _HUBSPOT, _SALESFORCE)
            ):
                spans.append(("unresolved_research", part))
    # Preserve each operation in instruction order. Explicitly separate
    # unspecified-source operations remain unresolved even when a public
    # operation is already present; incidental source-free mentions do not.
    kinds = {kind for kind, _ in spans}
    return [
        (kind, span)
        for kind, span in spans
        if kind != "unresolved_research"
        or (
            ("internal_crm" in kinds and "public" not in kinds)
            or (bool({"internal_crm", "public"} & kinds) and re.match(r"^separately\s+", span, re.I))
        )
    ]


def classify_lexical_frame(text: str) -> LexicalFrame:
    """Classify bounded lexical dimensions without selecting a runtime path."""

    clauses, _ = partition_clause_polarity(directive_text(text))
    positive = ". ".join(clauses)
    source: LexicalSource = "unknown"
    if _INTERNAL_CRM.search(positive):
        source = "internal_crm"
    elif _HUBSPOT.search(positive):
        source = "hubspot"
    elif _SALESFORCE.search(positive):
        source = "salesforce"
    elif re.search(r"\b(?:public|web|website|internet|online)\b", positive, re.I):
        source = "public"

    internal_read = source == "internal_crm" and _internal_retrieval(clauses)
    verb: LexicalVerb = "unknown"
    if _SEND.search(positive):
        verb = "send"
    elif _WRITE.search(positive):
        verb = "write"
    elif _QUALIFY.search(positive):
        verb = "qualify"
    elif internal_read:
        verb = "read"
    elif _DISCOVER.search(positive):
        verb = "discover"
    elif _READ.search(positive):
        verb = "read"

    entity: LexicalEntity = "unknown"
    if _PIPELINE.search(text):
        entity = "pipeline"
    elif _CONTACTS.search(text):
        entity = "contacts"
    elif _PROSPECTS.search(text):
        entity = "prospects"
    elif _RECORDS.search(text):
        entity = "records"

    operation: LexicalOperation = "unknown"
    if verb in {"write", "send"}:
        operation = "mutation"
    elif verb in {"discover", "qualify"}:
        operation = "research"
    elif verb == "read":
        operation = "read"

    return LexicalFrame(
        verb=verb,
        source=source,
        entity=entity,
        operation=operation,
        internal_crm_read=internal_read or (source == "internal_crm" and operation == "read"),
    )


@dataclass(frozen=True, slots=True)
class SourceReadObservation:
    """Affirmative lexical operation, with an independently named source.

    The canonical interpreter owns the mapping to existing outcomes. A source
    mention alone is not an operation, and neither observation grants authority.
    """

    source: str
    operation: str
    span: str
    canonical_span: str | None = None
    learned_term: str | None = None


_READ_SOURCE_DOMAINS = (
    ("mail", re.compile(r"\b(?:gmail|inbox)\b", re.I)),
    ("calendar", re.compile(r"\b(?:calendar|agenda)\b", re.I)),
    ("profile", re.compile(r"\b(?:approved\s+)?business\s+profile\b", re.I)),
    ("revenue", re.compile(r"\b(?:revenue|stripe)\b", re.I)),
    ("github", re.compile(r"\bgithub\s+(?:repo|repository)\b", re.I)),
    ("linkedin", re.compile(r"\blinkedin\s+profile\b", re.I)),
    ("contacts", re.compile(r"\bgoogle\s+contacts\b", re.I)),
    ("salesforce", _SALESFORCE),
)
_READ_OPERATION = re.compile(
    r"\b(?:read|review|inspect|check|list|show|query|retrieve|fetch|summari[sz]e|compare|search|look\s+up)\b", re.I
)
_OPERATION_JOIN = re.compile(
    r"\s+and\s+(?=(?:separately\s+)?(?:read|review|inspect|check|list|show|query|retrieve|fetch|summari[sz]e|compare|search|look\s+up)\b)",
    re.I,
)
_REFERENCE_DIRECTIVE = re.compile(
    r"^\s*(?:please\s+)?(?:translate\b|explain\s+(?:how|what|why)\b|define\b|what\s+is\s+(?:an?|the)\b(?!\s+difference\s+between\b)|what\s+does\b[^.!?]*\bmean\b)",
    re.I,
)


def reference_language_spans(text: str) -> tuple[str, ...]:
    """Distinguish tested explanation/translation directives from source access."""
    return tuple(
        span for span in partition_clause_polarity(directive_text(text))[0] if _REFERENCE_DIRECTIVE.search(span)
    )


def _branch_projection(text: str, *, depth: int = 0) -> str:
    """Expose leaf branch operations without promoting predicates to directives."""
    if depth > 64:
        raise ValueError("Conditional nesting exceeds the experimental observation budget")
    parts: list[str] = []
    start = 0
    for match, relation in _conditional_matches(text):
        parts.append(text[start : match.start()])
        parts.append(". " + _branch_projection(relation.consequent, depth=depth + 1) + ". ")
        if relation.alternative is not None:
            parts.append(_branch_projection(relation.alternative, depth=depth + 1) + ". ")
        start = match.end()
    parts.append(text[start:])
    return "".join(parts)


def operational_positive_spans(text: str) -> tuple[str, ...]:
    """Shared affirmative observation view of leaf operations, not predicates."""
    return tuple(
        part
        for span in partition_clause_polarity(_branch_projection(directive_text(text)))[0]
        for part in _CONSEQUENCE_BOUNDARY.split(span)
        if part.strip()
        and not _REFERENCE_DIRECTIVE.search(part)
        and constituent_roles(part).role not in {"assertion", "status_question"}
    )


# These are the existing reader domains, not an alias-to-action registry.
_LEARNED_SOURCE_CONCEPTS = (
    ("mailbox", "mail", "inbox"),
    ("calendar", "calendar", "calendar"),
    ("business_profile", "profile", "business profile"),
)


def learned_source_terms(selection: SemanticSelection) -> tuple[tuple[str, str, str], ...]:
    """Consume the same matched private relation used by qualification."""
    from backend.services.mission_composition.semantic_lattice.tenant_overlays import matched_tenant_terms

    return tuple(
        (term, domain, canonical)
        for concept, domain, canonical in _LEARNED_SOURCE_CONCEPTS
        for term in matched_tenant_terms(selection, concept)
    )


def _direct_learned_read(
    span: str,
    terms: tuple[tuple[str, str, str], ...],
    *,
    temporal: bool = False,
) -> SourceReadObservation | None:
    """Match only complete explicit read/object relations.

    Bounded tails map to the existing email sender/time and calendar date
    compiler inputs; unrepresented scope does not become a broader read.
    """
    matches = []
    verbs = r"read|inspect|check|review|list|show|retrieve|fetch"
    if temporal:
        verbs += r"|reading|inspecting|checking|reviewing|listing|retrieving|fetching"
    for term, domain, canonical in terms:
        match = re.fullmatch(
            r"\s*(?:please\s+)?(?P<verb>" + verbs + r")\s+"
            r"(?:(?:the|my|our)\s+)?(?P<term>" + re.escape(term) + r")(?P<tail>.*)",
            span,
            re.I,
        )
        if not match:
            continue
        tail = match.group("tail")
        tail_ok = not tail.strip()
        if domain == "calendar":
            tail_ok = tail_ok or bool(re.fullmatch(r"\s+on\s+20\d{2}-\d{2}-\d{2}", tail, re.I))
        if domain == "mail":
            tail_ok = tail_ok or bool(
                re.fullmatch(
                    r"\s+(?:from\s+[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"
                    r"(?:\s+(?:last|past)\s+(?:week|month))?|(?:last|past)\s+(?:week|month)|today)",
                    tail,
                    re.I,
                )
            )
        if not tail_ok:
            continue
        # No substitution of raw instruction or source evidence. Canonical
        # span is just a reciprocal representation of this validated relation.
        a, b = match.span("term")
        matches.append(
            SourceReadObservation(domain, match.group("verb").lower(), span, span[:a] + canonical + span[b:], term)
        )
    return matches[0] if len(matches) == 1 else None


def source_read_observations(
    text: str,
    *,
    learned_terms: tuple[tuple[str, str, str], ...] = (),
) -> tuple[SourceReadObservation, ...]:
    """Observe a read verb and a single source in a bounded operation span.

    Coordinated explicit read verbs separate independent operations. Questions
    about actual stored replies/events/records are observations; definitions
    of source concepts are not. No source is inferred across spans.
    """
    observations: list[SourceReadObservation] = []
    for clause in operational_positive_spans(text):
        for span in _OPERATION_JOIN.split(clause):
            domains = [name for name, pattern in _READ_SOURCE_DOMAINS if pattern.search(span)]
            # The additional path uses the same positive operation spans and
            # keeps query literals, conditions and unrelated operations out.
            if learned_terms and not domains and not conditional_observations(text) and not quoted_spans(text):
                learned = _direct_learned_read(span, learned_terms)
                if learned and not _WRITE.search(span) and not _SEND.search(span):
                    observations.append(learned)
                    continue
            if len(domains) != 1 or _WRITE.search(span) or _SEND.search(span):
                continue
            verb = _READ_OPERATION.search(span)
            if domains[0] == "profile" and verb:
                # The existing profile action retrieves a general profile.
                # A named object inside the profile is not that general read.
                source = next(pattern for name, pattern in _READ_SOURCE_DOMAINS if name == "profile")
                match = source.search(span, verb.end())
                if match is None or not re.fullmatch(
                    r"\s*(?:(?:the|my|our|your)\s+|[A-Za-z0-9_-]+['\u2019]s\s+)*(?:(?:existing|current|stored)\s+)*",
                    span[verb.end() : match.start()],
                    re.I,
                ):
                    continue
            question = re.match(
                r"^\s*(?:what|which)\b[^.!?]{0,160}\b(?:replies|messages|events|appointments|records|commitments)\b",
                span,
                re.I,
            )
            if verb or question:
                observations.append(
                    SourceReadObservation(domains[0], verb.group().lower() if verb else "question", span)
                )
    # A relational operation can require source observations from either
    # operand. Reuse the existing source vocabulary rather than growing a
    # separate collection of full-sentence finance/profile patterns.
    for relation in comparison_observations(text):
        for operand in (
            relation.left,
            relation.right,
            *relation.additional,
            *((relation.metric,) if relation.metric else ()),
        ):
            domains = [name for name, pattern in _READ_SOURCE_DOMAINS if pattern.search(operand)]
            if len(domains) == 1:
                observation = SourceReadObservation(domains[0], "compare", operand)
                if observation not in observations:
                    observations.append(observation)
    return tuple(observations)


@dataclass(frozen=True, slots=True)
class ConditionalObservation:
    """Explicit condition and branch text, not an executable branch graph."""

    connective: str
    condition: str
    consequent: str
    alternative: str | None = None
    parent: str | None = None
    parent_branch: str | None = None


_CONDITIONAL_LEAD = re.compile(
    r"(?:^|(?<=[.;!?]))\s*(?P<connective>only if|if|unless|when|provided that)\s+(?P<condition>[^,;.!?]+?)(?:,\s*(?:then\s+)?|\s+then\s+)(?P<consequent>[^;.!?]+)(?:;\s*otherwise\s+(?P<alternative>[^;.!?]+))?",
    re.I,
)
_CONDITIONAL_TRAIL = re.compile(
    r"(?:^|(?<=[.;!?]))\s*(?P<consequent>[^;.!?]+?)\s+(?P<connective>only if|if|unless|provided that)\s+(?P<condition>[^;.!?]+)(?:;\s*otherwise\s+(?P<alternative>[^;.!?]+))?",
    re.I,
)


def _conditional_matches(text: str) -> tuple[tuple[re.Match[str], ConditionalObservation], ...]:
    """Parse bounded leading/trailing forms into the same relation representation.

    Match offsets keep identical repeated clauses independent. Negated and
    metalinguistic directives remain in the original text and are not branches.
    """
    candidates = sorted(
        (*_CONDITIONAL_LEAD.finditer(text), *_CONDITIONAL_TRAIL.finditer(text)),
        key=lambda match: (match.start(), -match.end()),
    )
    rows: list[tuple[re.Match[str], ConditionalObservation]] = []
    end = -1
    for match in candidates:
        if match.start() < end or _REFERENCE_DIRECTIVE.search(match.group(0)):
            continue
        data = match.groupdict()
        connective = data["connective"].lower()
        condition = data["condition"].strip()
        consequent = data["consequent"].strip()
        alternative = data.get("alternative")
        if re.fullmatch(r"(?:i|you)\s+approve", condition, re.I) and re.match(r"send\b", consequent, re.I):
            continue
        rows.append(
            (
                match,
                ConditionalObservation(connective, condition, consequent, alternative.strip() if alternative else None),
            )
        )
        end = match.end()
    return tuple(rows)


@dataclass(frozen=True, slots=True)
class ConditionalOccurrence:
    observation: ConditionalObservation
    start: int
    end: int
    consequent: tuple[int, int]
    alternative: tuple[int, int] | None


def _conditional_occurrences(text: str) -> tuple[ConditionalOccurrence, ...]:
    rows: list[ConditionalOccurrence] = []
    masked = directive_text(text)

    def visit(start: int, end: int, parent: str | None = None, branch: str | None = None, depth: int = 0) -> None:
        if depth > 64:
            raise ValueError("Conditional nesting exceeds the experimental observation budget")
        for match, relation in _conditional_matches(masked[start:end]):

            def exact_span(field: str, occurrence: re.Match[str] = match) -> tuple[int, int] | None:
                left, right = occurrence.span(field)
                if left < 0:
                    return None
                left += start
                right += start
                while left < right and text[left].isspace():
                    left += 1
                while right > left and text[right - 1].isspace():
                    right -= 1
                return left, right

            condition = exact_span("condition")
            consequent = exact_span("consequent")
            alternative = exact_span("alternative") if "alternative" in match.groupdict() else None
            if condition is None or consequent is None:
                continue
            index = str(len(rows))
            observation = ConditionalObservation(
                relation.connective,
                text[slice(*condition)],
                text[slice(*consequent)],
                text[slice(*alternative)] if alternative else None,
                parent,
                branch,
            )
            rows.append(
                ConditionalOccurrence(observation, start + match.start(), start + match.end(), consequent, alternative)
            )
            visit(*consequent, index, None, depth + 1)
            if alternative:
                visit(*alternative, index, "alternative", depth + 1)

    visit(0, len(text))
    return tuple(rows)


def conditional_observations(text: str) -> tuple[ConditionalObservation, ...]:
    """Retain condition/branch source values from the shared occurrence tree."""
    return tuple(row.observation for row in _conditional_occurrences(text))


@dataclass(frozen=True, slots=True)
class ComparisonObservation:
    """Two explicit operands of a requested comparison, not a calculated result."""

    left: str
    right: str
    additional: tuple[str, ...] = ()
    metric: str | None = None


_COMPARISON_FORMS = (
    re.compile(r"^\s*(?:please\s+)?(?:compare|contrast)\s+(.+?)\s+(?:with|against|to)\s+(.+?)\s*$", re.I),
    re.compile(r"^\s*(?:what\s+is\s+the\s+)?difference\s+between\s+(.+?)\s+and\s+(.+?)\s*$", re.I),
)


_COMPARISON_SHARED_METRIC = re.compile(
    r"^\s*(?:please\s+)?(?:compare|contrast)\s+(.+?)\s+(?:across|for)\s+(.+?)\s*$", re.I
)


def _comparison_operands(text: str) -> tuple[str, ...]:
    return tuple(
        item.strip(" ,")
        for item in re.split(r"\s+(?:and|versus|vs[.]?)\s+|,\s*(?:and\s+)?", text, flags=re.I)
        if item.strip(" ,")
    )


def comparison_observations(text: str) -> tuple[ComparisonObservation, ...]:
    """Reuse the affirmative operation spans for comparison operand evidence."""
    rows: list[ComparisonObservation] = []
    for span in operational_positive_spans(text):
        shared = _COMPARISON_SHARED_METRIC.fullmatch(span)
        if shared:
            metric, raw_operands = shared.groups()
            parts = _comparison_operands(raw_operands)
            if len(parts) >= 2 and any(pattern.search(metric) for _, pattern in _READ_SOURCE_DOMAINS):
                rows.append(ComparisonObservation(parts[0], parts[1], parts[2:], metric.strip()))
                continue
        match = next((hit for form in _COMPARISON_FORMS if (hit := form.match(span))), None)
        if match:
            left, right = (item.strip(" ,") for item in match.groups())
            # A conjunction inside a noun phrase is not necessarily an operand
            # boundary. Split only when each complete item names a source/metric.
            parts = _comparison_operands(right)
            if len(parts) > 1 and all(
                any(pattern.search(item) for _, pattern in _READ_SOURCE_DOMAINS) for item in parts
            ):
                rows.append(ComparisonObservation(left, parts[0], parts[1:]))
            else:
                rows.append(ComparisonObservation(left, right))
    return tuple(rows)


@dataclass(frozen=True, slots=True)
class TemporalObservation:
    connective: str
    before: str
    after: str
    before_source: str
    after_source: str
    start: int
    end: int
    conditional_parent: str | None = None
    parent_branch: str | None = None
    before_offsets: tuple[int, int] | None = None
    after_offsets: tuple[int, int] | None = None


_TEMPORAL_LEAD = re.compile(r"^\s*(after|before)\s+([^,;.!?]+),\s*([^;.!?]+)$", re.I)
_TEMPORAL_TRAIL = re.compile(r"^\s*([^;.!?]+?)\s+(after|before)\s+([^;.!?]+)$", re.I)
_TEMPORAL_VERB = re.compile(
    r"^\s*(?:please\s+)?(?:read(?:ing)?|check(?:ing)?|inspect(?:ing)?|review(?:ing)?|list(?:ing)?|query(?:ing)?|retriev(?:e|ing)|fetch(?:ing)?)\b",
    re.I,
)


def explicit_ordering_scope(text: str) -> bool:
    """Observe existing order syntax independently of endpoint resolution."""
    masked = directive_text(text)
    return bool(
        _GRAMMATICAL_SEPARATOR.search(masked)
        or any(
            _TEMPORAL_LEAD.fullmatch(part) or _TEMPORAL_TRAIL.fullmatch(part) for part in _CLAUSE_BOUNDARY.split(masked)
        )
    )


def unresolved_read_order_scope(text: str) -> bool:
    """Two explicit read operations with unresolved order syntax are material."""
    view = directive_text(text)
    verbs = re.findall(
        r"\b(?:read(?:ing)?|inspect(?:ing)?|check(?:ing)?|review(?:ing)?|list(?:ing)?|query(?:ing)?|retriev(?:e|ing)|fetch(?:ing)?)\b",
        view,
        re.I,
    )
    return len(verbs) >= 2 and explicit_ordering_scope(text)


def ordered_learned_read(
    span: str,
    learned_terms: tuple[tuple[str, str, str], ...],
) -> SourceReadObservation | None:
    """Use the same bounded, grounded read relation at an exact event endpoint."""
    if (
        not learned_terms
        or quoted_spans(span)
        or any(pattern.search(span) for _, pattern in _READ_SOURCE_DOMAINS)
        or constituent_roles(span).role in {"assertion", "status_question"}
        or _NEGATION.search(span)
        or _WRITE.search(span)
        or _SEND.search(span)
    ):
        return None
    return _direct_learned_read(span, learned_terms, temporal=True)


def canonical_ordered_read_span(span: str, learned_terms: tuple[tuple[str, str, str], ...]) -> str:
    """Canonical input view; preserve all source-local scope beyond the alias."""
    read = ordered_learned_read(span, learned_terms)
    return read.canonical_span if read and read.canonical_span is not None else span


def _ordered_read_source(
    span: str,
    *,
    incomplete: bool = True,
    scoped_endpoints: bool = True,
    learned_terms: tuple[tuple[str, str, str], ...] = (),
) -> str | None:
    if scoped_endpoints and constituent_roles(span).role in {"assertion", "status_question"}:
        return None
    original = span
    span = directive_text(span, incomplete=incomplete)
    if not _TEMPORAL_VERB.match(span) or _NEGATION.search(span) or _WRITE.search(span) or _SEND.search(span):
        return None
    domains = [name for name, pattern in _READ_SOURCE_DOMAINS if pattern.search(span)]
    if len(domains) == 1:
        return domains[0]
    learned = ordered_learned_read(original, learned_terms) if not domains else None
    return learned.source if learned else None


def _flat_temporal_observations(
    text: str, *, extended: bool, scoped_endpoints: bool = True, learned_terms: tuple[tuple[str, str, str], ...] = ()
) -> tuple[TemporalObservation, ...]:
    """Use masked delimiters to find exact source spans, not rewritten text.

    Quoted literals participate in query data but cannot introduce an ordering
    connective or an independent directive. Offsets refer to normalized text.
    """
    masked = directive_text(text, incomplete=extended)
    rows: list[TemporalObservation] = []
    start = 0
    ranges: list[tuple[int, int]] = []
    for boundary in _CLAUSE_BOUNDARY.finditer(masked):
        ranges.append((start, boundary.start()))
        start = boundary.end()
    ranges.append((start, len(text)))
    for start, end in ranges:
        clause = masked[start:end]
        lead = _TEMPORAL_LEAD.fullmatch(clause)
        trail = _TEMPORAL_TRAIL.fullmatch(clause) if not lead else None
        if lead:
            match = lead
            connective = match.group(1).lower()
            dependent_group, main_group = 2, 3
        elif trail:
            match = trail
            connective = match.group(2).lower()
            dependent_group, main_group = 3, 1
        else:
            continue

        def exact(group: int, occurrence: re.Match[str] = match, offset: int = start) -> str:
            left, right = occurrence.span(group)
            return text[offset + left : offset + right].strip()

        dependent, main = exact(dependent_group), exact(main_group)
        before, after = (dependent, main) if connective == "after" else (main, dependent)
        before_source, after_source = (
            _ordered_read_source(
                before, incomplete=extended, scoped_endpoints=scoped_endpoints, learned_terms=learned_terms
            ),
            _ordered_read_source(
                after, incomplete=extended, scoped_endpoints=scoped_endpoints, learned_terms=learned_terms
            ),
        )
        if before_source and after_source:
            rows.append(TemporalObservation(connective, before, after, before_source, after_source, start, end))
    if extended:
        # Adjacent operations can be ordered by a connective spanning their
        # clause boundary. No cue => no invented temporal dependency.
        nonempty = [(left, right) for left, right in ranges if masked[left:right].strip(" ,.;!?")]
        for (left, middle), (right, end) in pairwise(nonempty):
            if any(row.start < end and row.end > left for row in rows):
                continue
            cue = re.match(r"\s*(?P<word>subsequently|afterwards?|next|then)\b[, ]*", masked[right:end], re.I)
            cue_word = cue.group("word").lower() if cue else None
            gap = masked[middle:right]
            if cue_word is None:
                separator = re.fullmatch(r"[\s,.;!?]*(then)[\s,.;!?]*", gap, re.I)
                cue_word = separator.group(1).lower() if separator else None
            if cue_word is None:
                continue
            before = text[left:middle].strip(" ,.;!?")
            after = text[right + (cue.end() if cue else 0) : end].strip(" ,.;!?")
            before_source, after_source = (
                _ordered_read_source(before, scoped_endpoints=scoped_endpoints, learned_terms=learned_terms),
                _ordered_read_source(after, scoped_endpoints=scoped_endpoints, learned_terms=learned_terms),
            )
            if before_source and after_source:
                rows.append(TemporalObservation(cue_word, before, after, before_source, after_source, left, end))
    return tuple(sorted(rows, key=lambda row: row.start))


def _legacy_temporal_observations(
    text: str,
    *,
    extended: bool = True,
    scoped_endpoints: bool = True,
    learned_terms: tuple[tuple[str, str, str], ...] = (),
) -> tuple[TemporalObservation, ...]:
    if not extended:
        return _flat_temporal_observations(
            text, extended=False, scoped_endpoints=scoped_endpoints, learned_terms=learned_terms
        )
    occurrences = _conditional_occurrences(text)
    result: list[TemporalObservation] = []

    def walk(start: int, end: int, parent: str | None = None, branch: str | None = None) -> None:
        def collect(left: int, right: int) -> None:
            for row in _flat_temporal_observations(
                text[left:right], extended=True, scoped_endpoints=scoped_endpoints, learned_terms=learned_terms
            ):
                result.append(
                    replace(
                        row, start=row.start + left, end=row.end + left, conditional_parent=parent, parent_branch=branch
                    )
                )

        cursor = start
        for index, child in enumerate(occurrences):
            if child.observation.parent != parent or child.observation.parent_branch != branch:
                continue
            collect(cursor, child.start)
            walk(*child.consequent, str(index), None)
            if child.alternative:
                walk(*child.alternative, str(index), "alternative")
            cursor = child.end
        collect(cursor, end)

    walk(0, len(text))
    return tuple(sorted(result, key=lambda row: row.start))


def temporal_evidence_values(
    text: str,
    *,
    extended: bool = True,
    identities: bool = True,
    ordinal_bindable: bool = True,
    grammatical: bool = True,
    constituents: bool = True,
    scoped_endpoints: bool = True,
    learned_terms: tuple[tuple[str, str, str], ...] = (),
) -> dict[str, tuple[str, str | None]]:
    """Canonical provenance projection shared by producer and validation.

    This is not a second interpreter. Source IDs, exact values and offsets
    derive from the same lexical relation owner.
    """
    values: dict[str, tuple[str, str | None]] = {}
    for index, relation in enumerate(
        temporal_observations(
            text,
            extended=extended,
            identities=identities,
            grammatical=grammatical,
            constituents=constituents,
            scoped_endpoints=scoped_endpoints,
            learned_terms=learned_terms,
        )
    ):
        for field, value in (
            ("connective", relation.connective),
            ("before", relation.before),
            ("after", relation.after),
            ("before_source", relation.before_source),
            ("after_source", relation.after_source),
        ):
            explicit = field in {"connective", "before", "after"}
            values[f"temporal_relations.{index}.{field}"] = (value[:1000], value[:1000] if explicit else None)
        # Source span is complete even when display evidence is bounded.
        values[f"temporal_span.{index}.start"] = (str(relation.start), None)
        values[f"temporal_span.{index}.end"] = (str(relation.end), None)
        outside = text[: relation.start] + text[relation.end :]
        complete = not outside.strip(" \t\r\n.;!?,")
        # An ordinal label is structural syntax, not an omitted work clause.
        # Only an explicitly recognized complete two-event chain may use it.
        if (
            ordinal_bindable
            and identities
            and row_has_complete_ordinal(
                text,
                relation,
                grammatical=grammatical,
                constituents=constituents,
                scoped_endpoints=scoped_endpoints,
                learned_terms=learned_terms,
            )
        ):
            complete = True
        # A long operand can be understood but cannot be bound via a truncated
        # display value. Existing compiler reports that capability boundary.
        bindable = (
            complete and relation.conditional_parent is None and max(len(relation.before), len(relation.after)) <= 1000
        )
        values[f"temporal_span.{index}.bindable"] = ("true" if bindable else "false", None)
        if relation.conditional_parent is not None:
            values[f"temporal_span.{index}.conditional_parent"] = (relation.conditional_parent, None)
            values[f"temporal_span.{index}.parent_branch"] = (relation.parent_branch or "consequent", None)
    return values


# Independent source occurrence identities, not execution node identities.
_SEQUENCE_SEPARATOR = re.compile(r"(?:[,;]\s*|\s+)(then|next|subsequently|afterwards)\b[, ]*", re.I)
_ORDINAL_FIRST = re.compile(r"^\s*first[, ]+", re.I)


def _ordinal_sequence(
    text: str,
    *,
    grammatical: bool = True,
    constituents: bool = True,
    scoped_endpoints: bool = True,
    learned_terms: tuple[tuple[str, str, str], ...] = (),
) -> tuple[TemporalObservation, ...]:
    """Recognize a complete ordered read sequence; preserve exact source offsets.

    Elliptical operands inherit only the read operation from their immediate
    predecessor, and only with a unique named source. No implicit write/send.
    Conditional or unrelated clauses remain with the prior scoped owner.
    """
    masked = directive_text(text)
    if conditional_observations(text) or reference_language_spans(text):
        return ()
    separators = list((_GRAMMATICAL_SEPARATOR if grammatical else _SEQUENCE_SEPARATOR).finditer(masked))
    if not separators:
        return ()
    bounds = [(0, separators[0].start())] + [
        (m.end(), separators[i + 1].start() if i + 1 < len(separators) else len(text)) for i, m in enumerate(separators)
    ]
    events: list[tuple[str, str, int, int]] = []
    for index, (left, right) in enumerate(bounds):
        while left < right and text[left].isspace():
            left += 1
        while right > left and text[right - 1] in " \t\r\n.;!?":
            right -= 1
        first = _ORDINAL_FIRST.match(masked[left:right]) if index == 0 else None
        if first:
            left += first.end()
        span = text[left:right]
        view = directive_text(span)
        if (
            re.search(r"[;.!?]\s+", view)
            or _QUANTITY_AWARE_NEGATION.search(view)
            or _WRITE.search(view)
            or _SEND.search(view)
        ):
            return ()
        source = _ordered_read_source(span, scoped_endpoints=scoped_endpoints, learned_terms=learned_terms)
        if source is None and index and not _READ_OPERATION.search(view):
            domains = [name for name, pattern in _READ_SOURCE_DOMAINS if pattern.search(view)]
            if len(domains) == 1 and (
                nominal_read_operand(view, constituents=constituents)
                if grammatical
                else re.match(r"^\s*(?:the |my |your )?[a-z]", view, re.I)
            ):
                source = domains[0]
        if source is None:
            return ()
        events.append((source, span, left, right))
    return tuple(
        TemporalObservation(
            m.group(1).lower(),
            a[1],
            b[1],
            a[0],
            b[0],
            a[2],
            b[3],
            before_offsets=(a[2], a[3]),
            after_offsets=(b[2], b[3]),
        )
        for m, a, b in zip(separators, events, events[1:], strict=False)
    )


def temporal_observations(
    text: str,
    *,
    extended: bool = True,
    identities: bool = True,
    grammatical: bool = True,
    constituents: bool = True,
    scoped_endpoints: bool = True,
    learned_terms: tuple[tuple[str, str, str], ...] = (),
) -> tuple[TemporalObservation, ...]:
    if learned_terms and (conditional_observations(text) or quoted_spans(text) or reference_language_spans(text)):
        learned_terms = ()
    if extended and identities:
        chain = _ordinal_sequence(
            text,
            grammatical=grammatical,
            constituents=constituents,
            scoped_endpoints=scoped_endpoints,
            learned_terms=learned_terms,
        )
        if chain:
            return chain
    return _legacy_temporal_observations(
        text, extended=extended, scoped_endpoints=scoped_endpoints, learned_terms=learned_terms
    )


def event_graph_evidence(
    text: str,
    *,
    grammatical: bool = True,
    constituents: bool = True,
    scoped_endpoints: bool = True,
    learned_terms: tuple[tuple[str, str, str], ...] = (),
) -> dict[str, tuple[str, str | None]]:
    """Serialize only grounded event/edge observations in the existing evidence contract."""
    values: dict[str, tuple[str, str | None]] = {}
    for index, row in enumerate(
        temporal_observations(
            text,
            grammatical=grammatical,
            constituents=constituents,
            scoped_endpoints=scoped_endpoints,
            learned_terms=learned_terms,
        )
    ):
        endpoints = []
        for span, source, offsets in (
            (row.before, row.before_source, row.before_offsets),
            (row.after, row.after_source, row.after_offsets),
        ):
            if offsets is None:
                matches = [m.start() + row.start for m in re.finditer(re.escape(span), text[row.start : row.end])]
                if len(matches) != 1:
                    break
                offsets = (matches[0], matches[0] + len(span))
            a, b = offsets
            if text[a:b] != span:
                raise ValueError("event source offset mismatch")
            key = f"e{a}_{b}"
            endpoints.append(key)
            values[f"semantic_events.{key}.source"] = (source, None)
            values[f"semantic_events.{key}.span"] = (span[:1000], span[:1000])
        if len(endpoints) == 2:
            values[f"semantic_edges.{index}.before"] = (endpoints[0], None)
            values[f"semantic_edges.{index}.after"] = (endpoints[1], None)
            if row.conditional_parent is not None:
                values[f"semantic_edges.{index}.condition"] = (row.conditional_parent, None)
                values[f"semantic_edges.{index}.branch"] = (row.parent_branch or "consequent", None)
    return values


def learned_temporal_observations(
    rows: tuple[TemporalObservation, ...],
    learned_terms: tuple[tuple[str, str, str], ...],
) -> tuple[SourceReadObservation, ...]:
    """Observe learned endpoint reads once per exact relation span/domain."""
    observations = []
    for row in rows:
        for span, domain in ((row.before, row.before_source), (row.after, row.after_source)):
            read = ordered_learned_read(span, learned_terms)
            if read and read.source == domain and read not in observations:
                observations.append(read)
    return tuple(observations)


def temporal_source_overrides(text: str, selection: SemanticSelection) -> tuple[TenantSemanticOverride, ...]:
    """Capture the original selected source-relationship records actually used."""
    from backend.services.mission_composition.semantic_lattice.definitions import normalize_concept_text

    terms = learned_source_terms(selection)
    used = {
        r.learned_term for r in learned_temporal_observations(temporal_observations(text, learned_terms=terms), terms)
    }
    return tuple(
        item
        for item in selection.tenant_overrides
        if any(normalize_concept_text(alias) in used for alias in item.aliases)
    )


def resolved_temporal_source_terms(
    raw_instruction: str,
    normalized_instruction: str,
    overrides: tuple[TenantSemanticOverride, ...],
) -> tuple[tuple[str, str, str], ...]:
    """Reconstruct and check the recorded semantic input before consuming edges.

    This verifies internal provenance consistency, not the authenticity of a
    client-supplied profile. The composition producer obtains the actual
    approved terminology at its existing profile-read boundary.
    """
    if not overrides:
        return ()
    from backend.services.mission_composition.semantic_lattice.resolver import build_semantic_selection

    selection = build_semantic_selection(
        instruction=raw_instruction,
        requested_outcomes=(),
        selected_job_keys=(),
        tenant_overrides=overrides,
        validate_job_bindings=False,
    )
    if selection.conflicts or temporal_source_overrides(normalized_instruction, selection) != overrides:
        raise ValueError("temporal source records must match grounded event endpoints")
    return learned_source_terms(selection)


_EVALUATION_DIRECTIVE = re.compile(r"\b(?:assess|evaluate|analy[sz]e|measure)\b[^.!?]{0,80}", re.I)


def _evaluation_object_pattern(term: str, *, include_audit: bool = False) -> str:
    """Shared verb/object relation for both polarities."""
    verbs = r"assess|evaluate|analy[sz]e|measure"
    if include_audit:
        verbs += "|audit"
    return (
        rf"(?:{verbs})\s+"
        r"(?:(?:the|their|its|our|my|your)\s+)?" + re.escape(term) + r"(?![a-z0-9])"
    )


def affirmative_evaluation_terms(
    text: str, terms: tuple[str, ...], *, complete: bool = False, include_audit: bool = False
) -> tuple[str, ...]:
    """Ground semantic terms in one affirmative operation, not a global mention.

    Terms originate in the existing lattice, including approved private aliases.
    Return only terms actually evaluated in a positive nonliteral span.
    """
    result = []
    # A provider-specific audit mapping is intentionally restricted to explicit
    # nonconditional directives. Quoted, questioned and scoped audit language
    # cannot become unconditional qualification.
    allow_audit = include_audit and not (conditional_observations(text) or quoted_spans(text) or "?" in text)
    for span in operational_positive_spans(text):
        for term in terms:
            operation = _evaluation_object_pattern(term, include_audit=allow_audit)
            if complete:
                # Canonical replay requires the complete source clause.
                matched = re.fullmatch(r"\s*(?:please\s+)?" + operation + r"\s*", text, re.I)
            else:
                # A coordinated evaluation remains an independently requested
                # operation even when discovery precedes it in the same span.
                # Require a grammatical coordination boundary so explanatory
                # mentions cannot silently become qualification work.
                boundary = r"(?:^|[,;]\s*(?:and\s+)?|\band\s+|\bthen\s+)"
                matched = re.search(
                    boundary
                    + r"(?:please\s+)?"
                    + operation
                    + r"(?=\s*(?:$|[.,;!?]|of\b|for\b|against\b|based\b|using\b))",
                    span,
                    re.I,
                )
            if term and matched and term not in result:
                result.append(term)
    return tuple(result)


def row_has_complete_ordinal(
    text: str,
    relation: TemporalObservation,
    *,
    grammatical: bool = True,
    constituents: bool = True,
    scoped_endpoints: bool = True,
    learned_terms: tuple[tuple[str, str, str], ...] = (),
) -> bool:
    rows = _ordinal_sequence(
        text,
        grammatical=grammatical,
        constituents=constituents,
        scoped_endpoints=scoped_endpoints,
        learned_terms=learned_terms,
    )
    return (
        len(rows) == 1
        and rows[0] == relation
        and relation.before_offsets is not None
        and relation.after_offsets is not None
    )


# Read ellipsis is a nominal complement, not an arbitrary source mention.
_GRAMMATICAL_SEPARATOR = re.compile(r"(?:[,;.!?]\s*|\s+)(then|next|subsequently|afterwards|finally)\b[, ]*", re.I)
_DETERMINER = re.compile(r"^\s*(?:(?:the|my|your|our|a|an)\s+)?", re.I)
_FINITE_PREDICATE = re.compile(
    r"^\s+(?:is|are|was|were|has|have|had|will|would|can|cannot|could|should|must|does|did|contains?|includes?|remains?|seems?|appears?|looks?|works?|failed|fails|shows?|says?)\b",
    re.I,
)


def nominal_read_operand(text: str, *, constituents: bool = True) -> bool:
    """Only a complete source noun phrase can inherit a preceding read."""
    if constituents:
        return _constituent_roles38(text).role == "nominal"
    noun = _DETERMINER.sub("", text.strip(), count=1)
    return any(pattern.fullmatch(noun) for _, pattern in _READ_SOURCE_DOMAINS)


def _legacy_source_assertion(text: str) -> bool:
    """Recognize a bounded source-subject / finite predicate assertion.

    This observation is not a general parser, policy, or runtime permission.
    Preserve questions and directive predicates for existing consumers.
    """
    view = directive_text(text).strip()
    view = re.sub(r"^(?:first|then|next|finally|subsequently|afterwards)\b[, ]*", "", view, flags=re.I)
    if _CONSEQUENCE_BOUNDARY.search(view):
        return False  # a separate affirmative operation follows
    if _COMPLETED_SELF_REPORT.match(view):
        return True
    view = _DETERMINER.sub("", view, count=1)
    for _, pattern in _READ_SOURCE_DOMAINS:
        subject = pattern.match(view)
        if subject is not None and _FINITE_PREDICATE.match(view[subject.end() :]):
            return not text.rstrip().endswith("?")
    return False


# Discourse relation separates a reported fact from a consequent directive.
_CONSEQUENCE_BOUNDARY = re.compile(
    r"(?:,\s*|\s+)so\s+(?=(?:please\s+)?(?:read|check|inspect|review|list|query|retrieve|fetch|find|research|compare|show)\b)",
    re.I,
)
_COMPLETED_SELF_REPORT = re.compile(
    r"^\s*(?:I|we)\s+(?:(?:have|had)\s+already\s+|already\s+)(?:read|checked|inspected|reviewed|listed|queried|retrieved|fetched)\b",
    re.I,
)


@dataclass(frozen=True, slots=True)
class ConstituentObservation:
    """Bounded clause role and argument observation; not an action or permission."""

    role: Literal["assertion", "status_question", "nominal", "other"]
    subject: str | None = None
    predicate: str | None = None
    complement: str | None = None
    source: str | None = None


# Constituents are composed from existing domain vocabulary and independent
# grammatical categories. Do not classify an arbitrary source mention as a verb.
_SUBJECT_EXTENSION = re.compile(
    r"(?:\s+(?:service|integration|account|connection|connector|access|sync|authentication|configuration|credentials|token|subscription|status|provider|system|server|API|feed|interface))*(?=\s|$)",
    re.I,
)
_AUXILIARY_STATUS = re.compile(r"(?:is|are|was|were|has|have|had|will|would|can|could|does|did)\b", re.I)
_STATE_PREDICATE = re.compile(
    r"(?:is|are|was|were|has|have|had|will|would|can|cannot|could|should|must|does|did|contains?|includes?|remains?|seems?|appears?|looks?|works?|failed|fails|shows?|says?|stopped|expired|disconnected|crashed|broke|went)\b",
    re.I,
)
_STATUS_COMPLEMENT = re.compile(
    r"(?:not\s+)?(?:connected|disconnected|configured|enabled|disabled|available|unavailable|accessible|inaccessible|working|operational|online|offline|active|inactive|authorized|authenticated|expired|broken|healthy|ready|up|down)\b",
    re.I,
)
_REPORT_SUBJECT = re.compile(
    r"^(?:I|we)\s+(?:(?:have|had|already|just|previously)\s+)*(?:read|checked|inspected|reviewed|listed|queried|retrieved|fetched|searched|looked\s+up)\b",
    re.I,
)
_EMBEDDED_QUESTION = re.compile(
    r"^(?:(?:please\s+)?(?:check|verify|determine|confirm|tell\s+me|find\s+out)\s+)(?:whether|if)\s+", re.I
)
_NOMINAL_MODIFIER = re.compile(
    r"(?:\s+(?:(?:for|on|during|from|through|between|about|regarding)\b[^;.!?]*|(?:today|tomorrow|yesterday|tonight|this\s+week|next\s+week|last\s+week)(?:\s*)?))?\s*$",
    re.I,
)


def _source_subject(view: str) -> tuple[str, str, str] | None:
    noun = _DETERMINER.sub("", view.strip(), count=1)
    for name, pattern in _READ_SOURCE_DOMAINS:
        match = pattern.match(noun)
        if match is None:
            continue
        extension = _SUBJECT_EXTENSION.match(noun, match.end())
        end = extension.end() if extension else match.end()
        return name, noun[:end], noun[end:].strip()
    return None


def _constituent_roles38(text: str) -> ConstituentObservation:
    """Distinguish source subject, proposition complement and nominal operand.

    This scoped grammar uses a typed observation shared by existing consumers.
    It deliberately does not claim a general English syntactic parse.
    """
    view = directive_text(text).strip()
    view = re.sub(r"^(?:first|then|next|finally|subsequently|afterwards)\b[, ]*", "", view, flags=re.I)
    if _CONSEQUENCE_BOUNDARY.search(view):
        return ConstituentObservation("other")
    if report := _REPORT_SUBJECT.match(view):
        return ConstituentObservation(
            "assertion", report.group().split()[0], report.group(), view[report.end() :].strip()
        )
    embedded = _EMBEDDED_QUESTION.match(view)
    inverted = _AUXILIARY_STATUS.match(view) if text.rstrip().endswith("?") else None
    if (marker := embedded or inverted) is not None:
        subject = _source_subject(view[marker.end() :])
        if subject:
            name, noun, tail = subject
            predicate = _STATE_PREDICATE.match(tail) if embedded else None
            complement = tail[predicate.end() :].strip() if predicate else tail
            if _STATUS_COMPLEMENT.match(complement):
                return ConstituentObservation(
                    "status_question",
                    noun,
                    predicate.group() if predicate else marker.group().strip(),
                    complement,
                    name,
                )
    subject = _source_subject(view)
    if subject:
        name, noun, tail = subject
        finite = _STATE_PREDICATE.match(tail)
        if finite and not text.rstrip().endswith("?"):
            return ConstituentObservation("assertion", noun, finite.group(), tail[finite.end() :].strip(), name)
        # Ellipsis requires the source head itself, not a service/status noun.
        bare = _DETERMINER.sub("", view, count=1)
        head = next((pattern.match(bare) for source, pattern in _READ_SOURCE_DOMAINS if source == name), None)
        if head and head.group() == noun and _NOMINAL_MODIFIER.fullmatch(bare[head.end() :]):
            return ConstituentObservation("nominal", noun, complement=tail or None, source=name)
    if _legacy_source_assertion(text):
        return ConstituentObservation("assertion")
    return ConstituentObservation("other")


def source_assertion(text: str) -> bool:
    return constituent_roles(text).role == "assertion"


# Adjunct placement is independent of grammatical responsibility. Refine
# assertion and status projections without changing the historical nominal rule.
_FRONTED_TIME = re.compile(
    r"^(?:yesterday|today|earlier|previously|last\s+(?:night|week|month)|this\s+morning)\b[, ]+", re.I
)
_STATE_ADJUNCT = re.compile(
    r"^(?:(?:currently|still|already|now|presently|recently|properly|successfully|fully)\s+)+", re.I
)
_EXTENDED_SOURCE_HEAD = re.compile(r"\bsynchroni[sz]ation\b", re.I)
_COMPLEMENT_INSPECTION = re.compile(r"^(?:(?:please\s+)?inspect\s+)(?:whether|if)\s+", re.I)


def constituent_roles(text: str) -> ConstituentObservation:
    """Reconcile adjuncts and extended subject heads with existing role facts."""
    prior = _constituent_roles38(text)
    if prior.role != "other":
        return prior
    view = directive_text(text).strip()
    view = re.sub(r"^(?:first|then|next|finally|subsequently|afterwards)\b[, ]*", "", view, flags=re.I)
    if _CONSEQUENCE_BOUNDARY.search(view):
        return prior
    front = _FRONTED_TIME.match(view)
    if front:
        observed = _constituent_roles38(view[front.end() :])
        if observed.role == "assertion":
            return observed
    # Normalize noun-head synonyms for observation only, not raw evidence.
    view = _EXTENDED_SOURCE_HEAD.sub("sync", view)
    observed = _constituent_roles38(view)
    if observed.role == "assertion":
        return observed
    embedded = _EMBEDDED_QUESTION.match(view) or _COMPLEMENT_INSPECTION.match(view)
    inverted = _AUXILIARY_STATUS.match(view) if text.rstrip().endswith("?") else None
    marker = embedded or inverted
    if marker:
        subject = _source_subject(view[marker.end() :])
        if subject:
            source, noun, tail = subject
            predicate = _STATE_PREDICATE.match(tail) if embedded else None
            complement = tail[predicate.end() :].strip() if predicate else tail
            value = _STATE_ADJUNCT.sub("", complement, count=1)
            if _STATUS_COMPLEMENT.match(value):
                return ConstituentObservation(
                    "status_question",
                    noun,
                    predicate.group() if predicate else marker.group().strip(),
                    complement,
                    source,
                )
    return prior


def terminology_definition(text: str) -> tuple[str, str] | None:
    """Observe a bounded explicit definition, not arbitrary text or a mission.

    Keep the original text in the producer receipt. No fuzzy inference,
    outcome selection or automatic profile application occurs here.
    """
    norm = " ".join(text.strip().split())
    match = re.fullmatch(
        r"(?:in our business,\s+)?(?P<alias>[a-z][a-z0-9-]*(?:\s+[a-z][a-z0-9-]*){0,5})"
        r"\s+(?:means|refers to|is our term for)\s+"
        r"(?P<definition>[a-z][a-z0-9_-]*(?:\s+[a-z][a-z0-9_-]*){0,7})[.]?",
        norm,
        re.I,
    )
    if not match:
        return None
    return match.group("alias").casefold(), match.group("definition").casefold()
