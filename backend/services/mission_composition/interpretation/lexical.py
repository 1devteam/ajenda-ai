"""Structured lexical classification used alongside the deterministic interpreter.

This is an additive bridge away from unbounded regex growth. It classifies
language into bounded verb/source/entity/operation dimensions; it proposes no
outcomes, abilities, credentials, or runtime work.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Literal, get_args

if TYPE_CHECKING:
    from backend.services.mission_composition.interpretation.spelling import SpellingCorrection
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


_EXISTING_FOLLOWUP = re.compile(
    r"(?:please\s+)?(?:(?:draft|prepare|write)\s+follow[- ]up\s+(?:messages?|emails?|drafts?)"
    r"|(?:create|prepare|write)\s+draft\s+follow[- ]ups?)"
    r"\s+for\s+(?:all\s+)?(?:the\s+|my\s+|our\s+)?(?:existing|saved|stored)\s+prospects?(?:\s+only)?",
    re.I,
)
_DRAFT_UNSENT_SUFFIX = re.compile(
    r"\s*,?\s+leaving\s+(?:(?:the|these|those)\s+)?(?:messages?|emails?|drafts?)\s+unsent$", re.I
)


def _bound_unsent_suffix(clause: str) -> re.Match[str] | None:
    """Observe a complete unsent-state constraint bound to an explicit stored draft."""
    match = _DRAFT_UNSENT_SUFFIX.search(clause)
    if match and _EXISTING_FOLLOWUP.fullmatch(clause[: match.start()].strip(" ,")):
        return match
    return None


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
        if not negation:
            negation = _bound_unsent_suffix(clause)
        head = clause[: negation.start()] if negation else clause
        if head.strip(" ,"):
            positive.append(head.strip(" ,"))
        if negation:
            negative.append(clause[negation.start() :].strip(" ,"))
    return positive, negative


def _nominal_or_gerund_exclusions(clause: str) -> tuple[str, frozenset[str]] | None:
    """Observe one complete coordinated restriction in its original wording.

    Both consumers use the same operation list. A partial or scoped list is
    not complete evidence to withdraw an operation globally.
    """
    atoms = {
        "qualify": r"no\s+(?:prospect|lead)\s+qualification",
        "send": r"no\s+(?:outreach|messages?|emails?|replies)|(?:do\s+not|don['\u2019]?t|never)\s+reply",
    }
    span = re.sub(r"^please\s+", "", clause, flags=re.I)
    unsent = _bound_unsent_suffix(span)
    if unsent:
        return unsent.group().strip(" ,"), frozenset({"send"})
    if re.search(r"\bwithout\s+", span, re.I):
        match = re.search(r"\bwithout\s+", span, re.I)
        assert match is not None
        span = span[match.start() :]
        operations = _LIST_JOIN.split(span[match.end() - match.start() :])
        atoms = {
            "qualify": r"qualifying\s+(?:(?:the|these|those)\s+)?(?:prospects?|leads?|companies|them)",
            "send": r"sending\s+(?:any\s+)?(?:messages?|emails?|replies)",
        }
    else:
        operations = _LIST_JOIN.split(span)
        # A trailing separated exclusion can follow a distinct affirmative
        # operation; don't consume unrelated clauses or literal content.
        if not all(any(re.fullmatch(p, op, re.I) for p in atoms.values()) for op in operations):
            endpoint = re.split(r"\s*,\s*(?:and\s+)?", span, flags=re.I)[-1]
            if endpoint == span:
                return None
            span = endpoint
            operations = _LIST_JOIN.split(span)
    observed = set()
    for operation in operations:
        kinds = [kind for kind, grammar in atoms.items() if re.fullmatch(grammar, operation, re.I)]
        if len(kinds) != 1:
            return None
        observed.add(kinds[0])
    return span, frozenset(observed)


def send_exclusion_observations(text: str) -> tuple[str, ...]:
    """Observe complete nominal, reply and gerund exclusions, not assertions."""
    masked = directive_text(text)
    if conditional_observations(text):
        return ()
    start = 0
    observations = []
    for left, right, sep in [
        *((m.start(), m.end(), m.group()) for m in _CLAUSE_BOUNDARY.finditer(masked)),
        (len(masked), len(masked), ""),
    ]:
        span = text[start:left].strip(" ,")
        if "?" not in sep and span == masked[start:left].strip(" ,"):
            observed = _nominal_or_gerund_exclusions(span)
            if observed and "send" in observed[1]:
                observations.append(observed[0])
        start = right
    return tuple(observations)


def positive_clause_text(text: str) -> str:
    """Keep separators between positive spans so patterns cannot cross clauses."""
    return ". ".join(partition_clause_polarity(text)[0])


_QUALIFICATION_PROHIBITION = re.compile(
    r"(?:please\s+)?(?:do\s+not|don['\u2019]?t|never)\s+(?:qualify|score|rank|rate|grade)"
    r"\s+(?:(?:the|these|those)\s+)?(?:them|prospects?|leads?|companies|competitors?|accounts?|records?)",
    re.I,
)


_NEGATIVE_LIST_PREFIX = re.compile(r"^(?:please\s+)?(?:do\s+not|don['\u2019]?t|never)\s+", re.I)
_LIST_JOIN = re.compile(r"\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+", re.I)
_RELATED_OPERATION = re.compile(
    r"(?:(?:save|write|store|add)\s+(?:records?|contacts?|leads?|prospects?|companies)\s+"
    r"(?:in|to|into)\s+(?:the\s+)?(?:internal\s+)?crm|"
    r"send\s+(?:messages?|emails?)|contact\s+(?:anyone|them|prospects?|leads?))",
    re.I,
)


def uncertain_negative_operations(text: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Observe likely misspelled operation heads in explicit prohibitions.

    The shared polarity grammar owns the clause boundary. Approximate lexical
    matches remain unresolved material, never positive operations or inferred
    permissions. Quoted values, normal entity names, and complete known verbs
    are not inspected as operation heads.
    """
    from backend.services.mission_composition.contracts import CANONICAL_OUTCOMES
    from backend.services.mission_composition.interpretation.spelling import single_edit_candidates

    verbs = {outcome.split("_", 1)[0] for outcome in CANONICAL_OUTCOMES}
    verbs.update(get_args(LexicalVerb))
    # Reuse established operation terms that can introduce a prohibition.
    verbs.update(("save", "store", "add", "modify", "contact", "delete", "browse", "score", "rank", "grade", "reply"))
    observations: list[tuple[str, tuple[str, ...]]] = []
    for clause in partition_clause_polarity(directive_text(text))[1]:
        prefix = _NEGATIVE_LIST_PREFIX.match(clause)
        if prefix is None:
            continue
        for operation in _LIST_JOIN.split(clause[prefix.end() :]):
            head = re.match(r"[A-Za-z]+\b", operation.strip())
            if head is None:
                continue
            token = head.group()
            candidates = single_edit_candidates(token, verbs)
            if candidates:
                observations.append((token, candidates))
    return tuple(dict.fromkeys(observations))


def _qualification_list_scope(clause: str, patterns: tuple[re.Pattern[str], ...]) -> tuple[bool, bool]:
    """Return presence and complete scope, retaining the original clause as evidence."""
    prefix = _NEGATIVE_LIST_PREFIX.match(clause)
    if not prefix:
        return False, False
    operations = _LIST_JOIN.split(clause[prefix.end() :])
    if len(operations) < 2:
        return False, False
    last_join = clause[: -len(operations[-1])].rstrip().lower()
    complete = last_join.endswith((" and", " or", ",and", ",or"))
    found = False
    for operation in operations:
        directive = prefix.group() + operation
        if any(pattern.match(directive) for pattern in patterns):
            found = True
            complete &= any(pattern.fullmatch(directive) for pattern in patterns)
        elif not _RELATED_OPERATION.fullmatch(operation):
            complete = False
    return found, found and complete


