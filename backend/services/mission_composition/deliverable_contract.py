"""Typed user-requested deliverable semantics for mission composition.

This module interprets explicit output-field requests only. It does not select
jobs, grant authority, materialize artifacts, or execute work.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DeliverableFieldKey = Literal[
    "company_name",
    "website",
    "product_description",
    "business_information",
    "services",
    "qualification_evidence",
    "qualification_reasons",
    "qualification_dimensions",
    "disqualifiers",
    "recommended_next_action",
    "ajenda_relevance",
    "qualification_score",
    "research_summary",
    "income_opportunities",
    "supporting_evidence",
    "estimated_business_impact",
    "confidence",
    "missing_information",
    "sources",
    "drafts",
    "assumptions",
    "limitations",
    "source_url",
    "final_url",
    "title",
    "extracted_observations",
    "observation_timestamp",
    "browser_trace",
    "blocked_requests",
    "observation_satisfied",
    "expected_company",
    "expected_industry",
    "expected_location",
    "identity_status",
    "identity_evidence_urls",
    "identity_match_reasons",
    "identity_match_evidence",
    "identity_gaps",
    "revenue_amount",
    "revenue_currency",
    "revenue_source",
    "goal_status",
    "goal_confidence",
    "kpi_evaluations",
    "progress_gaps",
    "evidence_gaps",
    "evaluation_explanations",
    # RevOps stage/projection fields. These are descriptive artifact fields;
    # none confer provider or runtime authority.
    "crm_matches",
    "research_notes",
    "research_source",
    "research_status",
    "contacts",
    "enrichment_mode",
    "enrichment_real",
    "draft_artifact_id",
    "draft_recipient",
    "draft_subject",
    "recipient_bound",
    "crm_record_id",
    "record_operation",
    "readback_verified",
    "pipeline_status",
    "pipeline_source",
    "pipeline_data",
]


class DeliverableFieldRequirement(BaseModel):
    """One explicit field the user requires in the final deliverable."""

    model_config = ConfigDict(extra="forbid")

    field_key: DeliverableFieldKey
    source_text: str = Field(min_length=1, max_length=500)
    required: bool = True


MAX_DELIVERABLE_ITEMS = 30
DELIVERABLE_CAPACITY_PREFIX = "Deliverable representation capacity exceeded:"


class DeliverableRequest(BaseModel):
    """Typed composition-time output contract; never execution authority."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    kind: Literal["revops_report"] = "revops_report"
    scope: Literal["per_prospect", "mission"]
    fields: tuple[DeliverableFieldRequirement, ...] = Field(default=(), max_length=MAX_DELIVERABLE_ITEMS)
    unresolved_items: tuple[str, ...] = Field(default=(), max_length=MAX_DELIVERABLE_ITEMS)
    score_min: int | None = Field(default=None, ge=0, le=100)
    score_max: int | None = Field(default=None, ge=0, le=100)
    grants_execution_authority: Literal[False] = False

    @model_validator(mode="after")
    def validate_score_range(self) -> DeliverableRequest:
        if (self.score_min is None) != (self.score_max is None):
            raise ValueError("deliverable score range requires both minimum and maximum")
        if self.score_min is not None and self.score_max is not None and self.score_min >= self.score_max:
            raise ValueError("deliverable score minimum must be less than maximum")
        return self

    @property
    def fully_understood(self) -> bool:
        return bool(self.fields) and not self.unresolved_items


_DELIVERABLE_SENTENCE = re.compile(
    r"(?P<prefix>for\s+each\s+(?:prospect|company|lead)[^.!?]{0,80}?\b(?:provide|return|include)\b|"
    r"\b(?:produce|prepare|create)\b[^.!?]{0,60}?\breport\b\s+(?:containing|with|including)\b|"
    r"\b(?:provide|return|include)\b)(?P<body>[^.!?]{1,1600})",
    re.IGNORECASE,
)
_EXPANDED_DELIVERABLE_SENTENCE = re.compile(
    r"(?P<prefix>for\s+each\s+(?:prospect|company|lead)[^.!?]{0,80}?\b(?:provide|return|include)\b|"
    r"\b(?:produce|prepare|create)\b[^.!?]{0,60}?\b(?:report|briefing|summary)\b\s+(?:containing|with|including)\b|"
    r"\b(?:provide|return|include)\b)(?P<body>[^.!?]{1,1600})",
    re.I,
)
# Alternative negative-output expressions. Restrict this to known field phrases
# at the output owner rather than globally classifying 'exclude' as no action.
_REFINED_DELIVERABLE_SENTENCE = re.compile(
    r"(?P<prefix>for\s+each\s+(?:prospect|company|lead)[^.!?]{0,80}?\b(?:provide|return|include|tell\s+me|list)\b|"
    r"\b(?:produce|prepare|create|provide)\b[^.!?]{0,60}?\b(?:report|briefing|summary)\b\s+(?:containing|with|including)\b|"
    r"\b(?:provide|return|include|list)\b)(?P<body>[^.!?]{1,1600})",
    re.I,
)
_BOUNDARY_DELIVERABLE_SENTENCE = re.compile(
    r"(?P<prefix>for\s+each\s+(?:prospect|company|lead)[^.!?]{0,80}?\b(?:provide|return|include|tell\s+me|list|summari[sz]e)\b|"
    r"\b(?:produce|prepare|create|provide)\b[^.!?]{0,60}?\b(?:report|briefing|summary)\b\s+(?:containing|with|including)\b|"
    r"\b(?:provide|return|include|list|summari[sz]e)\b)(?P<body>[^.!?]{1,1600})",
    re.I,
)
_WEBSITE_FIELD = re.compile(
    r"^(?:(?:the|their|official|verified|available|stored|company|prospect)\s+)*(?:websites?|urls?|web\s+addresses?)$",
    re.I,
)
_REFINED_OUTPUT_EXCLUSION = re.compile(
    r"\b(?:omit|exclude|leave\s+out|without)\b|(?:^|,\s*|\s+)\bnot\b(?!\s+(?:only|just)\b)|^\s*no\s+", re.I
)
_OUTPUT_DOUBLE_NEGATIVE = re.compile(
    r"^\s*(?:do\s+not|don['\u2019]?t|never)\s+(?:omit|exclude|leave\s+out)\s+(?P<body>.+)$", re.I
)
_OUTPUT_TRAILING_CONTEXT = re.compile(r"\s+(?:from|in)\s+(?:the\s+)?(?:report|briefing|summary)\s*$", re.I)
_OUTPUT_EXCLUSION = re.compile(r"\b(?:omit|exclude|leave\s+out)\b", re.I)
_EXPANDED_FIELD_PATTERNS: tuple[tuple[DeliverableFieldKey, tuple[str, ...]], ...] = (
    (
        "company_name",
        (r"\b(?:the\s+)?names?\s+of\s+(?:the\s+)?(?:companies|prospects|accounts)\b", r"^(?:their\s+)?names?$"),
    ),
    ("business_information", (r"\b(?:business|company)\s+(?:information|details|profiles?)\b",)),
    ("services", (r"\bservices?(?:\s+(?:offered|provided))?\b",)),
    ("website", (r"\bweb\s+addresses?\b",)),
)
_REFINED_FIELD_PATTERNS: tuple[tuple[DeliverableFieldKey, tuple[str, ...]], ...] = (
    (
        "company_name",
        (r"^(?:the\s+)?names?\s+of\s+(?:the\s+)?(?:companies|prospects|accounts)$", r"^(?:their\s+)?names?$"),
    ),
    (
        "business_information",
        (r"^(?:(?:the|their|available|stored|existing)\s+)*(?:business|company)\s+(?:information|details|profiles?)$",),
    ),
    (
        "services",
        (
            r"^(?:(?:the|their|available|stored)\s+)*services?(?:\s+(?:offered|provided))?$",
            r"^what\s+services?\s+(?:it|they|the\s+company)\s+(?:offers?|provides?)$",
        ),
    ),
    ("website", (r"^(?:(?:the|their|official)\s+)*web\s+addresses?$",)),
)
_LEGACY_DELIVERABLE_SENTENCE = re.compile(
    r"(?P<prefix>for\s+each\s+(?:prospect|company|lead)[^.!?]{0,80}?\b(?:provide|return|include)\b|"
    r"\b(?:provide|return|include)\b)(?P<body>[^.!?]{1,1600})",
    re.IGNORECASE,
)
_SCORE_RANGE = re.compile(r"\b(?:from\s+)?(?P<minimum>\d{1,2})\s*(?:to|[-\u2013])\s*(?P<maximum>\d{1,2})\b")
_TRAILING_PURPOSE = re.compile(r"\s+for\s+(?:review|approval|the\s+user)\s*$", re.IGNORECASE)