def qualification_prohibition_observations(
    text: str, terms: tuple[str, ...] = ()
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Separate standalone exclusions from unresolved scoped or questioned ones.

    Inspect the source boundary, not merely the text before punctuation.
    Conditional or qualified exclusions cannot justify a global withdrawal.
    """
    masked = directive_text(text)
    conditions = iter(match.span() for match, _ in _conditional_matches(text))
    condition = next(conditions, None)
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
        while condition and condition[1] <= start:
            condition = next(conditions, None)
        conditional = condition is not None and condition[0] < left
        start = right
        coordinated = _nominal_or_gerund_exclusions(clause)
        if coordinated and "qualify" in coordinated[1]:
            if not conditional and "?" not in separator and original == clause:
                standalone.append(coordinated[0])
            else:
                unresolved.append(original)
            continue
        # A scoped gerund exclusion with extra material cannot authorize a
        # global withdrawal. Keep the original span unresolved.
        if re.search(r"\bwithout\s+qualifying\s+(?:prospects?|leads?|companies|them)\b", clause, re.I):
            unresolved.append(original)
            continue
        listed, complete_list = _qualification_list_scope(clause, patterns)
        if not listed and not any(pattern.match(clause) for pattern in patterns):
            continue
        if (
            not conditional
            and "?" not in separator
            and original == clause
            and (complete_list or any(pattern.fullmatch(clause) for pattern in patterns))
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


@dataclass(frozen=True, slots=True)
class CrmCollectionRelation:
    """One understood predicate over the collection identity, with exact evidence."""

    kind: Literal["contact", "missing", "filter"]
    span: str
    values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CrmCollectionObservation:
    """A collection identity and composed dependent predicates, not a grant."""

    source: str
    object_type: str
    selection: str
    span: str
    relations: tuple[CrmCollectionRelation, ...] = ()
    requested_quantity: int | None = None

    @property
    def related_object(self) -> str | None:
        return next((relation.values[0] for relation in self.relations if relation.kind == "contact"), None)

    @property
    def missing_attribute_fields(self) -> tuple[str, ...]:
        return tuple(value for relation in self.relations if relation.kind == "missing" for value in relation.values)

    @property
    def attribute_filter(self) -> tuple[str, str] | None:
        return next(
            ((relation.values[0], relation.values[1]) for relation in self.relations if relation.kind == "filter"), None
        )

    def canonical_attributes(self) -> dict[str, Any]:
        """Project the shared relation slots into the registered entity contract."""
        attributes: dict[str, Any] = {
            "connector": self.source,
            "object_type": self.object_type,
            "selection": self.selection,
            "research_mode": "crm_read",
        }
        if self.requested_quantity is not None:
            attributes["requested_quantity"] = self.requested_quantity
        if self.related_object:
            attributes["related_object"] = self.related_object
        if self.missing_attribute_fields:
            attributes["missing_attribute_fields"] = list(self.missing_attribute_fields)
        if self.attribute_filter:
            field, value = self.attribute_filter
            attributes["company_attribute_filter"] = {
                "field": field,
                "operator": "equals",
                "value": value,
            }
        return attributes

    @property
    def related_span(self) -> str | None:
        """Compatibility projection for a single dependent relationship."""
        return self.relations[0].span if len(self.relations) == 1 else None


# Company attribute aliases are resolved once; producer/client consume the
# canonical provider keys, not natural-language labels.
CRM_COMPANY_ATTRIBUTE_ALIASES = {
    "name": "name",
    "names": "name",
    "company name": "name",
    "company names": "name",
    "website": "website",
    "websites": "website",
    "web address": "website",
    "web addresses": "website",
    "phone": "phone",
    "phones": "phone",
    "phone number": "phone",
    "phone numbers": "phone",
    "industry": "industry",
    "industries": "industry",
    "industry information": "industry",
    "domain": "domain",
    "domains": "domain",
    "description": "description",
    "descriptions": "description",
    "city": "city",
    "cities": "city",
    "state": "state",
    "states": "state",
}


def valid_company_attribute_fields(value: object) -> bool:
    """Validate the canonical read attribute scope before downstream binding."""
    return (
        isinstance(value, (tuple, list))
        and 0 < len(value) <= len(set(CRM_COMPANY_ATTRIBUTE_ALIASES.values()))
        and all(isinstance(field, str) and field in CRM_COMPANY_ATTRIBUTE_ALIASES.values() for field in value)
        and len(set(value)) == len(value)
    )


_CRM_BARE_ATTRIBUTE_VALUE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}")


def valid_company_attribute_filter(value: object) -> bool:
    """Exact stored-property equality with a bounded, losslessly expressible literal."""
    if not (
        isinstance(value, dict)
        and set(value) == {"field", "operator", "value"}
        and isinstance(value["field"], str)
        and value["field"] in CRM_COMPANY_ATTRIBUTE_ALIASES.values()
        and value["operator"] == "equals"
        and isinstance(value["value"], str)
    ):
        return False
    literal = value["value"]
    # Permit printable names and property values, including punctuation and
    # whitespace inside a literal. Keep bounded scope keys and reject values
    # whose quoting would require an unsupported escape grammar.
    return (
        0 < len(literal) <= 120
        and len(literal.casefold()) <= 140
        and literal == literal.strip()
        and literal.isprintable()
        and '"' not in literal
        and chr(92) not in literal
    )


def express_company_attribute_filter(predicate: dict[str, str]) -> str:
    """Use the same literal and attribute vocabulary for expression and ingestion."""
    if not valid_company_attribute_filter(predicate):
        raise ValueError("invalid CRM company attribute predicate")
    value = predicate["value"]
    literal = value if _CRM_BARE_ATTRIBUTE_VALUE.fullmatch(value) else f'"{value}"'
    return f"with {predicate['field']} recorded as {literal}"


def express_crm_collection(attributes: dict[str, Any], *, verb: str = "List") -> str | None:
    """Compose an expression from canonical slots, not the original wording.

    Each relation contributes its own phrase over the same antecedent. No
    complete sentence per combination, no scope inference, no execution grant.
    A lexical round trip rejects unsupported or lossy slot combinations.
    """
    if verb not in {"List", "Retrieve", "Review"} or not isinstance(attributes, dict):
        return None
    base = {
        "connector": "hubspot",
        "object_type": "company",
        "selection": attributes.get("selection"),
        "research_mode": "crm_read",
    }
    if not isinstance(attributes, dict) or any(attributes.get(key) != value for key, value in base.items()):
        return None
    if attributes.get("selection") not in {"all", "bounded"}:
        return None
    quantity = attributes.get("requested_quantity")
    if attributes["selection"] == "bounded":
        if type(quantity) is not int or not 1 <= quantity <= 50 or attributes.get("company_attribute_filter"):
            return None
    elif quantity is not None:
        return None
    if (
        set(attributes)
        - set(base)
        - {"requested_quantity", "related_object", "missing_attribute_fields", "company_attribute_filter"}
    ):
        return None
    subject = f"{verb} {quantity if quantity is not None else 'all'} HubSpot companies"
    if "company_attribute_filter" in attributes:
        predicate = attributes["company_attribute_filter"]
        if not valid_company_attribute_filter(predicate):
            return None
        subject += " " + express_company_attribute_filter(predicate)
    phrases = [subject]
    if "related_object" in attributes:
        if attributes["related_object"] != "contact":
            return None
        phrases.append("retrieve their contacts")
    if "missing_attribute_fields" in attributes:
        fields = attributes["missing_attribute_fields"]
        if not valid_company_attribute_fields(fields):
            return None
        phrases.append("identify missing " + ", ".join(fields))
    rendered = " and ".join(phrases) + "."
    replay = crm_collection_observation(rendered)
    return rendered if replay is not None and replay.canonical_attributes() == attributes else None


def _company_attribute_filter(dependent: str) -> tuple[str, str] | None:
    match = re.fullmatch(
        r"with\s+(?:the\s+)?(?P<field>[a-z ]+?)\s+(?:recorded\s+as|equal\s+to|set\s+to)\s+(?P<value>.+)",
        dependent,
        re.I,
    )
    if not match:
        return None
    field = CRM_COMPANY_ATTRIBUTE_ALIASES.get(match["field"].casefold().strip())
    literal = match["value"]
    if not _CRM_BARE_ATTRIBUTE_VALUE.fullmatch(literal):
        quotes = quoted_spans(literal)
        if len(quotes) != 1 or not quotes[0].closed or quotes[0].start != 0 or quotes[0].end != len(literal):
            return None
        literal = quotes[0].text[1:-1]
    predicate = {"field": field, "operator": "equals", "value": literal}
    return (field, literal) if field is not None and valid_company_attribute_filter(predicate) else None


def _missing_company_attributes(dependent: str) -> tuple[str, ...]:
    """Recognize a missingness predicate over a coordinated attribute list."""
    match = re.fullmatch(
        r"(?:identify|find|check|inspect|report|show|list)\s+(?:(?:which\s+(?:are|have)|their)\s+)?"
        r"missing\s+(?P<fields>.+)",
        dependent.strip(),
        re.I,
    )
    if not match:
        return ()
    if match["fields"].casefold().strip() == "information":
        return tuple(dict.fromkeys(CRM_COMPANY_ATTRIBUTE_ALIASES.values()))
    labels = re.split(r",\s*(?:and\s+)?|\s+and\s+", match["fields"].lower())
    keys = tuple(CRM_COMPANY_ATTRIBUTE_ALIASES.get(label.strip(), "") for label in labels)
    return keys if valid_company_attribute_fields(keys) else ()


# A coordination boundary is operational only when another supported relation
# can begin there. "website and phone" remains one attribute expression.
_CRM_RELATION_BOUNDARY = re.compile(
    r"(?:\s*,?\s+(?:and(?:\s+then)?|then)\s+|[.;]\s+|,\s*(?:and\s+)?)"
    r"(?=(?:read|review|inspect|check|list|show|query|find|search|retrieve|pull|identify|report|their|contacts?|the\s+contacts?)\b)",
    re.I,
)


def _company_contact_reference(dependent: str) -> bool:
    """Resolve the contact object against a company collection antecedent."""
    if _NEGATION.search(dependent):
        return False
    words = re.findall(r"[^\W_]+", dependent.casefold())
    if words and _RETRIEVAL.fullmatch(words[0]):
        words = words[1:]
    if words[:1] == ["the"]:
        words = words[1:]
    return words in (
        ["their", "associated", "contacts"],
        ["their", "contacts"],
        ["contacts", "associated", "with", "them"],
    ) or (
        len(words) == 5
        and words[0] == "contacts"
        and words[1:3] == ["associated", "with"]
        and words[3] in {"those", "these"}
        and words[4] == "companies"
    )


_BOUNDED_CRM_COMPANY = r"(?P<count>\w+)\s+(?:existing\s+)?(?:hubspot(?:\s+crm)?|crm)\s+(?P<noun>company|companies)"


def _bounded_company_quantity(match: re.Match[str]) -> int | None:
    token = match["count"].casefold()
    quantity = int(token) if token.isascii() and token.isdigit() and len(token) <= 2 else CARDINAL_WORDS.get(token)
    if quantity is None or not 1 <= quantity <= 50:
        return None
    if quantity != 1 and match["noun"].casefold() == "company":
        return None
    return quantity


def _result_first_company_observation(text: str) -> CrmCollectionObservation | None:
    """Bind an explicit missing-attribute result to the same bounded stored collection."""
    if quoted_spans(text) or conditional_observations(text) or "?" in directive_text(text):
        return None
    spans = operational_positive_spans(text)
    if len(spans) != 1:
        return None
    span = spans[0]
    match = re.fullmatch(
        rf"(?:please\s+)?(?P<result>(?:identify|find|check|inspect|report|show|list)\s+missing\s+.+?)"
        rf"\s+(?:for|among|in|from)\s+{_BOUNDED_CRM_COMPANY}",
        span.strip(),
        re.I,
    )
    if not match:
        return None
    quantity = _bounded_company_quantity(match)
    fields = _missing_company_attributes(match["result"])
    if quantity is None or not fields:
        return None
    return CrmCollectionObservation(
        "hubspot",
        "company",
        "bounded",
        span,
        relations=(CrmCollectionRelation("missing", match["result"], fields),),
        requested_quantity=quantity,
    )


def _crm_positive_collection_text(text: str) -> str:
    """Partition only independently stated, complete global send exclusions.

    Keep the original text for the policy owner. Unknown tails, conditional
    instructions, quotations containing directives and other actions are not
    removed. This function does not grant or infer any permission.
    """
    view = text.strip().rstrip(".!")
    masked = directive_text(view)
    if conditional_observations(view) or "?" in masked:
        return text
    suffix = re.search(
        r"[.;]\s+(?P<policy>(?:do not|don't|never)\s+send\s+(?:any\s+)?(?:messages|emails))$",
        masked,
        re.I,
    )
    if suffix and masked[suffix.start("policy") :] == view[suffix.start("policy") :]:
        positive, negative = partition_clause_polarity(view)
        if negative and negative[-1].casefold() == suffix["policy"].casefold() and positive:
            return view[: suffix.start()].strip()
    return text


_NAMED_CRM_READ_PREFIX = re.compile(
    r"^(?:please\s+)?(?:research|read|review|inspect|retrieve)\s+(?:the\s+)?hubspot(?:\s+crm)?\s+company\b",
    re.I,
)


def explicit_named_crm_request(text: str) -> bool:
    """Identify the explicitly named provider lane even if the target is unresolved."""
    return _NAMED_CRM_READ_PREFIX.match(directive_text(text).strip()) is not None


def bind_named_crm_read(text: str) -> str:
    """Project an explicit singular provider record into the canonical read relation.

    A complete bounded name is required; no new target, scope or action is
    inferred. Literal name spelling and capitalization are copied unchanged.
    """
    match = re.fullmatch(
        r"(?i:(?:please\s+)?(?:research|read|review|inspect|retrieve)\s+(?:the\s+)?hubspot(?:\s+crm)?\s+company\s+)"
        r"(?P<name>[A-Za-z0-9][A-Za-z0-9&'\u2019\-]*(?: [A-Za-z0-9][A-Za-z0-9&'\u2019\-]*){0,5})[.]?",
        text.strip(),
    )
    if not match or any(
        word.casefold()
        in {
            "all",
            "every",
            "any",
            "some",
            "unknown",
            "a",
            "the",
            "company",
            "companies",
            "records",
            "contacts",
            "and",
            "then",
            "from",
            "in",
            "on",
            "with",
            "for",
            "send",
            "qualify",
            "research",
            "read",
            "find",
            "review",
            "inspect",
            "write",
            "update",
            "delete",
            "report",
            "verify",
            "compare",
            "named",
            "called",
            "about",
            "or",
            "without",
        }
        for word in match["name"].split()
    ):
        return text
    return f"Read the HubSpot CRM record for {match['name']}."


def crm_collection_scope_missing(text: str) -> bool:
    """Recognize an otherwise expressible nominal collection without selecting all."""
    view = _crm_positive_collection_text(text)
    match = re.match(r"^(?:hubspot(?:\s+crm)?|crm)\s+companies\s*,\s*(?P<tail>.+)$", view, re.I)
    if not match:
        return False
    # Hypothetical projection is diagnostic only, never used as intent.
    candidate = "List all HubSpot companies with " + match["tail"]
    return crm_collection_observation(candidate) is not None


def crm_collection_observation(text: str, *, policy_suffix: bool = True) -> CrmCollectionObservation | None:
    """Compose supported dependent relationships over one explicit collection.

    Every dependent segment must be understood, and its own source span
    retained. The collection identity is shared; the attribute list and
    reference relationship do not become independent provider operations.
    """
    if policy_suffix:
        text = _crm_positive_collection_text(text)
    result_first = _result_first_company_observation(text)
    if result_first is not None:
        return result_first
    if not text.rstrip().endswith("?"):
        view = text.strip().rstrip(".!")
        quotations = quoted_spans(view)
        if any(not span.closed for span in quotations):
            return None
        # Preserve source offsets and prevent relation separators inside
        # literals from becoming operational boundaries.
        masked = list(view)
        for span in quotations:
            masked[span.start : span.end] = "x" * (span.end - span.start)
        directive = "".join(masked)
        parts = []
        start = 0
        for boundary in _CRM_RELATION_BOUNDARY.finditer(directive):
            parts.append(view[start : boundary.start()])
            start = boundary.end()
        parts.append(view[start:])
        prefix = parts[0].strip()
        filter_parts = re.split(r"\s+(?=with\s+)", prefix, maxsplit=1, flags=re.I)
        antecedent = _unfiltered_company_observation(filter_parts[0])
        if antecedent and antecedent.span.casefold().strip() == filter_parts[0].casefold().strip():
            relations: list[CrmCollectionRelation] = []
            if len(filter_parts) == 2:
                predicate = _company_attribute_filter(filter_parts[1])
                if predicate is None:
                    return None
                relations.append(CrmCollectionRelation("filter", filter_parts[1], predicate))
            fields: list[str] = []
            contact = False
            for part in parts[1:]:
                dependent = part.strip()
                if quoted_spans(dependent):
                    return None
                if _company_contact_reference(dependent):
                    if contact:
                        # Do not silently discard a second relationship.
                        return None
                    contact = True
                    relations.append(CrmCollectionRelation("contact", dependent, ("contact",)))
                    continue
                missing = _missing_company_attributes(dependent)
                if not missing or _NEGATION.search(dependent) or set(missing).intersection(fields):
                    return None
                fields.extend(missing)
                relations.append(CrmCollectionRelation("missing", dependent, missing))
            if antecedent.requested_quantity is not None and any(r.kind == "filter" for r in relations):
                return None
            if fields and not valid_company_attribute_fields(fields):
                return None
            if relations:
                if len(relations) > 1 and re.search(r"\bthen\b", directive, re.I):
                    return None
                return replace(antecedent, relations=tuple(relations))
    # An unresolved literal or relationship must not be reduced to a bare collection.
    if quoted_spans(text):
        return None
    if re.search(r"\b(?:associated|their)\b[^.!?]*\bcontacts?\b|\bcontacts?\b[^.!?]*\bassociated\b", text, re.I):
        return None
    if re.search(r"\bmissing\b", text, re.I):
        return None
    return _unfiltered_company_observation(text)


def _unfiltered_company_observation(text: str) -> CrmCollectionObservation | None:
    """Identify positive all-company retrieval with no unrepresented filters.

    The same lexical source, retrieval verb and polarity owners are used.
    The small neutral vocabulary only accounts for unfiltered collection
    scope. Any filter, competing object or output requirement remains outside
    this observation and must not silently broaden the provider query.
    """
    observed = []
    for span in operational_positive_spans(text):
        bounded = re.fullmatch(
            rf"(?:read|review|inspect|check|list|retrieve)\s+{_BOUNDED_CRM_COMPANY}",
            span.strip(),
            re.I,
        )
        if bounded:
            quantity = _bounded_company_quantity(bounded)
            if quantity is not None:
                observed.append(
                    CrmCollectionObservation("hubspot", "company", "bounded", span, requested_quantity=quantity)
                )
                continue
        # Quoted names/literals are not unfiltered collection operations.
        if quoted_spans(span) or not _HUBSPOT.search(span):
            continue
        words = re.findall(r"[^\W_]+", span.casefold())
        if not words or not _RETRIEVAL.fullmatch(
            words[0] if words[0] != "please" else (words[1] if len(words) > 1 else "")
        ):
            continue
        if _WRITE.search(span) or _SEND.search(span) or _QUALIFY.search(span):
            continue
        if not {"all", "every"}.intersection(words):
            continue
        if "companies" not in words and not (
            "company" in words and ("every" in words or "record" in words or "records" in words)
        ):
            continue
        neutral = {
            "please",
            "all",
            "every",
            "the",
            "my",
            "our",
            "hubspot",
            "crm",
            "company",
            "companies",
            "record",
            "records",
            "currently",
            "current",
            "existing",
            "stored",
            "saved",
            "held",
            "recorded",
            "in",
            "from",
            "on",
            "already",
        }
        if any(word not in neutral and not _RETRIEVAL.fullmatch(word) for word in words):
            continue
        if any(_RETRIEVAL.fullmatch(word) for word in words[2:]):
            continue
        observed.append(CrmCollectionObservation("hubspot", "company", "all", span))
    return observed[0] if len(observed) == 1 else None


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
    ("mail", re.compile(r"\b(?:gmail|inbox|unread\s+(?:emails?|messages?|mail)|(?:my|our)\s+emails?)\b", re.I)),
    ("calendar", re.compile(r"\b(?:calendar|agenda)\b", re.I)),
    ("profile", re.compile(r"\b(?:approved\s+)?business\s+profile\b", re.I)),
    ("revenue", re.compile(r"\b(?:revenue|stripe)\b", re.I)),
    ("github", re.compile(r"\bgithub\s+(?:repo|repository)\b", re.I)),
    ("linkedin", re.compile(r"\blinkedin\s+profile\b", re.I)),
    ("contacts", re.compile(r"\bgoogle\s+contacts\b", re.I)),
    ("salesforce", _SALESFORCE),
)
_READ_OPERATION = re.compile(
    r"\b(?:read|review|inspect|check|list|show|query|retrieve|fetch|summari[sz]e|compare|search|look\s+(?:up|at))\b",
    re.I,
)
_OPERATION_JOIN = re.compile(
    r"\s+and\s+(?=(?:separately\s+)?(?:read|review|inspect|check|list|show|query|retrieve|fetch|summari[sz]e|compare|search|look\s+(?:up|at))\b)",
    re.I,
)
_REFERENCE_DIRECTIVE = re.compile(
    r"^\s*(?:please\s+)?(?:translate\b|explain\s+(?:how|what|why)\b|define\b|what\s+is\s+(?:an?|the)\b(?!\s+difference\s+between\b)|what\s+does\b[^.!?]*\bmean\b)",
    re.I,
)


# Shared explicit identifier syntax; callers protect the value, never treat its
# constituent words as directives. The bounded reference form is not work.
OPAQUE_IDENTIFIER_PATTERN = r"(?<![A-Za-z0-9_])(?:[A-Za-z0-9_-]+[./])+[A-Za-z0-9_-]+\b"
_LITERAL_IDENTIFIER_REFERENCE = re.compile(
    r"(?:please\s+)?(?:document|describe|explain|define|identify)\s+(?:the\s+)?"
    r"(?:(?:literal\s+)?(?:identifier|token|code)\s+)?(?:"
    + OPAQUE_IDENTIFIER_PATTERN
    + r")(?:\s+as\s+(?:a\s+)?(?:literal\s+)?(?:identifier|token|code))\s*[.!?]?",
    re.I,
)


def literal_identifier_reference(text: str) -> bool:
    """A complete, explicitly referential identifier request; not an action grant."""
    return _LITERAL_IDENTIFIER_REFERENCE.fullmatch(text.strip()) is not None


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
            r"(?:(?:the|my|our)\s+)?(?:(?P<modifier>unread|upcoming)\s+)?(?P<term>"
            + re.escape(term)
            + r")(?P<tail>.*)",
            span,
            re.I,
        )
        if not match:
            continue
        modifier = match.group("modifier")
        if modifier and (
            temporal or (modifier.casefold(), domain) not in {("unread", "mail"), ("upcoming", "calendar")}
        ):
            continue
        tail = match.group("tail")
        tail_ok = not tail.strip()
        if domain == "calendar":
            tail_ok = tail_ok or bool(re.fullmatch(r"\s+(?:events?|on\s+20\d{2}-\d{2}-\d{2})", tail, re.I))
            if modifier and modifier.casefold() == "upcoming":
                result = re.fullmatch(r"(?:\s+events?)?\s+and\s+(.+)", tail, re.I)
                tail_ok = tail_ok or bool(result and calendar_conflict_summary_clause(result[1]))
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


_JOINT_MAIL_OPERAND = r"(?:(?:my|our|the)\s+)?(?:unread\s+)?(?:emails?|gmail|inbox)"
_JOINT_CALENDAR_OPERAND = r"(?:(?:my|our|the)\s+)?(?:upcoming\s+)?(?:calendar(?:\s+events?)?|agenda)"
_JOINT_COMMITMENT_RESULT = r"(?:identify|find|list|summari[sz]e|report|detect)\s+(?:(?:the|any)\s+)?(?:unresolved|outstanding|pending|open)\s+commitments?"
_JOINT_SOURCE_READ = re.compile(
    rf"^(?:please\s+)?(?P<verb>read|review|inspect|check|use(?=\s+both\s+))\s+(?:both\s+)?"
    rf"(?:(?P<mail>{_JOINT_MAIL_OPERAND})\s+and\s+(?P<cal>{_JOINT_CALENDAR_OPERAND})|"
    rf"(?P<cal_first>{_JOINT_CALENDAR_OPERAND})\s+and\s+(?P<mail_second>{_JOINT_MAIL_OPERAND}))"
    rf"(?:\s+together)?(?:\s+(?:to|and)\s+{_JOINT_COMMITMENT_RESULT})?$",
    re.I,
)


_JOINT_RESULT_FIRST = re.compile(
    rf"^(?:please\s+)?{_JOINT_COMMITMENT_RESULT}\s+by\s+(?P<verb>reading|reviewing|inspecting|checking)\s+(?:both\s+)?"
    rf"(?:(?P<mail>{_JOINT_MAIL_OPERAND})\s+(?:together\s+with|and)\s+(?P<cal>{_JOINT_CALENDAR_OPERAND})|"
    rf"(?P<cal_first>{_JOINT_CALENDAR_OPERAND})\s+(?:together\s+with|and)\s+(?P<mail_second>{_JOINT_MAIL_OPERAND}))"
    rf"(?:\s+together)?$",
    re.I,
)


def _joint_read_patterns(learned_terms: tuple[tuple[str, str, str], ...]) -> tuple[re.Pattern[str], re.Pattern[str]]:
    if not learned_terms:
        return _JOINT_SOURCE_READ, _JOINT_RESULT_FIRST
    substitutions = {}
    for domain, primary in (("mail", r"emails?|gmail|inbox"), ("calendar", r"calendar(?:\s+events?)?|agenda")):
        aliases = [
            re.escape(term) + (r"(?:\s+events?)?" if domain == "calendar" else "")
            for term, role, _ in learned_terms
            if role == domain
        ]
        if aliases:
            substitutions[primary] = primary + "|" + "|".join(aliases)

    def extend(pattern: re.Pattern[str]) -> re.Pattern[str]:
        view = pattern.pattern
        for original, replacement in substitutions.items():
            view = view.replace(original, replacement)
        return re.compile(view, re.I)

    return extend(_JOINT_SOURCE_READ), extend(_JOINT_RESULT_FIRST)


def joint_mail_calendar_read(
    text: str, *, learned_terms: tuple[tuple[str, str, str], ...] = ()
) -> tuple[SourceReadObservation, ...]:
    """Recognize a coordinated affirmative read with exactly two named operands."""
    source_pattern, result_pattern = _joint_read_patterns(learned_terms)
    match = source_pattern.fullmatch(text.strip(" .!?")) or result_pattern.fullmatch(text.strip(" .!?"))
    if not match:
        return ()
    verb = match.group("verb").lower()
    if verb == "use" and not re.search(rf"(?:to|and)\s+{_JOINT_COMMITMENT_RESULT}$", text.strip(" .!?"), re.I):
        return ()

    def observation(domain: str, operand: str) -> SourceReadObservation:
        for term, role, canonical in learned_terms:
            if role != domain:
                continue
            alias = re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", operand, re.I)
            if alias:
                return SourceReadObservation(
                    domain, verb, operand, operand[: alias.start()] + canonical + operand[alias.end() :], term
                )
        return SourceReadObservation(domain, verb, operand)

    return (
        observation("mail", match.group("mail") or match.group("mail_second")),
        observation("calendar", match.group("cal") or match.group("cal_first")),
    )


def joint_commitment_summary_clause(text: str) -> bool:
    return bool(re.fullmatch(rf"(?:please\s+)?{_JOINT_COMMITMENT_RESULT}", text.strip(" .!?"), re.I))


def joint_commitment_requested(text: str, *, learned_terms: tuple[tuple[str, str, str], ...] = ()) -> bool:
    """Bind the result operation to the coordinated read, not source mentions."""
    spans = operational_positive_spans(text)
    if conditional_observations(text) or quoted_spans(text):
        return False
    reads = [span for span in spans if joint_mail_calendar_read(span, learned_terms=learned_terms)]
    if len(reads) != 1:
        return False
    return bool(
        _joint_read_patterns(learned_terms)[1].fullmatch(reads[0].strip(" .!?"))
        or re.search(rf"(?:to|and)\s+{_JOINT_COMMITMENT_RESULT}$", reads[0], re.I)
        or any(joint_commitment_summary_clause(span) for span in spans)
    )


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
            joint = joint_mail_calendar_read(span, learned_terms=learned_terms)
            if joint:
                observations.extend(joint)
                continue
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
            if domains[0] == "calendar" and calendar_conflict_summary_clause(span) and not verb:
                observations.append(SourceReadObservation("calendar", "inspect", span))
                continue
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


def contact_destination_requested(text: str) -> bool:
    """Observe affirmative add/save-to-contacts as a destination, not qualification."""
    pattern = re.compile(
        r"\b(?:add|save|put|sync|push)\s+(?:(?:them|it|these|those|each|leads?|prospects?|companies)\s+)?"
        r"(?:to|into|in)\s+(?:my\s+|the\s+)?(?:crm\s+)?contacts?\b",
        re.I,
    )
    return any(pattern.search(span) for span in operational_positive_spans(text))


def mail_request_summary_clause(text: str) -> bool:
    """An explicit request-analysis deliverable, distinct from merely reading mail."""
    return any(
        re.fullmatch(
            r"(?:please\s+)?(?:summari[sz]e|identify|list|extract)\s+(?:the\s+)?(?:outstanding|pending|unresolved|open)\s+(?:requests?|action\s+items?)"
            r"(?:\s+from\s+(?:(?:my|our|the)\s+)?unread\s+(?:emails?|messages?|mail))?",
            span.strip(" .!?"),
            re.I,
        )
        for span in operational_positive_spans(text)
    )


@dataclass(frozen=True, slots=True)
class VerifiedMarketReportObservation:
    span: str
    quantity: int
    quantity_token: str
    industry: str
    location: str


_MARKET_REPORT_HEAD = r"(?i:(?:please\s+)?(?:i\s+(?:need|want)|give me|provide|produce|create|return)\s+(?:a\s+)?verified\s+report\s+(?:for|on|about)\s+)"
_MARKET_REPORT_COUNT = r"(?P<count>[A-Za-z]+|[1-9]\d?)\s+"
_MARKET_REPORT_LOCATION = r"(?P<location>[A-Z][a-z]+(?:[ .-][A-Z][a-z]+){0,3})"
_MARKET_REPORT_INDUSTRY = r"(?P<industry>[a-z][a-z-]*(?:\s+[a-z][a-z-]*){0,3})"
_MARKET_REPORT_FIELDS = (
    r"(?i:\s*,?\s+(?:including|with)\s+(?:their\s+)?(?:websites?\s+and\s+services|services\s+and\s+websites?))"
)
_MARKET_REPORT_SCOPE = (
    re.compile(
        _MARKET_REPORT_HEAD
        + _MARKET_REPORT_COUNT
        + _MARKET_REPORT_LOCATION
        + r"\s+"
        + _MARKET_REPORT_INDUSTRY
        + r"(?i:\s+companies)"
        + _MARKET_REPORT_FIELDS
    ),
    re.compile(
        _MARKET_REPORT_HEAD
        + _MARKET_REPORT_COUNT
        + _MARKET_REPORT_INDUSTRY
        + r"(?i:\s+companies\s+in\s+)"
        + _MARKET_REPORT_LOCATION
        + _MARKET_REPORT_FIELDS
    ),
)


def verified_market_report_observation(text: str) -> VerifiedMarketReportObservation | None:
    """Bound a verified report result to a quantified, named market and known fields.

    Proper-case place prefix plus a lowercase industry phrase supports the
    pre-nominal market form; lowercased or ambiguous unpartitioned phrases
    are not silently divided into a location and industry. No fixture or
    provider data decides the requested market.
    """
    if quoted_spans(text) or conditional_observations(text) or "?" in directive_text(text):
        return None
    spans = operational_positive_spans(text)
    if len(spans) != 1:
        return None
    span = spans[0].strip()
    match = next((m for grammar in _MARKET_REPORT_SCOPE if (m := grammar.fullmatch(span))), None)
    if match is None:
        return None
    token = match["count"]
    quantity = int(token) if token.isdigit() else CARDINAL_WORDS.get(token.casefold())
    if quantity is None or not 1 <= quantity <= 20:
        return None
    # Explicit stored sources and operation/constraint vocabulary cannot be
    # treated as industry words by the positional grammar.
    if re.search(
        r"\b(?:crm|hubspot|existing|stored|saved|internal|public|only|from|in|for|and|or|not|find|send|write|report)\b",
        match["industry"],
        re.I,
    ):
        return None
    return VerifiedMarketReportObservation(span, quantity, token, match["industry"], match["location"])


def existing_prospect_followup_clause(text: str) -> bool:
    """An affirmative draft operation over stored prospects, not discovery."""
    return bool(_EXISTING_FOLLOWUP.fullmatch(text.strip(" .!?")))


def calendar_conflict_summary_clause(text: str) -> bool:
    """Recognize a conflict result alone or bound directly to a calendar source."""
    return any(
        re.fullmatch(
            r"(?:please\s+)?(?:identify|detect|find|list|report|check\s+for|summari[sz]e)\s+(?:any\s+|the\s+)?(?:scheduling\s+conflicts?|calendar\s+conflicts?|overlapping\s+(?:events?|appointments?|meetings?)|double[- ]bookings?)"
            r"(?:\s+(?:in|among|from)\s+(?:(?:my|our|the)\s+)?(?:upcoming\s+)?calendar(?:\s+events?)?)?",
            span.strip(" .!?"),
            re.I,
        )
        for span in operational_positive_spans(text)
    )


def calendar_write_exclusion_observations(text: str) -> tuple[str, ...]:
    """Preserve complete calendar-specific exclusions as source evidence."""
    if conditional_observations(text) or quoted_spans(text) or "?" in directive_text(text):
        return ()
    _, negative = partition_clause_polarity(directive_text(text))
    return tuple(
        span
        for span in negative
        if re.fullmatch(
            r"(?:without\s+(?:changing|modifying|editing)|(?:do not|don't|never)\s+(?:change|modify|edit|update))"
            r"\s+(?:(?:my|our|the)\s+)?calendar(?:\s+events?)?",
            span.strip(" .!"),
            re.I,
        )
    )


def calendar_rolling_days(text: str) -> int | None:
    """Bound a concrete rolling day interval to its affirmative calendar read."""
    if conditional_observations(text) or quoted_spans(text):
        return None
    observed = []
    for row in source_read_observations(text):
        if row.source != "calendar":
            continue
        match = re.fullmatch(
            r"(?:please\s+)?(?:read|review|inspect|check|look at)\s+(?:(?:my|our|the)\s+)?calendar(?:\s+events?)?"
            r"\s+(?:over|for|during|in)\s+(?:the\s+)?next\s+(?P<days>[1-9]\d?)\s+days?"
            r"(?:\s+and\s+(?:identify|detect|find|list|report|check for|summari[sz]e)\s+"
            r"(?:any\s+|the\s+)?(?:scheduling\s+conflicts?|calendar\s+conflicts?|overlapping\s+(?:events?|appointments?|meetings?)|double[- ]bookings?))?",
            row.span.strip(" .!?"),
            re.I,
        )
        if match:
            observed.append(int(match["days"]))
    return observed[0] if len(observed) == 1 and 1 <= observed[0] <= 30 else None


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


def conditional_occurrences(text: str) -> tuple[ConditionalOccurrence, ...]:
    """Expose the canonical conditional tree with exact source offsets."""
    return _conditional_occurrences(text)


def conditional_observations(text: str) -> tuple[ConditionalObservation, ...]:
    """Retain condition/branch source values from the shared occurrence tree."""
    return tuple(row.observation for row in _conditional_occurrences(text))


# Reuse the existing conditional tree, lexical operation and entity categories.
# Operators and states are independent slots, not full mission sentences.
CARDINAL_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "ten": 10,
    "zero": 0,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
}

_CONDITION_COUNT_OPERATORS = {
    "fewer than": "lt",
    "less than": "lt",
    "at least": "gte",
    "more than": "gt",
    "at most": "lte",
    "no more than": "lte",
    "exactly": "eq",
}
_CONDITION_COUNT_PREFIX = re.compile(
    r"^(?P<operator>" + "|".join(_CONDITION_COUNT_OPERATORS) + r")\s+(?P<count>\d{1,9}|[a-z]+)\b",
    re.I,
)
_CONDITION_ENTITY_HEADS = {
    "company": re.compile(r"\bcompan(?:y|ies)\b", re.I),
    "prospect": re.compile(r"\bprospects?\b", re.I),
    "lead": re.compile(r"\bleads?\b", re.I),
    "contact": _CONTACTS,
    "record": _RECORDS,
    "deal": re.compile(r"\bdeals?\b", re.I),
}
_CONDITION_EVIDENCE_STATE = re.compile(
    r"\b(?:can be |are |is |have been |has been )?(?:not )?(?:verified|confirmed|validated)\b", re.I
)
_CONDITION_TEMPORAL = re.compile(r"^(?:before|after|until|by)\s+(?:20\d{2}-\d{2}-\d{2}|today|tomorrow)\b", re.I)
_CONDITION_REFERENCE = re.compile(
    r"\b(?:(?:those|these|the)\s+)?(?:verified|confirmed|validated)(?:\s+(?:results?|records?|companies|prospects?|contacts?|leads?|deals?))?\b",
    re.I,
)


def _condition_entity_heads(text: str) -> tuple[str, ...]:
    return tuple(name for name, pattern in _CONDITION_ENTITY_HEADS.items() if pattern.search(text))


def _conditional_antecedent(text: str, row: ConditionalOccurrence, heads: tuple[str, ...]) -> tuple[int, int] | None:
    """Bind only one independently observed affirmative population occurrence.

    Exact occurrence identity, not a category-wide alias, keeps multiple
    scopes distinct. Nested, competing or ungrounded candidates abstain.
    """
    if row.observation.parent is not None or len(heads) > 1:
        return None
    prefix = text[: row.start]
    if conditional_occurrences(prefix):
        return None
    candidates: list[tuple[int, int]] = []
    for span in operational_positive_spans(prefix):
        view = directive_text(span).strip()
        operation = re.match(r"^(?:please\s+)?(?P<verb>\w+)\b", view, re.I)
        if operation is None or not (_RETRIEVAL.fullmatch(operation["verb"]) or _DISCOVER.fullmatch(operation["verb"])):
            continue
        if _WRITE.search(view) or _SEND.search(view) or _NEGATION.search(view) or _QUALIFY.search(view):
            continue
        found = _condition_entity_heads(view)
        if len(found) != 1 or (heads and heads != found):
            continue
        occurrences = list(re.finditer(re.escape(span), prefix))
        if len(occurrences) != 1:
            return None
        candidates.append(occurrences[0].span())
    return candidates[0] if len(candidates) == 1 else None


def conditional_predicate_evidence(
    text: str, *, cardinal_words: dict[str, int] = CARDINAL_WORDS
) -> dict[str, tuple[str, str | None]]:
    """Enrich the existing conditional relationships with grounded diagnostic slots.

    A quantity counts the stated evidence population, not the mission target.
    Preserve unknown predicates and ambiguous antecedents without compiling
    them as executable decisions. The interpreter supplies its existing count
    vocabulary; there is no second quantity parser or acceptance authority.
    """
    values: dict[str, tuple[str, str | None]] = {}
    for index, row in enumerate(conditional_occurrences(text)):
        relation = row.observation
        prefix = f"conditional_relations.{index}."
        view = directive_text(relation.condition).strip()
        count = _CONDITION_COUNT_PREFIX.match(view)
        state = _CONDITION_EVIDENCE_STATE.search(view)
        heads = _condition_entity_heads(view)
        kind = "unresolved"
        if count:
            token = count["count"].casefold()
            quantity = int(token) if token.isdigit() else cardinal_words.get(token)
            if quantity is not None and (
                heads or (state and _CONDITION_EVIDENCE_STATE.fullmatch(view[count.end() :].strip()))
            ):
                kind = "quantity"
                values[prefix + "operator"] = (_CONDITION_COUNT_OPERATORS[count["operator"].casefold()], None)
                values[prefix + "threshold"] = (str(quantity), count["count"])
        elif _CONDITION_TEMPORAL.match(view):
            kind = "temporal"
        elif state:
            kind = "evidence"
        elif constituent_roles(view).role == "assertion" or re.fullmatch(
            r"(?:not\s+)?(?:approved|authorized|completed|failed|available|unavailable)", view, re.I
        ):
            kind = "operation"
        values[prefix + "predicate_kind"] = (kind, None)
        if state:
            values[prefix + "evidence_state"] = (
                ("not_" if "not" in state.group().casefold().split() else "") + state.group().split()[-1].casefold(),
                state.group(),
            )
        if len(heads) == 1:
            values[prefix + "subject_type"] = (heads[0], None)
        # No implicit population inference for a temporal or unrelated event.
        antecedent = _conditional_antecedent(text, row, heads) if kind in {"quantity", "evidence"} and state else None
        if antecedent is not None:
            left, right = antecedent
            identity = f"e{left}_{right}"
            values[prefix + "antecedent"] = (identity, None)
            values[prefix + "antecedent_span"] = (text[left:right][:1000], text[left:right][:1000])
            resolved_heads = _condition_entity_heads(text[left:right])
            if len(resolved_heads) == 1 and not heads:
                values[prefix + "subject_type"] = (resolved_heads[0], None)
            for branch in ("consequent", "alternative"):
                fragment = getattr(relation, branch)
                if fragment and (reference := _CONDITION_REFERENCE.search(directive_text(fragment))):
                    referenced_heads = _condition_entity_heads(reference.group())
                    if not referenced_heads or referenced_heads == resolved_heads:
                        values[prefix + branch + "_reference"] = (identity, reference.group())
        elif kind in {"quantity", "evidence"}:
            values[prefix + "antecedent_status"] = ("unresolved", None)
    return values


# The same predicate/reference observation supplies both ingestion and expression.
# This is a projection of the relation tree, not a new conditional interpreter.
_RESULT_REPORT = re.compile(
    r"(?:report|return|include|show|list)\s+only\s+"
    r"(?:(?:those|these|the)\s+)?(?:verified|confirmed|validated)"
    r"(?:\s+(?:results?|matches|companies|prospects?|contacts?|leads?|records?|candidates|deals?))?",
    re.I,
)
_VERIFIABLE_POPULATION = re.compile(
    r"\s*(?:companies|prospects|leads|contacts|records|deals)?\s*"
    r"(?:can be|are|have been)\s+(?:verified|confirmed|validated)",
    re.I,
)


@dataclass(frozen=True, slots=True)
class VerifiedResultSelection:
    occurrence: ConditionalOccurrence
    threshold: int
    antecedent_span: str
    subject_type: str


def verified_result_selection(text: str) -> VerifiedResultSelection | None:
    """Resolve a shortfall fallback to the very same observed population.

    Other predicates, alternatives, multiple antecedents and conditional
    operations remain represented but have no verified-selection binding.
    """
    rows = conditional_occurrences(text)
    if len(rows) != 1:
        return None
    row = rows[0]
    relation = row.observation
    if relation.connective != "if" or relation.parent is not None or relation.alternative is not None:
        return None
    count = _CONDITION_COUNT_PREFIX.match(relation.condition)
    if (
        count is None
        or _CONDITION_COUNT_OPERATORS[count["operator"].casefold()] != "lt"
        or not _VERIFIABLE_POPULATION.fullmatch(relation.condition[count.end() :])
        or not _RESULT_REPORT.fullmatch(relation.consequent)
    ):
        return None
    evidence = conditional_predicate_evidence(text)

    def value(key: str) -> str | None:
        return evidence.get("conditional_relations.0." + key, (None, None))[0]

    antecedent = value("antecedent")
    threshold = value("threshold")
    subject = value("subject_type")
    span = value("antecedent_span")
    if not antecedent or not threshold or not subject or not span:
        return None
    if value("consequent_reference") != antecedent:
        return None
    # "verified" must mean the same evidence state on both sides.
    predicate_state = value("evidence_state")
    state = _CONDITION_EVIDENCE_STATE.search(relation.consequent)
    if state is None or state.group().split()[-1].casefold() != predicate_state:
        return None
    return VerifiedResultSelection(row, int(threshold), span, subject)


def express_verified_result_selection(selection: VerifiedResultSelection, *, verb: str = "return") -> str:
    """Compose the same relationship from the observed predicate and reference."""
    state = _CONDITION_EVIDENCE_STATE.search(selection.occurrence.observation.condition)
    assert state is not None
    evidence = state.group().split()[-1].casefold()
    return f"If fewer than {selection.threshold} can be {evidence}, {verb} only those {evidence}"


def without_verified_result_reference(text: str) -> str:
    """Remove only a source-resolved result selection from ordinary field/operation extraction."""
    selection = verified_result_selection(text)
    if selection is None:
        return text
    row = selection.occurrence
    return text[: row.start] + " " * (row.end - row.start) + text[row.end :]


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


def unresolved_negative_evaluation_operands(text: str, terms: tuple[str, ...]) -> tuple[str, ...]:
    """Observe explicit negated evaluations whose operand has no grounded meaning.

    A known operation head does not make its unknown object a known restriction.
    Keep the negative clause visible for the existing interpretation clarification
    path; do not infer qualification or grant/deny runtime authority here.
    """
    patterns = tuple(re.compile(_evaluation_object_pattern(term), re.I) for term in terms if term)
    observations: list[str] = []
    for clause in _CLAUSE_BOUNDARY.split(directive_text(text)):
        view = clause.strip(" ,")
        prefix = _NEGATIVE_LIST_PREFIX.match(view)
        if prefix is None:
            continue
        for operand in _LIST_JOIN.split(view[prefix.end() :]):
            operand = operand.strip()
            if not _EVALUATION_DIRECTIVE.match(operand):
                continue
            if not any(pattern.fullmatch(operand) for pattern in patterns):
                observations.append(operand)
    return tuple(dict.fromkeys(observations))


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


def contextual_spelling_candidates(text: str) -> tuple[str, list[SpellingCorrection]]:
    """Acquire only unique lexical candidates in explicitly bounded operand slots.

    This is lexical normalization, not an alternative interpreter. The existing
    clause/operation owners still decide polarity, meaning and coverage.
    Unknown proper names, quantities, locations, negation markers, positive
    effect verbs and unscoped words are not inferred. Protected values have
    already been masked by the normalization owner.
    """
    from backend.services.mission_composition.interpretation.spelling import (
        SpellingCorrection,
        single_edit_candidates,
    )
    from backend.services.mission_composition.semantic_lattice.definitions import industry_lexical_terms

    # Not yet sufficient evidence to correct conditional or questioned scope.
    if "?" in text or conditional_observations(text):
        return text, []
    corrections: list[SpellingCorrection] = []
    cardinal = r"(?:[1-9]\d?|all|" + "|".join(CARDINAL_WORDS) + r")"
    word = r"(?P<word>[A-Za-z]{4,})"
    entities = (
        "company",
        "companies",
        "prospect",
        "prospects",
        "contact",
        "contacts",
        "record",
        "records",
        "lead",
        "leads",
        "business",
        "businesses",
    )
    fields = (*CRM_COMPANY_ATTRIBUTE_ALIASES, "services", "service")
    # Entry roles are independent of action registration. Positive verb
    # acquisition is restricted to read/review operations and their explicit
    # data source; effect-creating verbs cannot be acquired here.
    read_heads = ("read", "review", "inspect", "check", "list", "query", "retrieve", "search", "fetch")
    read_head_pattern = "(?:" + "|".join(read_heads) + ")"
    explicit_source = (
        r"(?:(?:unread|upcoming|my|our|the)\s+(?:emails?|messages?|mail|calendar(?:\s+events?)?)"
        r"|(?:[A-Za-z0-9]+\s+){0,4}(?:CRM|HubSpot|Salesforce)\s+(?:companies|records|contacts|prospects))"
    )

    def repair(value: str, pattern: str, vocabulary: tuple[str, ...], role: str, *, head: bool = False) -> str:
        def substitute(match: re.Match[str]) -> str:
            token = match["word"]
            # Never interpret proper-case or uppercase content as a typo;
            # sentence-initial read verbs are the sole capitalization exception.
            if not token.islower() and not (head and token.istitle()):
                return match.group()
            # Reject substitution-only candidates before uniqueness checking.
            # Calendar followed by an explicit event noun is a bounded exception.
            candidates = tuple(
                candidate
                for candidate in single_edit_candidates(token, vocabulary)
                if role == "calendar_source"
                or len(token) != len(candidate)
                or sum(left != right for left, right in zip(token.casefold(), candidate, strict=True)) != 1
            )
            if len(candidates) != 1:
                return match.group()
            replacement = candidates[0]
            if head and token.istitle():
                replacement = replacement.capitalize()
            corrections.append(SpellingCorrection(token, replacement, 0.95, "contextual." + role))
            a, b = match.span("word")
            return match.group()[: a - match.start()] + replacement + match.group()[b - match.start() :]

        return re.sub(pattern, substitute, value, flags=re.I)

    def correct_clause(clause: str) -> str:
        # A masked literal/identifier must not provide grammatical evidence.
        if "__PROT" in clause:
            return clause
        prefix = _NEGATIVE_LIST_PREFIX.match(clause.strip(" ,"))
        if prefix:
            # A coordinated restriction is atomic: commit no edit if its
            # established grammar cannot bind the entire corrected list.
            mark = len(corrections)
            candidate = repair(
                clause,
                r"(?:\bdo\s+not\s+|\bnever\s+|\b(?:and|or)\s+)"
                + word
                + r"(?=\s+(?:prospects?|leads?|companies|records|messages?|emails?|them)\b)",
                ("qualify", "score", "grade", "rank", "send"),
                "negative_operation",
            )
            candidate = repair(
                candidate,
                r"\b(?:send|qualify|score|grade|rank)\s+" + word + r"(?=\s*(?:$|,|\band\b|\bor\b))",
                (
                    "message",
                    "messages",
                    "email",
                    "emails",
                    "prospect",
                    "prospects",
                    "company",
                    "companies",
                    "record",
                    "records",
                    "lead",
                    "leads",
                ),
                "negative_operand",
            )
            if qualification_prohibition_spans(candidate) or _RELATED_OPERATION.fullmatch(
                candidate.strip()[prefix.end() :]
            ):
                return candidate
            del corrections[mark:]
            return clause

        # Do not infer positive operations or nouns inside assertion,
        # definition, reference, or uncertain negation language.
        if _REFERENCE_DIRECTIVE.search(clause) or constituent_roles(clause).role in {"assertion", "status_question"}:
            return clause
        if _NEGATION.search(clause) and not re.search(r"\bwithout\s+sending\s+them\b", clause, re.I):
            return clause
        clause = repair(
            clause,
            r"^\s*(?:please\s+)?" + word + r"(?=\s+" + explicit_source + r"\b)",
            read_heads,
            "read_operation",
            head=True,
        )
        if not re.match(
            r"^\s*(?:please\s+)?(?:"
            + read_head_pattern
            + r"|find|research|discover|draft|prepare|produce|provide|return)\b",
            clause,
            re.I,
        ):
            return clause
        # Entity slot: a quantified collection, not arbitrary name text.
        clause = repair(
            clause,
            r"^\s*(?:please\s+)?(?:"
            + read_head_pattern
            + r"|find|research|discover)\s+"
            + cardinal
            + r"\s+(?:[A-Za-z-]+\s+){0,4}?"
            + word
            + r"(?=\s*(?:$|,|\bin\b|\bfrom\b|\band\b|\bwith\b|\bwhose\b))",
            entities,
            "collection",
        )
        # Domain slot: only existing lattice aliases, immediately before a
        # quantified public collection; the following location is untouched.
        clause = repair(
            clause,
            r"^\s*(?:please\s+)?(?:find|research|discover|search)\s+"
            + cardinal
            + r"\s+"
            + word
            + r"(?=\s+(?:companies|businesses|prospects)\s+in\b)",
            industry_lexical_terms(),
            "industry",
        )
        # Source noun slots require read framing and explicit plural/temporal
        # context; no approximation of connector names.
        clause = repair(
            clause,
            r"^\s*(?:please\s+)?" + read_head_pattern + r"\s+(?:unread|my|our)\s+" + word + r"(?=\s*(?:$|\band\b|,))",
            ("email", "emails", "message", "messages", "mail"),
            "mail_source",
        )
        if re.match(r"^\s*(?:please\s+)?" + read_head_pattern + r"\b", clause, re.I):
            clause = repair(
                clause,
                r"(?:^\s*(?:please\s+)?"
                + read_head_pattern
                + r"\s+(?:upcoming\s+)?|\band\s+)"
                + word
                + r"(?=\s+events?\b)",
                ("calendar",),
                "calendar_source",
            )
        # Only existing result roles: attribute, evidence-state and summary
        # modifiers inside an already explicit output request. Their actual
        # semantics are determined by the native deliverable and lexical owners.
        clause = repair(
            clause,
            r"\b(?:produce|prepare|create|return|save|report|provide|identify)\s+(?:(?:a|only|the|any)\s+)?"
            + word
            + r"(?=\s+(?:reports?|results?|matches?|information|conflicts?)\b)",
            ("verified", "missing", "scheduling"),
            "result_modifier",
        )
        clause = repair(
            clause,
            r"\b(?:containing|including|with|identify\s+missing|compare\s+their)\s+" + word + r"(?=\s*(?:$|,|\band\b))",
            fields,
            "attribute",
        )
        clause = repair(
            clause,
            r"\band\s+" + word + r"(?=\s+(?:outstanding|pending|unresolved|open)\s+(?:requests?|action\s+items?)\b)",
            ("summarize", "summarise", "identify", "list", "extract"),
            "summary_operation",
        )
        clause = repair(
            clause,
            r"\b(?:identify|find|list|report)\s+(?:unresolved|outstanding|pending|open)\s+" + word + r"(?=\s*$)",
            ("commitment", "commitments", "request", "requests"),
            "summary_operand",
        )
        clause = repair(
            clause,
            r"(?:,\s*|\band\s+)" + word + r"(?=\s+their\s+(?:information|identity)\b)",
            ("verify",),
            "verification_operation",
        )
        # Drafting is explicitly requested already; infer only a bounded
        # message noun and split population noun within the existing relation.
        if re.match(r"^\s*(?:draft|prepare|write)\s+follow[- ]up\s+", clause, re.I):
            mark = len(corrections)
            candidate = repair(
                clause,
                r"\bfollow[- ]up\s+" + word + r"(?=\s+for\b)",
                ("message", "messages", "email", "emails", "draft", "drafts"),
                "draft_operand",
            )
            candidate = re.sub(
                r"\b(existing|stored|saved)\s+([a-z]{3,}) ([a-z]{2,})(?=\s+(?:without\s+sending\s+them)|\s*$)",
                lambda m: _join_population(m, corrections),
                candidate,
            )
            draft = re.split(r"\bwithout\s+sending\s+them\b", candidate, flags=re.I)[0].strip()
            if existing_prospect_followup_clause(draft):
                clause = candidate
            else:
                del corrections[mark:]
        return clause

    def _join_population(match: re.Match[str], observed: list[SpellingCorrection]) -> str:
        joined = match[2] + match[3]
        if joined not in ("prospects", "prospect"):
            return match.group()
        observed.append(SpellingCorrection(match[2] + " " + match[3], joined, 0.95, "contextual.population_boundary"))
        return match[1] + " " + joined

    parts: list[str] = []
    start = 0
    for boundary in _CLAUSE_BOUNDARY.finditer(text):
        parts.extend((correct_clause(text[start : boundary.start()]), boundary.group()))
        start = boundary.end()
    parts.append(correct_clause(text[start:]))
    return "".join(parts), corrections


def bind_fragment_relations(text: str) -> str:
    """Re-express a bounded set of explicit adjacent constituent roles.

    This is a lexical relation projection, not a second interpreter. Only a
    fully consumed collection/source, an explicit operation or deliverable,
    and unambiguous quantity/location may be reordered. All other input is
    returned unchanged. The versioned normalizer retains original text.
    """
    if (
        len(text) > 1200
        or quoted_spans(text)
        or conditional_observations(text)
        or reference_language_spans(text)
        or re.search(r"\?|https?://|@|__PROT|\b(?:if|except|unless|instead|either|maybe)\b", text, re.I)
    ):
        return text

    # Canonicalize an explicit negative nominal/gerund list, not arbitrary
    # unknown words after "no". No positive operation may be introduced.
    def negative_list(match: re.Match[str]) -> str:
        return "Do not qualify prospects or send messages"

    text = re.sub(
        r"\bno\s+(?:prospect qualification|qualifying prospects)\s+or\s+"
        r"(?:outbound messages|sending messages)\b",
        negative_list,
        text,
        flags=re.I,
    )
    # Bind an explicit result to its one named antecedent, including an
    # anaphoric determiner or review-for construction.
    mail_ref = re.fullmatch(
        r"(review|read|inspect)\s+unread\s+emails?\s+and\s+summari[sz]e\s+their\s+outstanding\s+requests[.]?",
        text,
        re.I,
    )
    if mail_ref:
        return "Review unread emails and summarize outstanding requests."
    joint_ref = re.fullmatch(
        r"(review|read|inspect)\s+both\s+emails?\s+and\s+calendar events(?:\s+together)?\s+for\s+unresolved commitments[.]?",
        text,
        re.I,
    )
    if joint_ref:
        return "Review emails and calendar events together to identify unresolved commitments."
    existing_ref = re.fullmatch(
        r"(inspect|review)\s+([a-z]+|[1-9]\d?)\s+existing CRM companies\s+for\s+missing information[.]?", text, re.I
    )
    if existing_ref and (existing_ref[2].isdigit() or CARDINAL_WORDS.get(existing_ref[2].lower(), 0) > 0):
        return f"Review {existing_ref[2].lower()} existing CRM companies and identify missing information."
    pieces = [part.strip() for part in re.split(r"[.;:]\s*", text.strip(" .;")) if part.strip()]
    if len(pieces) < 2 or len(pieces) > 8:
        return text
    counts = r"(?:[1-9]\d?|" + "|".join(k for k, v in CARDINAL_WORDS.items() if v > 0) + r")"
    city = r"[A-Z][a-z]+(?:[ -][A-Z][a-z]+){0,3}"
    from backend.services.mission_composition.semantic_lattice.definitions import industry_lexical_terms

    industries = "|".join(re.escape(i) for i in sorted(industry_lexical_terms(), key=len, reverse=True))
    # A location can occur on either side of the collection noun. A cardinal
    # can occur adjacent to the noun, at its end, or as its own constituent.
    collection = re.compile(
        rf"^(?:(?P<pre>(?!(?i:{counts})\b){city})\s+)?(?:(?P<count>(?i:{counts}))\s+)?"
        rf"((?P<industry>(?i:{industries})(?:\s+[a-z][a-z-]*){{0,2}}))\s+(?i:companies)"
        rf"(?:\s*,?\s*(?:in\s+)?(?P<post>(?!(?i:{counts})\b){city}))?"
        rf"(?:\s*,?\s*(?P<end>(?i:{counts})))?$"
    )
    city_token: str | None = None
    count_token: str | None = None
    market: str | None = None
    consumed = 0
    for part in pieces[:3]:
        match = collection.fullmatch(part)
        if match and market is None:
            names = [v for v in (match["pre"], match["post"]) if v]
            numbers = [v for v in (match["count"], match["end"]) if v]
            if len(names) > 1 or len(numbers) > 1 or (names and city_token) or (numbers and count_token):
                return text
            market = match["industry"]
            if re.search(r"\b(?:not|no|never|without|and|or|except)\b", market, re.I):
                return text
            city_token = names[0] if names else city_token
            count_token = numbers[0] if numbers else count_token
        elif re.fullmatch(city, part) and city_token is None and not re.fullmatch(counts, part, re.I):
            city_token = part
        elif (n := re.fullmatch(rf"(?:need\s+)?({counts})", part, re.I)) and count_token is None:
            count_token = n[1]
        else:
            break
        consumed += 1
        if market and city_token and count_token:
            break
    if market and city_token and count_token and consumed < len(pieces):
        tail = ". ".join(pieces[consumed:])
        scope = f"{count_token.lower()} {market} companies in {city_token}"
        # Explicit discovery verb with anaphoric binding to the only collection.
        # A verified market report is an existing explicit discovery deliverable.
        if re.fullmatch(
            r"(?:find|locate)(?: them)?(?:,?\s+(?:but\s+)?do not qualify prospects or send messages)?", tail, re.I
        ):
            rest = " Do not qualify prospects or send messages." if re.search(r"do not", tail, re.I) else ""
            return f"Find {scope}." + rest
        if re.fullmatch(r"find(?: them)?\. (?:do not|dont|don.t) qualify prospects or send messages", tail, re.I):
            return f"Find {scope}. Do not qualify prospects or send messages."
        if re.fullmatch(
            r"(?:find(?: them)?(?:\. | and | then ))?(?:need |produce |provide )?(?:a )?verified report\. websites and services",
            tail,
            re.I,
        ):
            return f"Find {scope} and produce a verified report containing websites and services."
        if re.fullmatch(
            r"find(?: them)?(?:,?\s+and|\s+then|\.)(?:\s+)save verified results to (?:the )?CRM", tail, re.I
        ):
            return f"Find {scope} and save verified results to the CRM."
        if re.fullmatch(
            r"(?:find(?: them)?(?:\. | and ))?report (?:only )?verified matches with websites(?: only)?", tail, re.I
        ):
            return f"Find {scope} and report only verified matches with websites."
        comparison = re.fullmatch(
            r"find(?: them)?,?\s+verify (?:their )?(?:information|info),?\s+compare (?:their )?services,?\s+(?:and )?recommend (?:the )?strongest match(?P<criterion> by breadth of verified services)?",
            tail,
            re.I,
        )
        if comparison:
            criterion = comparison["criterion"] or ""
            return f"Find {scope}, verify their information, compare their services and recommend the strongest match{criterion}."

    # A source or existing collection can be the first constituent. Match
    # its exact scope once; bind a following read and independently requested
    # result. No source, result, or scope modifier is inferred.
    crm = re.fullmatch(
        rf"(?:(?P<pre>{counts})\s+)?existing CRM companies(?:\s*,?\s+(?P<post>{counts}))?", pieces[0], re.I
    )
    if crm and bool(crm["pre"]) != bool(crm["post"]):
        count = (crm["pre"] or crm["post"]).lower()
        remainder = ". ".join(pieces[1:])
        if re.fullmatch(
            r"(?:review|inspect)(?: them)?(?:\. | for | and )(?:identify )?missing information", remainder, re.I
        ):
            return f"Review {count} existing CRM companies and identify missing information."
    source = pieces[0]
    rest = ". ".join(pieces[1:])
    if re.fullmatch(r"unread (?:emails?|messages?)", source, re.I) and re.fullmatch(
        r"(?:review|read|inspect)(?: them)?\. (?:summari[sz]e (?:their )?outstanding requests|outstanding requests\. summari[sz]e)",
        rest,
        re.I,
    ):
        return "Review unread emails and summarize outstanding requests."
    if re.fullmatch(r"upcoming calendar events", source, re.I) and re.fullmatch(
        r"(?:review|read|inspect)(?: them)?(?:\. | for )(?:identify scheduling conflicts|scheduling conflicts\. identify|scheduling conflicts)",
        rest,
        re.I,
    ):
        return "Review upcoming calendar events and identify scheduling conflicts."
    if re.fullmatch(
        r"(?:emails? (?:and|plus) calendar events|calendar events (?:and|plus) emails?)", source, re.I
    ) and re.fullmatch(
        r"(?:together,? )?review(?: together)?(?:\. | for )(?:identify )?unresolved commitments", rest, re.I
    ):
        return "Review emails and calendar events together to identify unresolved commitments."
    if re.fullmatch(r"existing prospects", source, re.I) and re.fullmatch(
        r"(?:draft follow-ups|follow-up drafts) only\. (?:do not|don.t) send(?: them)?", rest, re.I
    ):
        return "Draft follow-up messages for existing prospects without sending them."
    return text