_FIELD_PATTERNS: tuple[tuple[DeliverableFieldKey, tuple[str, ...]], ...] = (
    ("company_name", (r"\bcompany\s+names?\b", r"\bprospect\s+names?\b")),
    ("expected_company", (r"\bexpected\s+company\b", r"\bcompany\s+being\s+verified\b")),
    ("expected_industry", (r"\bexpected\s+industry\b", r"\bdeclared\s+industry\b")),
    ("expected_location", (r"\bexpected\s+location\b", r"\bdeclared\s+location\b")),
    ("identity_status", (r"\bidentity\s+status\b", r"\bverification\s+status\b")),
    ("identity_evidence_urls", (r"\bidentity\s+evidence\s+(?:urls?|links?)\b", r"\bidentity\s+sources?\b")),
    ("identity_match_reasons", (r"\bidentity\s+match\s+reasons?\b", r"\bidentity\s+evidence\s+reasons?\b")),
    ("identity_match_evidence", (r"\bidentity\s+match\s+evidence\b", r"\bverification\s+evidence\s+details?\b")),
    ("identity_gaps", (r"\bidentity\s+gaps?\b", r"\bverification\s+gaps?\b")),
    ("source_url", (r"\bsource\s+url\b", r"\bsource\s+page\s+url\b")),
    # Browser observation fields must precede the broad prospect ``url`` rule.
    # Otherwise "final URL" is misclassified as a prospect website.
    ("final_url", (r"\bfinal\s+url\b", r"\bredirected\s+url\b")),
    ("title", (r"\bpage\s+title\b", r"\btitle\s+of\s+the\s+page\b", r"^the\s+title$", r"^title$")),
    (
        "extracted_observations",
        (
            r"\bvisible\s+(?:page\s+)?text\b",
            r"\bobserved\s+page\s+content\b",
            r"\bextracted\s+(?:page\s+)?text\b",
            r"\bextracted\s+observations?\b",
            r"\bextracted\s+content\b",
        ),
    ),
    (
        "observation_timestamp",
        (
            r"\bobservation\s+timestamp\b",
            r"\btime(?:stamp)?\s+of\s+observation\b",
            r"\bobserved\s+at\b",
        ),
    ),
    ("browser_trace", (r"\bbrowser\s+(?:step\s+)?trace\b", r"\bnavigation\s+trace\b")),
    (
        "blocked_requests",
        (
            r"\bblocked[- ]requests?\b",
            r"\bblocked\s+request\s+list\b",
            r"\bnetwork\s+blocks?\b",
        ),
    ),
    (
        "observation_satisfied",
        (
            r"\bobservation\s+(?:was\s+)?satisfied\b",
            r"\bwhether\s+the\s+observation\s+(?:was\s+)?satisfied\b",
            r"\bsatisfaction\s+of\s+the\s+observation\b",
        ),
    ),
    ("website", (r"\bwebsites?\b", r"\bcompany\s+urls?\b", r"\burls?\b")),
    (
        "product_description",
        (
            r"\bwhat\s+(?:it|the\s+company)\s+sells\b",
            r"\bproduct\s+description\b",
            r"\bdescription\s+of\s+what\s+(?:it|the\s+company)\s+sells\b",
        ),
    ),
    (
        "qualification_evidence",
        (
            r"\bevidence\s+used\s+to\s+qualify\b",
            r"\bqualification\s+evidence\b",
            r"\bevidence\s+for\s+qualification\b",
        ),
    ),
    (
        "qualification_reasons",
        (
            r"\bqualification\s+reasons?\b",
            r"\breasons?\s+for\s+qualification\b",
            r"^reasons?$",
        ),
    ),
    (
        "qualification_dimensions",
        (r"\bqualification\s+dimensions?\b", r"\bscoring\s+dimensions?\b"),
    ),
    ("disqualifiers", (r"\bdisqualifiers?\b", r"\bdisqualification\s+reasons?\b")),
    (
        "recommended_next_action",
        (r"\brecommended\s+next\s+actions?\b", r"\bnext\s+actions?\b"),
    ),
    (
        "ajenda_relevance",
        (
            r"\bwhy\s+ajenda(?:\s+ai)?\s+(?:may\s+be|is|could\s+be)\s+relevant\b",
            r"\bajenda(?:\s+ai)?\s+relevance\b",
            r"\bwhy\s+ajenda(?:\s+ai)?\s+may\s+help\b",
        ),
    ),
    (
        "qualification_score",
        (r"\bqualification\s+scores?\b", r"\bprospect\s+scores?\b", r"\bscored\s+records?\b"),
    ),
    ("research_summary", (r"\bthe\s+research\b", r"\bresearch\s+summary\b", r"^research$")),
    ("income_opportunities", (r"\b(?:income|revenue|business)?\s*opportunities?\b",)),
    ("supporting_evidence", (r"\bsupporting\s+evidence\b", r"\bevidence\s+used\b")),
    (
        "estimated_business_impact",
        (r"\bestimated\s+(?:business\s+)?impact\b", r"\bexpected\s+(?:business\s+)?impact\b"),
    ),
    ("goal_status", (r"\b(?:goal\s+)?evaluation\s+status\b", r"\bgoal\s+status\b", r"\bprogress\s+status\b")),
    ("confidence", (r"\bconfidence\b", r"\bconfidence\s+level\b")),
    ("goal_confidence", (r"\bgoal\s+confidence\b",)),
    ("kpi_evaluations", (r"\bkpi\s+evaluations?\b", r"\bkey\s+performance\s+indicator\s+evaluations?\b")),
    ("progress_gaps", (r"\bprogress\s+gaps?\b",)),
    ("evidence_gaps", (r"\bevidence\s+gaps?\b",)),
    ("crm_matches", (r"\bcrm\s+matches?\b", r"\bcrm\s+match\s+records?\b")),
    ("research_notes", (r"\bresearch\s+notes?\b",)),
    ("research_source", (r"\bresearch\s+source\b",)),
    ("research_status", (r"\bresearch\s+status\b",)),
    ("contacts", (r"\bcontacts?\b", r"\benriched\s+contacts?\b")),
    ("enrichment_mode", (r"\benrichment\s+mode\b",)),
    ("enrichment_real", (r"\benrichment\s+(?:is\s+)?real\b", r"\breal\s+enrichment\b")),
    ("draft_artifact_id", (r"\bdraft\s+artifact\s+id\b",)),
    ("draft_recipient", (r"\bdraft\s+recipient\b",)),
    ("draft_subject", (r"\bdraft\s+subject\b",)),
    ("recipient_bound", (r"\brecipient\s+bound\b",)),
    ("crm_record_id", (r"\bcrm\s+record\s+ids?\b",)),
    ("record_operation", (r"\brecord\s+operation\b",)),
    ("readback_verified", (r"\breadback\s+(?:was\s+)?verified\b", r"\breadback\s+verification\b")),
    ("pipeline_status", (r"\bpipeline\s+status\b",)),
    ("pipeline_source", (r"\bpipeline\s+source\b",)),
    ("pipeline_data", (r"\bpipeline\s+data\b",)),
    ("evaluation_explanations", (r"\bevaluation\s+explanations?\b", r"\bexplanations?\b")),
    ("missing_information", (r"\bmissing\s+information\b", r"\binformation\s+gaps?\b")),
    ("sources", (r"\bsources?\b", r"\bcitations?\b", r"\bsource\s+links?\b")),
    ("drafts", (r"\bdrafts?\b", r"\bpersonalized\s+drafts?\b")),
    ("assumptions", (r"\bassumptions?\b",)),
    ("limitations", (r"\blimitations?\b",)),
)


_LEGACY_FIELD_OVERRIDES: dict[str, tuple[str, ...]] = {
    "company_name": ("\\bcompany\\s+name\\b", "\\bprospect\\s+name\\b"),
    "website": ("\\bwebsite\\b", "\\bcompany\\s+url\\b", "\\burl\\b"),
    "sources": ("\\bsources?\\b", "\\bcitations?\\b"),
}


def _field_key(
    item: str, *, legacy: bool = False, expanded: bool = False, refined: bool = False, strict: bool = False
) -> DeliverableFieldKey | None:
    normalized = " ".join(item.strip().lower().split())
    if refined and not legacy:
        normalized = re.sub(r"^(?:only|just)\s+", "", normalized)
        normalized = _OUTPUT_TRAILING_CONTEXT.sub("", normalized)
    for field_key, patterns in (
        *_FIELD_PATTERNS,
        *((_REFINED_FIELD_PATTERNS if refined else _EXPANDED_FIELD_PATTERNS) if expanded and not legacy else ()),
    ):
        if strict and not legacy and field_key == "website":
            if _WEBSITE_FIELD.fullmatch(normalized):
                return field_key
            continue
        applicable = _LEGACY_FIELD_OVERRIDES.get(field_key, patterns) if legacy else patterns
        if any(re.search(pattern, normalized, flags=re.IGNORECASE) for pattern in applicable):
            return field_key
    return None


def _split_requested_items(body: str) -> list[str]:
    cleaned = _TRAILING_PURPOSE.sub("", body.strip(" ,;:"))
    items: list[str] = []
    for part in re.split(r"\s*,\s*|\s+and\s+", cleaned, flags=re.IGNORECASE):
        normalized = re.sub(r"^(?:and|or)\s+", "", part.strip(" ,;:"), flags=re.IGNORECASE)
        if normalized:
            items.append(normalized)
    return items


def extract_deliverable_request(
    text: str,
    *,
    legacy: bool = False,
    expanded: bool = True,
    refined: bool = True,
    strict: bool = True,
    bounded: bool = True,
    conditional_references: bool = True,
) -> DeliverableRequest | None:
    """Extract an explicit RevOps deliverable list without inventing unsupported fields."""

    # Contracts are imported by the interpretation package's eager exports.
    # Acquire the existing lexical observation only when extraction is called.
    from backend.services.mission_composition.interpretation.lexical import (
        partition_clause_polarity,
        without_verified_result_reference,
    )

    if conditional_references and bounded and strict and not legacy:
        text = without_verified_result_reference(text)
    excluded: list[tuple[DeliverableFieldKey | None, str]] = []
    if legacy:
        match = _LEGACY_DELIVERABLE_SENTENCE.search(text)
        matches = [match] if match is not None else []
    else:
        positive, negative = partition_clause_polarity(text, quantity_aware=strict and not legacy)
        pattern = (
            (
                _BOUNDARY_DELIVERABLE_SENTENCE
                if strict
                else _REFINED_DELIVERABLE_SENTENCE
                if refined
                else _EXPANDED_DELIVERABLE_SENTENCE
            )
            if expanded
            else _DELIVERABLE_SENTENCE
        )
        if expanded and refined:
            # The shared lexical owner handles ordinary negation. Output-specific
            # double negatives and bare field exclusions are reconciled here.
            kept_negative = []
            for clause in negative:
                doubled = _OUTPUT_DOUBLE_NEGATIVE.fullmatch(clause)
                marker = _REFINED_OUTPUT_EXCLUSION.match(clause)
                body = _OUTPUT_TRAILING_CONTEXT.sub(
                    "", doubled.group("body") if doubled else clause[marker.end() :] if marker else ""
                )
                items = _split_requested_items(body)
                if items and all(_field_key(item, expanded=True, refined=True, strict=strict) for item in items):
                    if doubled:
                        positive.append("Include " + body)
                    elif marker:
                        excluded.extend(
                            (_field_key(item, expanded=True, refined=True, strict=strict), item) for item in items
                        )
                    else:
                        kept_negative.append(clause)
                else:
                    kept_negative.append(clause)
            negative = kept_negative
        if expanded:
            # Recognize alternative exclusion verbs only when they name output fields.
            # Unknown exclusion wording stays in the ordinary clause coverage path.
            retained = []
            for clause in positive:
                marker = (_REFINED_OUTPUT_EXCLUSION if refined else _OUTPUT_EXCLUSION).search(clause)
                items = _split_requested_items(clause[marker.end() :]) if marker else []
                if (
                    marker
                    and items
                    and all(_field_key(item, expanded=True, refined=refined, strict=strict) for item in items)
                ):
                    excluded.extend(
                        (_field_key(item, expanded=True, refined=refined, strict=strict), item) for item in items
                    )
                    if clause[: marker.start()].strip(" ,"):
                        retained.append(clause[: marker.start()].strip(" ,"))
                else:
                    retained.append(clause)
            positive = retained
        matches = [match for clause in positive for match in pattern.finditer(clause)]
        if refined and expanded:
            # 'List' can name a retrieval operation, not an output field list.
            # Admit it here only when every item names a known field.
            matches = [
                match
                for match in matches
                if not match.group("prefix")
                .lower()
                .endswith(("list", "summarize", "summarise") if strict else ("list",))
                or all(
                    _field_key(item, expanded=True, refined=True, strict=strict)
                    for item in _split_requested_items(match.group("body"))
                )
            ]
        for clause in negative:
            for match in pattern.finditer(clause):
                excluded.extend(
                    (_field_key(item, expanded=expanded, refined=refined, strict=strict), item)
                    for item in _split_requested_items(match.group("body"))
                )
    if not matches and not excluded:
        return None

    prefix = matches[0].group("prefix") if matches else ""
    body = ", ".join(match.group("body") for match in matches)
    scope: Literal["per_prospect", "mission"] = "per_prospect" if "for each" in prefix.lower() else "mission"
    fields: list[DeliverableFieldRequirement] = []
    unresolved: list[str] = []
    seen: set[str] = set()
    for match in matches[1:]:
        if scope == "mission" and "for each" in match.group("prefix").lower():
            unresolved.append("Mixed deliverable scopes require separate representation")
            break
    for item in _split_requested_items(body):
        field_key = _field_key(item, legacy=legacy, expanded=expanded, refined=refined, strict=strict)
        if field_key is None:
            unresolved.append(item[:500])
            continue
        if field_key in seen:
            continue
        seen.add(field_key)
        fields.append(DeliverableFieldRequirement(field_key=field_key, source_text=item[:500]))

    # Identity missions commonly shorten the final list to ``evidence URLs``
    # and ``match reasons`` after already naming identity fields.  Resolve
    # those unambiguous aliases only in that identity context; keep them
    # unresolved for general research requests where ``evidence`` could mean
    # a different artifact projection.
    identity_context = bool(
        seen.intersection(
            {
                "expected_company",
                "expected_industry",
                "expected_location",
                "identity_status",
                "identity_gaps",
                "identity_match_evidence",
            }
        )
    )
    if identity_context and unresolved:
        identity_aliases: dict[str, DeliverableFieldKey] = {
            "evidence urls": "identity_evidence_urls",
            "evidence links": "identity_evidence_urls",
            "match reasons": "identity_match_reasons",
        }
        remaining_unresolved: list[str] = []
        for item in unresolved:
            alias_key = identity_aliases.get(" ".join(item.lower().split()))
            if alias_key is None or alias_key in seen:
                remaining_unresolved.append(item)
                continue
            seen.add(alias_key)
            fields.append(DeliverableFieldRequirement(field_key=alias_key, source_text=item[:500]))
        unresolved = remaining_unresolved
        requested_order = {
            " ".join(item.lower().split()): index for index, item in enumerate(_split_requested_items(body))
        }
        fields.sort(
            key=lambda field: requested_order.get(" ".join(field.source_text.lower().split()), len(requested_order))
        )

    # "scored records with ..." names the score and then additional fields in
    # the same clause; preserve both typed requirements instead of letting the
    # first matching phrase hide the score.
    if "qualification_score" not in seen and re.search(r"\bscored\s+records?\b", body, flags=re.IGNORECASE):
        seen.add("qualification_score")
        fields.insert(0, DeliverableFieldRequirement(field_key="qualification_score", source_text="scored records"))

    score_min: int | None = None
    score_max: int | None = None
    if "qualification_score" in seen:
        score_match = _SCORE_RANGE.search(body)
        if score_match is not None:
            score_min = int(score_match.group("minimum"))
            score_max = int(score_match.group("maximum"))

    # The current output contract has no typed exclusion field. Preserve
    # that representational limitation explicitly; never turn a negative
    # clause into a positive requirement or silently claim it is enforced.
    for key, item in excluded:
        if key in seen:
            note = f"Conflicting deliverable requirement: {key}"
        else:
            note = f"Excluded deliverable field not representable: {key or item}"[:500]
        if note not in unresolved:
            unresolved.append(note)
    if bounded:
        unresolved = list(dict.fromkeys(unresolved))
        if len(fields) > MAX_DELIVERABLE_ITEMS or len(unresolved) > MAX_DELIVERABLE_ITEMS:
            note = (
                f"{DELIVERABLE_CAPACITY_PREFIX} "
                f"{len(fields)} distinct recognized fields and {len(unresolved)} unresolved items; "
                "restate the complete mission within the supported output contract."
            )
            fields = fields[:MAX_DELIVERABLE_ITEMS]
            unresolved = [note, *unresolved[: MAX_DELIVERABLE_ITEMS - 1]]
    if not fields and not unresolved:
        return None
    return DeliverableRequest(
        scope=scope,
        fields=tuple(fields),
        unresolved_items=tuple(unresolved),
        score_min=score_min,
        score_max=score_max,
    )
