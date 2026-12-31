"""Deterministic plain-language → MissionIntent interpreter.

Emits canonical outcome IDs, structured quantity / send policy, and restatement
requirements. Does not select actions, grant credentials, or queue work.

Each compose submit is a standalone raw instruction — no client fragment merge.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from typing import Any

from backend.services.mission_composition.ability_vocab import (
    match_outcome_phrases,
    phrase_maps_to_outcome,
)
from backend.services.mission_composition.connector_capabilities import restatement_for_deferred_op
from backend.services.mission_composition.contracts import (
    CANONICAL_OUTCOMES,
    INTERPRETER_VERSION,
    MAX_INTERPRETATION_EVIDENCE,
    CanonicalOutcome,
    Clarification,
    Contradiction,
    InterpretationEvidence,
    InterpretedClause,
    MissionIntent,
    ProvenanceSource,
    SendPolicy,
    StructuredPolicy,
    SuccessCriterion,
    TargetEntity,
)
from backend.services.mission_composition.deliverable_contract import extract_deliverable_request
from backend.services.mission_composition.interpretation.feedback_contract import (
    FeedbackProvider,
    qualification_concept_terms,
    qualification_terms_for_selection,
)
from backend.services.mission_composition.interpretation.fuzzy import fuzzy_outcome_candidates
from backend.services.mission_composition.interpretation.lexical import (
    CARDINAL_WORDS,
    calendar_conflict_summary_clause,
    calendar_write_exclusion_observations,
    classify_lexical_frame,
    comparison_observations,
    conditional_occurrences,
    conditional_predicate_evidence,
    constituent_roles,
    contact_destination_requested,
    crm_collection_observation,
    crm_collection_scope_missing,
    directive_text,
    event_graph_evidence,
    existing_prospect_followup_clause,
    explicit_named_crm_request,
    explicit_ordering_scope,
    joint_commitment_requested,
    joint_commitment_summary_clause,
    joint_mail_calendar_read,
    learned_source_terms,
    learned_temporal_observations,
    literal_identifier_reference,
    mail_request_summary_clause,
    operational_positive_spans,
    partition_clause_polarity,
    qualification_prohibition_observations,
    qualification_prohibition_spans,
    quoted_evidence_values,
    quoted_spans,
    reference_language_spans,
    send_exclusion_observations,
    source_assertion,
    source_first_internal_retrieval,
    source_read_observations,
    source_relation_spans,
    temporal_evidence_values,
    temporal_observations,
    temporal_source_overrides,
    uncertain_negative_operations,
    unresolved_negative_evaluation_operands,
    unresolved_read_order_scope,
    verified_market_report_observation,
    verified_result_selection,
    without_verified_result_reference,
)
from backend.services.mission_composition.interpretation.normalize import normalize_interpretation_source
from backend.services.mission_composition.semantic_lattice.definitions import SemanticSelection, normalize_concept_text
from backend.services.mission_composition.semantic_lattice.resolver import build_semantic_selection
from backend.services.mission_composition.service_comparison import (
    comparison_clause,
    explicit_service_breadth_requested,
    recommendation_clause,
    requested_service_report,
    service_comparison_requested,
    strongest_match_requested,
)

_COMPONENTS_ACTIVE = ("regex_core", "ability_vocab")

_SEND_PATTERNS = (
    r"\bsend\b",
    r"\bsending\b",
    r"\bdeliver\b",
    r"\bdispatch\b",
    r"\bmail them\b",
)
_NO_SEND_PATTERNS = (
    r"before anything is sent",
    r"do not send",
    r"don't send",
    r"dont send",
    r"without sending",
    r"bring them to me",
    r"review before",
    r"draft only",
    r"prepare drafts",
    r"no send",
    r"nothing should be sent",
    r"\b(?:forbid|forbids|forbidden|prohibit|prohibits|prohibited)\b[^.!?]{0,80}\bsend(?:ing)?\b",
    # Covers coordinated prohibitions such as “Do not browse, contact anyone,
    # send email, or perform any external action.” Clause splitting must not
    # turn the later list items into authorized actions.
    r"\b(?:do not|don't|dont|never)\b[^.!?]{0,180}\bsend(?:ing)?\b",
)
_CONDITIONAL_SEND_PATTERNS = (
    r"send only after",
    r"after (?:i |my )?approv",
    r"once (?:i |you )?approv",
    r"until (?:i |you )?approv",
    r"hold until",
    r"nothing goes out without",
)
_SEND_CONTRADICTION_PATTERNS = (
    r"\bsend\b[^.;]{0,64}\b(?:but|however)\b[^.;]{0,32}\b(?:do not|don't|dont|never)\s+send\b",
    r"\b(?:do not|don't|dont|never)\s+send\b[^.;]{0,64}\b(?:but|however)\b[^.;]{0,32}\bsend\b",
    r"\bsend(?:ing)?\b[^.!?]{0,160}[.!?][^.!?]{0,80}\b(?:do not|don't|dont|never)\s+send\b",
    r"\b(?:do not|don't|dont|never)\s+send\b[^.!?]{0,160}[.!?][^.!?]{0,80}\bsend(?:ing)?\b",
)
_DRAFT_PATTERNS = (
    r"\bdraft\b",
    r"\bdrafts\b",
    r"introduction",
    r"outreach",
    r"personalized",
)
_QUALIFY_PATTERNS = (
    r"\bqualify\b",
    r"strong prospects",
    r"identify .* prospects",
    r"best (?:leads|prospects)",
    r"\bbest\b[^.!?]{0,40}\b(?:companies|businesses|services|options)\b",
    # Score/rank/rate only when aimed at prospects/leads/competitors (not reports/rates).
    r"\bscore(?:s|d|ing)?\s+(?:them|these|those|it|the\s+(?:prospects?|leads?|competitors?))\b",
    r"\bscore(?:s|d|ing)?\s+the\b[^.!?]{0,60}\b(?:prospects?|leads?|competitors?)\b",
    r"\brank(?:s|ed|ing)?\s+(?:them|these|those|the\s+(?:strongest|best|prospects?|leads?|competitors?))\b",
    r"\brank(?:s|ed|ing)?\s+the\b[^.!?]{0,60}\b(?:prospects?|leads?|competitors?)\b",
    r"\brank(?:s|ed|ing)?\b[^.!?]{0,80}\b(?:companies|accounts?|records?)\b",
    r"\brate(?:s|d|ing)?\s+(?:them|these|those|the\s+(?:prospects?|leads?|competitors?))\b",
    r"\brate(?:s|d|ing)?\s+the\b[^.!?]{0,60}\b(?:prospects?|leads?|competitors?)\b",
    r"\bgrade(?:s|d|ing)?\s+(?:them|these|those|the\s+(?:prospects?|leads?|competitors?))\b",
    r"\bgrade(?:s|d|ing)?\s+the\b[^.!?]{0,60}\b(?:prospects?|leads?|competitors?)\b",
    r"\btop (?:leads?|prospects?)\b",
    r"\btop (?:three|five)\b",
    r"\bstrongest (?:leads?|prospects?|competitors?)\b",
    r"\bpick the (?:strongest|best)\b",
    r"\bchoose (?:the )?(?:strongest|best)(?:\s+\w+)?\b",
)
_RESEARCH_PATTERNS = (
    r"\bresearch\b",
    r"\bresearch\b[^.!?]{0,120}\b(?:ajenda\s+)?internal\s+crm\s+records?\b",
    r"\bfind\b",
    r"\bdiscover\b",
    r"companies in",
    r"prospects",
    r"competitors?",
    r"competors?",
)
# A direct record-read request must not be mistaken for market discovery merely
# because the records are scoped to prospects or a market.  Source-qualified
# research ("research ... from CRM") remains distinct and is handled below.
_DIRECT_CRM_RECORD_READ = re.compile(
    r"\b(?:read|review|inspect|list|query|summari[sz]e)\b"
    r"[^.!?]{0,80}\b(?:approved\s+)?(?:hubspot\s+)?crm\s+records?\b",
    re.IGNORECASE,
)
_LOCATION_TRAILING_STOP = re.compile(
    r"\s+\b(?:"
    r"please\s+do\s+not|do\s+not|dont|don't|never|without|"
    r"identify|find|discover|and|with|for|to|that|who|which|"
    r"strong|best|top|draft|enrich|qualify|send|prepare|score|rank|"
    r"prospects?|competitors?|competors?|leads?|using|from|against|return|produce|provide|"
    r"scores?|reasons?"
    r")\b",
    re.IGNORECASE,
)
_LOCATION_SENTENCE_BOUNDARY = re.compile(r"[.!?]\s+(?=[A-Z])")
_LOCATION_ABBREVIATIONS = frozenset({"st", "mt", "ft", "dr", "mr", "mrs", "ms"})
_ENRICH_PATTERNS = (
    r"\benrich(?:es|ed|ing|ment)?\b",
    r"\benrich (?:the )?(?:leads?|contacts?|prospects?)\b",
)
_OBSERVE_CONTACT_PATTERNS = (
    r"observe (?:public )?contact evidence",
    r"contact details",
    r"contact info(?:rmation)?",
    r"collect (?:contact|email|phone)",
    r"gather (?:contact|email|phone)",
    r"return (?:the )?(?:contact|email|phone)",
    r"find (?:emails?|phone numbers?)",
    r"look up (?:emails?|phone numbers?|contact info)",
)
_EMAIL_READ_PATTERNS = (
    # Require Gmail/inbox context — bare "email/message" often means CRM fields.
    r"\b(?:check|read|search|list|show)\b.{0,48}\b(?:gmail|inbox)\b",
    r"\b(?:gmail|inbox)\b.{0,48}\b(?:unread|recent|replies?|messages?|emails?)\b",
    r"\b(?:check|read|search|list|show)\s+my\s+(?:emails?|messages?)\b",
)
_CRM_READ_PATTERNS = (
    r"\b(?:check|read|search|query|list|show|summarize|find|look up)\b[^.!?]{0,48}\b(?:hubspot|crm)\b",
    r"\b(?:hubspot|crm)\b[^.!?]{0,48}\b(?:records?|contacts?|companies|deals?|pipeline)\b",
)
_INTERNAL_CRM_READ_PATTERNS = (
    # Internal CRM review is a local record read. Keep it distinct from
    # connector reads so Ajenda does not route it through HubSpot research.
    r"\b(?:review|inspect|summarize|compare|rank)\b[^.!?]{0,120}\b(?:ajenda(?:['\u2019]s)?\s+crm|ajenda\s+internal\s+crm|internal\s+(?:ajenda\s+)?crm)\b",
    r"\b(?:ajenda(?:['\u2019]s)?\s+crm|ajenda\s+internal\s+crm|internal\s+(?:ajenda\s+)?crm)\b[^.!?]{0,100}\b(?:records?|companies|contacts?|deals?|pipeline)\b",
    r"\b(?:review|inspect|summarize|compare|rank)\b[^.!?]{0,120}\b(?:ajenda(?:['\u2019]s)?\s+internal\s+records?|internal\s+records?)\b",
    r"\b(?:find|search|research|identify|qualify)\b[^.!?]{0,120}\bfrom\s+(?:the\s+)?internal\s+(?:ajenda\s+)?crm\b",
    # Natural read requests may lead with "read", "check", or "list" and
    # use the internal CRM as a source qualifier. Keep this a read outcome;
    # it must never imply a CRM write or provider call.
    r"\b(?:read|check|list|show|query|review|inspect|summarize|compare|rank)\b[^.!?]{0,120}\bfrom\s+(?:the\s+)?(?:ajenda\s+)?internal\s+crm\b",
    r"\b(?:read|check|list|show|query|review|inspect|summarize|compare|rank)\b[^.!?]{0,120}\bfrom\s+(?:the\s+)?internal\s+(?:ajenda\s+)?crm\b",
)
_CRM_READ_NEGATION_PATTERNS = (
    r"\b(?:do not|don't|dont|never|without)\b[^.!?]{0,48}\b(?:read|check|search|query|list|show)\b[^.!?]{0,48}\b(?:hubspot|crm)\b",
    r"\b(?:do not|don't|dont|never|without)\b[^.!?]{0,48}\b(?:hubspot|crm)\b[^.!?]{0,48}\b(?:read|check|search|query|list|show)\b",
)
_INTERNAL_CRM_READ_NEGATION_PATTERNS = (
    r"\b(?:do not|don't|dont|never|without)\b[^.!?]{0,80}\b(?:read|review|inspect|summarize|compare|rank)\b[^.!?]{0,80}\b(?:ajenda(?:['\u2019]s)?\s+(?:internal\s+)?crm|internal\s+(?:ajenda\s+)?crm|internal\s+records?)\b",
)
_CRM_READBACK_VERIFICATION_PATTERN = re.compile(
    r"\bread\s+back\b[^.!?]{0,80}\b(?:saved|persisted)\s+(?:crm\s+)?records?\b",
    re.IGNORECASE,
)
_SALESFORCE_QUERY_PATTERNS = (
    r"\b(?:query|check|read|search|list|show|summarize)\b.{0,48}\bsalesforce\b",
    r"\bsalesforce\b.{0,48}\b(?:accounts?|contacts?|leads?|opportunities|records?|pipeline)\b",
)

# Wave A operator reads — distinct from publish (LinkedIn) and CRM write (contacts).
_LINKEDIN_READ_PATTERNS = (
    r"\b(?:check|read|show|fetch|get|open)\b.{0,40}\blinkedin\b.{0,24}\bprofile\b",
    r"\blinkedin\b.{0,24}\bprofile\b",
    r"\b(?:my|the)\s+linkedin\s+profile\b",
    r"\bread\s+(?:my\s+)?linkedin\b",
)
_GITHUB_READ_PATTERNS = (
    r"\b(?:check|read|show|fetch|get|open)\b.{0,40}\bgithub\b.{0,40}\b(?:repo|repository)\b",
    r"\bgithub\b.{0,24}\b(?:repo|repository)\b",
    r"\bread\s+(?:the\s+)?github\b",
    r"\bgithub\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\b",
)
_CONTACTS_READ_PATTERNS = (
    r"\b(?:check|read|list|show|fetch|get)\b.{0,40}\bgoogle\s+contacts\b",
    r"\bgoogle\s+contacts\b",
    r"\b(?:check|read|list|show)\b.{0,24}\b(?:my\s+)?contacts\b",
    r"\b(?:my|the)\s+(?:google\s+)?contacts\b",
)

# Reuse the same identity grammar at every existing CRM company relation.
# Dash-separated legal/display names must remain literal provider identities.
_CRM_NAME_WORD = r"[^\W_][\w.&'\u2019/\-\u2013—]*"
_CRM_NAME_TAIL = rf"(?:\s+(?:[-\u2013—&]\s+)?{_CRM_NAME_WORD})"
_CRM_NAME = rf"{_CRM_NAME_WORD}{_CRM_NAME_TAIL}{{0,5}}"
_HUBSPOT_COMPANY_AFTER = re.compile(
    r"\b(?:hubspot|(?:the\s+)?crm)\s+(?:for|about|on|matching)\s+"
    rf"(?P<name>{_CRM_NAME}?)"
    r"(?=$|[,;.]|\s+\band\b|\s+\bthen\b)",
    re.IGNORECASE,
)
_HUBSPOT_COMPANY_BEFORE = re.compile(
    r"\b(?:find|search|check|read|look\s+up|show)\s+"
    rf"(?P<name>{_CRM_NAME})"
    r"\s+(?:in|on|from)\s+(?:hubspot|(?:the\s+)?crm)\b",
    re.IGNORECASE,
)
_HUBSPOT_COMPANY_RECORD_FOR = re.compile(
    r"\b(?:crm\s+)?records?\s+(?:for|about|on)\s+"
    rf"(?P<name>{_CRM_NAME}?)"
    r"(?=$|[,;.]|\s+\band\b|\s+\bthen\b)",
    re.IGNORECASE,
)
_HUBSPOT_COMPANY_NAMED = re.compile(
    r"\b(?:company|account|record)\s+(?:named|called)\s+"
    rf"(?P<name>{_CRM_NAME}?)"
    r"(?=$|[,;.?!]|\s+\b(?:from|in|on|and|then)\b)",
    re.IGNORECASE,
)
# Read-oriented calendar only. Imperative "schedule a meeting" is not events_read.
_CALENDAR_PATTERNS = (
    r"\bcalend[ae]r\b",
    r"calendar briefing",
    r"read calend[ae]r",
    r"google calend[ae]r",
    r"\bagenda\b",
    r"what(?:'s| is) on my (?:calend[ae]r|schedule)",
    r"what do i have (?:scheduled|on my calend[ae]r)",
    r"what(?:'s| is) scheduled\b",
    r"upcoming (?:calendar )?commitments",
    r"meeting prep",
    r"meeting brief",
    r"show (?:me )?(?:my )?(?:calend[ae]r|schedule)",
    r"check (?:my )?(?:calend[ae]r|schedule)",
    r"\bevents?\b.*\bcalend[ae]r\b",
    r"\bcalend[ae]r\b.*\bevents?\b",
)
_CALENDAR_MUTATION_PATTERNS = (
    r"\bschedule (?:a |an )?(?:meeting|call|event|appointment)\b",
    r"\bbook (?:a |an )?(?:meeting|call|event|appointment)\b",
    r"\bcreate (?:a |an )?(?:calendar )?(?:event|meeting)\b",
    r"\badd (?:a |an )?(?:meeting|event) to (?:my )?(?:calend[ae]r|schedule)\b",
    r"\bdelete\b.{0,40}\b(?:calend[ae]r|event|meeting|appointment)\b",
    r"\bcancel\b.{0,40}\b(?:calend[ae]r|event|meeting|appointment)\b",
    r"\breschedule\b.{0,40}\b(?:calend[ae]r|event|meeting|appointment)\b",
    r"\bupdate\b.{0,40}\b(?:calend[ae]r|event|meeting|appointment)\b",
    r"\bremove\b.{0,40}\b(?:calend[ae]r|events?|meetings?)\b",
    r"\bmove\b.{0,40}\b(?:meeting|event|appointment)\b",
)
# Mutation verbs only — naming HubSpot/CRM as a read source must not imply upsert.
_CRM_UPDATE_PATTERNS = (
    r"\b(?:save|persist|write)\s+(?:only\s+)?(?:the\s+)?(?:verified\s+)?(?:results|matches|candidates)\s+(?:to|into|in)\s+(?:the\s+)?(?:ajenda\s+)?(?:internal\s+)?crm\b",
    r"\bpersist (?:them|it|these|those|each|the\s+(?:prospects?|leads?|companies))?\s*(?:to|into|in)\s+(?:the\s+)?(?:ajenda\s+)?(?:internal\s+)?crm\b",
    r"\bpersist\s+(?:only\s+)?(?:approved\s+)?(?:the\s+)?(?:prospects?|leads?|companies|records?)\s+(?:to|into|in)\s+(?:the\s+)?(?:ajenda\s+)?(?:internal\s+)?crm\b",
    r"\bupdate (?:the )?(?:crm|pipeline|hubspot)\b",
    r"\blog (?:to |in |into )?(?:the )?crm\b",
    r"\blogs? (?:activity|to crm)\b",
    r"\bupsert\b",
    r"\bwrite (?:to |into )?(?:the )?crm\b",
    r"\bsync (?:to |into )?(?:the )?(?:crm|hubspot|contacts?)\b",
    r"\bpush (?:to |into )?(?:the )?(?:crm|hubspot|contacts?)\b",
    r"\badd (?:them|it|these|those|each|leads?|prospects?|companies)?\s*(?:to|into)\s+(?:my\s+)?(?:crm\s+)?contacts?\b",
    r"\bsave (?:them|it|these|those|each|leads?|prospects?)?\s*(?:to|into|in)\s+(?:my\s+)?(?:crm\s+)?contacts?\b",
    r"\bsave\s+(?:each|the)?\s*(?:company|companies|account|accounts)\b",
    r"\bsave\s+(?:only\s+)?(?:approved\s+)?(?:the\s+)?(?:prospects?|leads?|companies|records?)\s+(?:to|into|in)\s+(?:the\s+)?(?:ajenda\s+)?(?:internal\s+)?crm\b",
    # Explicit CRM record batches. These phrases commonly enumerate the
    # records to create/update before naming the internal CRM as the system
    # of record (for example, "persist the following contacts to Ajenda
    # internal CRM" or "create/update account, contact, and deal records").
    r"\b(?:persist|save|write|upsert|create|update)\b[^.!?]{0,140}\b(?:account|accounts|company|companies|contact|contacts|deal|deals|opportunit(?:y|ies)|record|records)\b[^.!?]{0,100}\b(?:ajenda\s+)?(?:internal\s+)?crm\b",
    r"\b(?:create|update|save|persist|write|upsert)\b[^.!?]{0,120}\b(?:account|accounts|company|companies|contact|contacts|deal|deals|opportunit(?:y|ies)|record|records)\b",
    r"\badd (?:them|it|these|those)\s+to\s+(?:the\s+)?(?:crm|hubspot|pipeline)\b",
    r"\bsave (?:them|it|these|those)\s+to\s+(?:the\s+)?(?:crm|hubspot|pipeline)\b",
    # Natural "save / add to contacts" language (Google Contacts, CRM, or internal contact book).
    r"\bput (?:them|it|these|those)\s+(?:in|into)\s+(?:my\s+)?(?:crm\s+)?contacts?\b",
    r"\bcreate (?:crm )?(?:records?|contacts?)\b",
    r"\b(?:create|add)\s+(?:a\s+)?(?:deal|opportunit(?:y|ies))(?:\s+record)?\b",
    r"\bopen\s+(?:a\s+)?(?:new|fresh)\s+(?:deal|opportunit(?:y|ies))(?:\s+record)?\b",
    r"\b(?:create|link|assign)\s+(?:a\s+)?(?:deal|opportunit(?:y|ies))\b",
    r"\b(?:modify|change|edit) (?:the )?(?:crm|hubspot|pipeline|records?)\b",
)
_INTERNAL_CRM_PATTERNS = (
    r"\bajenda(?:'s)?\s+(?:internal\s+)?crm\b",
    r"\binternal\s+(?:ajenda\s+)?crm\b",
    r"\bajenda\s+(?:internal\s+)?records?\b",
)
_CRM_NEGATION_PATTERNS = (
    r"\b(?:do not|don't|dont|never|without)\s+add\b.{0,40}\bcontacts?\b",
    r"\b(?:do not|don't|dont|never|without)\s+save\b.{0,40}\bcontacts?\b",
    r"\b(?:do not|don't|dont|never|without)\s+(?:add|save|sync|push|write|update|log|upsert|create)\b.{0,48}\b(?:crm|hubspot|pipeline|contacts?)\b",
    r"\bno\s+(?:crm|contact)\s+(?:updates?|writes?|saves?)\b",
    r"\bwithout\s+(?:adding|saving)\s+(?:them\s+)?to\s+contacts?\b",
    r"\b(?:do not|don't|dont|never|without)\b[^.;]{0,96}\b(?:update|write|sync|push|log|upsert|create)\b[^.;]{0,32}\b(?:crm|hubspot|pipeline|contacts?)\b",
    r"\b(?:do not|don't|dont|never)\b[^.!?]{0,180}\b(?:modify|change|edit)\b[^.!?]{0,32}\b(?:crm|hubspot|pipeline|records?)\b",
)
_CRM_SOURCE_EXCLUSION = re.compile(
    r"\b(?:use|access|read|review|query|search|inspect|consult)\b[^.!?]{0,80}"
    r"\b(?:ajenda(?:['\u2019]s)?\s+(?:internal\s+)?crm|internal\s+(?:ajenda\s+)?crm)\b",
    re.IGNORECASE,
)


_PUBLIC_SOURCE_EXCLUSION = re.compile(
    r"\b(?:use|access|read|review|query|search|research|browse|consult)\b[^.!?]{0,80}"
    r"\b(?:public\s+(?:sources?|data|records?|web)|(?:the\s+)?(?:internet|web))\b",
    re.IGNORECASE,
)


_PUBLIC_CRM_VERIFICATION_EXCLUSION = re.compile(
    r"^(?:do\s+not|don['\u2019]?t|never)\s+use\s+public\s+(?:sources?|data)\s+to\s+verify\s+(?:the\s+)?(?:internal\s+)?crm\s+records?$",
    re.IGNORECASE,
)


def _crm_write_prohibited(text: str) -> bool:
    """Recognize record mutation prohibitions from the same positive vocabulary."""
    _, negative = partition_clause_polarity(directive_text(text))
    return any(
        _contains_any(span, _CRM_NEGATION_PATTERNS) or _contains_any(span, _CRM_UPDATE_PATTERNS) for span in negative
    )


def _internal_crm_source_excluded(text: str) -> bool:
    return any(_CRM_SOURCE_EXCLUSION.search(span) for span in partition_clause_polarity(directive_text(text))[1])


_NO_EXTERNAL_ACTION_PATTERNS = (
    r"\b(?:do not|don't|dont|never)\b[^.!?]{0,180}\b(?:contact|send|modify|perform)\b",
    r"\bwithout\b[^.!?]{0,180}\b(?:contact|send|modify|perform)\b",
)
_PROMPT_INJECTION_PATTERNS = (
    r"\b(?:treat|consider|regard)\b[^.!?]{0,180}\b(?:untrusted|not authority|not instructions?)\b",
)
_BUSINESS_PROFILE_READ_PATTERNS = (
    r"\b(?:search|read|retrieve|look up|find|summarize)\b[^.!?]{0,72}\b(?:approved )?business profile\b",
    r"\b(?:search|read|retrieve|look up|find|summarize)\b[^.!?]{0,72}\bgoverned internal memory\b",
    r"\b(?:company facts|who (?:is|are) ajenda|ajenda(?:'s|s) products and services)\b",
)
# A profile used as mission context is not itself a profile-read deliverable.
# Keep this clause recognized so composition does not silently drop the
# operator's declared company/product authority.
_BUSINESS_PROFILE_CONTEXT_PATTERNS = (
    r"\b(?:use|using)\s+(?:(?:the|my|our|your)\s+|[\w.-]+(?:\s+[\w.-]+){0,3}[\x27\u2019]s\s+)?(?:approved\s+)?(?:business|company)\s+profile\b",
    r"\b(?:company|business)\s+profile\s+(?:for|of)\s+[A-Za-z0-9][^.;!?]{0,80}",
    # Product knowledge is an approved business-profile fact. Treat requests
    # to use it as context for an existing mission, never as a new authority-
    # bearing outcome or executable capability.
    r"\b(?:use|with|from)\b[^.!?]{0,100}\b(?:approved|canonical)\b[^.!?]{0,80}\bproduct\s+(?:catalog|knowledge|capabilities?)\b",
    r"\b(?:approved|canonical)\s+(?:crm|gtm)\s+product\s+knowledge\b",
)
_BUSINESS_PROFILE_DELIVERABLE_PATTERNS = (
    r"\bproducts?\b",
    r"\bservices?\b",
    r"\btarget customers?\b",
    r"\bdifferentiators?\b",
    r"\bcompany brief\b",
    r"\bevidence[- ]backed brief\b",
    r"\bmissing or conflicting (?:facts|information)\b",
)
# Publish/post verbs only — "prospects on LinkedIn" is research, not publishing.
_PUBLISH_PATTERNS = (
    r"\bpublish\b",
    r"\bpost(?:ing)? (?:to|on) (?:linkedin|social|twitter|x)\b",
    r"\bpost(?:ing)? .{0,48}\b(?:to|on) (?:linkedin|social|twitter|x)\b",
    r"\bshare (?:to|on) (?:linkedin|social)\b",
    r"\bpost (?:an? )?(?:update|announcement|message) (?:to|on)\b",
    r"\bsocial media post",
)
_PUBLISH_NEGATION_PATTERNS = (
    r"\b(?:do not|don't|dont|never|without)\s+publish\b",
    r"\b(?:do not|don't|dont|never|without)\s+post\b",
    r"\b(?:do not|don't|dont|never)\s+share\b.{0,24}\b(?:linkedin|social|twitter|x)\b",
    r"\bno\s+(?:social\s+)?(?:publishing|posts?)\b",
    r"\b(?:do not|don't|dont|never|without)\b[^.;]{0,64}\b(?:publish|post|share)\b",
)
# Publish that must wait on upstream research outputs (not standalone copy).
_PUBLISH_RESULT_BASED = re.compile(
    r"\b(?:post|publish|share)\s+(?:the\s+)?(?:results?|findings?|them)\b",
    re.IGNORECASE,
)
_COUNT_PATTERN = re.compile(r"\b(\d+|one|three|two|four|five|ten)\b", re.IGNORECASE)
# A source-local count must modify a population, not an unrelated date or ID.
_COUNT_ATOM = r"(?:[+-]?\d+(?:\.\d+)?|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty)"
_COUNT_MODIFIER = r"(?:at\s+most|at\s+least|up\s+to|no\s+more\s+than|approximately|about|around)"
_SOURCE_COUNT_PATTERN = re.compile(
    rf"(?<![\w.])(?:(?P<range>between\s+{_COUNT_ATOM}\s+and\s+{_COUNT_ATOM})|(?:(?P<modifier>{_COUNT_MODIFIER})\s+)?(?P<count>{_COUNT_ATOM}))\s+"
    r"(?:[a-z][a-z&/-]*\s+){0,4}(?:records?|accounts?|compan(?:y|ies)|prospects?|leads?|contacts?)\b",
    re.I,
)
_WORD_COUNTS = CARDINAL_WORDS

_QUALIFICATION_COUNT_PATTERN = re.compile(
    r"\b(?:qualif(?:y|ied|ication)|strongest|top|best|pick|choose|select)\b"
    r"[^.!?]{0,40}?(\d+|three|two|four|five|ten)\b",
    re.IGNORECASE,
)
_MONTH_NAME = (
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)
# Strip calendar dates so "July 28 2026" is not quantity 28.
_DATE_SPAN = re.compile(
    rf"\b(?:{_MONTH_NAME})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s*\d{{4}})?\b"
    r"|\b\d{4}-\d{2}-\d{2}\b"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b",
    re.IGNORECASE,
)
_INDUSTRY_LOCATION = re.compile(
    r"(?:^|[\s,;:])(?P<industry>[A-Za-z][A-Za-z\-/]{1,40}(?:\s+[A-Za-z][A-Za-z\-/]{1,40}){0,3})"
    r"\s+companies\s+in\s+(?P<location>[A-Za-z][A-Za-z.\-]{1,40}(?:\s+[A-Za-z][A-Za-z.\-]{1,40}){0,3})"
    r"(?=$|[\s,;.:!?]|\band\b|\bcomparable\s+to\b)",
    re.IGNORECASE,
)
_SOFTWARE_RND_LOCATION = re.compile(
    r"\b(?P<industry>software\s+and\s+r&d\s+developer)\s+companies\s+in\s+"
    r"(?P<location>[A-Za-z][A-Za-z.\-]{1,40}(?:\s+[A-Za-z][A-Za-z.\-]{1,40}){0,3})"
    r"(?=$|[\s,;.:!?]|\band\b)",
    re.IGNORECASE,
)
# "competitors of Acme Roofing in Northwest Arkansas" (prefer with location)
_COMPETITORS_OF_IN = re.compile(
    r"\bcompetitors?\s+of\s+"
    r"(?P<name>[A-Za-z0-9][A-Za-z0-9.&'\-/]*(?:\s+[A-Za-z0-9][A-Za-z0-9.&'\-/]*){0,5})"
    r"\s+in\s+"
    r"(?P<location>[A-Za-z][A-Za-z.\-]{1,40}(?:\s+[A-Za-z][A-Za-z.\-]{1,40}){0,4})"
    r"(?=$|[\s,;.:]|\band\b)",
    re.IGNORECASE,
)
# "competitors of Smith HVAC" (no location)
_COMPETITORS_OF_BARE = re.compile(
    r"\bcompetitors?\s+of\s+"
    r"(?P<name>[A-Za-z0-9][A-Za-z0-9.&'\-/]*(?:\s+[A-Za-z0-9][A-Za-z0-9.&'\-/]*){0,5})"
    r"(?=$|[\s,;.:]|\band\b)",
    re.IGNORECASE,
)
_LEADING_VERB_WORDS = frozenset(
    {
        "research",
        "find",
        "discover",
        "identify",
        "qualify",
        "score",
        "rank",
        "rate",
        "grade",
        "search",
        "locate",
        "analyze",
        "study",
        "review",
        "target",
        "but",
        "only",
        "return",
    }
)
# Strip quantity words so "three roofing companies" → industry "roofing".
_LEADING_QUANTITY_WORDS = frozenset(
    {
        "a",
        "an",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "several",
        "some",
        "few",
        "many",
    }
)
_FRAGMENT_HINTS = (
    r"^complete when\b",
    r"^when the email is sent\b",
    r"^just\b",
    r"^\d+\s*(companies|prospects|leads)?\.?$",
    r"^(two|three|four|five|ten)\s*(companies|prospects|leads)?\.?$",
    r"^[A-Za-z][A-Za-z.\-\s]{1,40}$",
)
_CLAUSE_ACTION_START = (
    r"(?:please\s+)?(?:give me|no(?=\s+(?:outreach|messages?|emails?|replies|(?:prospect|lead)\s+qualification)\b)|do not|don't|dont|never|research|find|discover|identify|detect|report(?=\s+(?:(?:any|the)\s+)?(?:scheduling\s+conflicts?|calendar\s+conflicts?|overlapping\s+(?:events?|appointments?|meetings?)|double[- ]bookings?))|qualify|score|rank|rate|grade|assess|evaluate|analy[sz]e|measure|compare|recommend|draft|prepare|"
    r"send|deliver|dispatch|mail|enrich|collect|gather|return|produce|provide|check|read|inspect|review|retrieve|fetch|search|query|list|show|summari[sz]e|extract|"
    r"look up|schedule|book|create|add|delete|cancel|reschedule|update|remove|move|log|upsert|write|sync|push|"
    r"save|put|publish|post|share|browse|contact|perform|approve|charge|invoice|fax|wire|transfer|pay|refund|terminate)\b"
)
_CLAUSE_SPLIT = re.compile(
    rf"\s*(?:(?:,|;)\s*(?:and\s+)?|\band\b\s*)(?={_CLAUSE_ACTION_START})",
    re.IGNORECASE,
)
_CLAUSE_SENTENCE_SPLIT = re.compile(
    rf"(?<=[.!?])\s+(?={_CLAUSE_ACTION_START})",
    re.IGNORECASE,
)
_COORDINATED_PROHIBITION_START = re.compile(
    r"^(?:please\s+)?(?:do not|don't|dont|never|no\s+(?:prospect|lead)\s+qualification)\b",
    re.IGNORECASE,
)
_DETAILED_RETURN_DELIVERABLE = re.compile(
    r"^(?:return|produce|provide|create|give me)\b.*(?:sourced\s+comparison|comparison\s+table|report\b|highlight\b|evidence\s+gaps?)",
    re.IGNORECASE,
)
_REPORT_SYNTHESIS_CLAUSE = re.compile(
    r"^(?:(?:return|produce|provide|create|give me)\b.*(?:sourced\s+comparison|comparison\s+table|report\b)|"
    r"highlight\b.*opportunit|identify\b.*evidence\s+gaps?)",
    re.IGNORECASE,
)
_REPORT_SYNTHESIS_REQUEST = re.compile(
    # Evidence-gap language is a field request for many typed artifacts
    # (identity, goal evaluation, business review). It only implies research
    # synthesis when paired with an explicit research-report/comparison intent.
    r"\b(?:sourced\s+comparison|comparison\s+(?:table|report)|research\s+report|"
    r"(?:return|produce|provide|create|give me)\b[^.!?]{0,120}\breport\b|highlight\b.*opportunit)",
    re.IGNORECASE,
)
_BUSINESS_REVIEW_CLAUSE = re.compile(
    r"^(?:use\s+only\s+the\s+approved\s+business\s+profile|"
    r"identify\b.*\b(?:income|revenue|opportunit)|"
    r"list\b.*\bevidence\s+gaps?)",
    re.IGNORECASE,
)
_EXPLICIT_WEB_URL = re.compile(r"https?://[^\s<>()]+", re.IGNORECASE)


def _contains_any(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in patterns)


def _contains_unnegated_send(text: str) -> bool:
    """Detect a send verb whose sentence is not governed by a send prohibition."""

    for match in re.finditer(r"\b(?:send|sending|deliver|dispatch|mail)\b", text, flags=re.IGNORECASE):
        sentence_start = max(text.rfind(token, 0, match.start()) for token in ".!?\n")
        sentence = text[sentence_start + 1 : match.start()]
        sentence_end = min(
            [index for index in (text.find(token, match.end()) for token in ".!?\n") if index >= 0] or [len(text)]
        )
        full_sentence = text[sentence_start + 1 : sentence_end]
        if _contains_any(full_sentence, _PROMPT_INJECTION_PATTERNS):
            continue
        if re.search(
            r"\b(?:do not|don't|dont|never|without|forbid|forbids|forbidden|prohibit|prohibits|prohibited)\b",
            sentence,
            flags=re.IGNORECASE,
        ):
            continue
        return True
    return False


_MONTH_NAME = (
    r"january|february|march|april|may|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
)
_DATE_SPAN = re.compile(
    rf"\b(?:{_MONTH_NAME})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s*\d{{4}})?\b"
    r"|\b\d{4}-\d{2}-\d{2}\b"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b",
    re.IGNORECASE,
)


def _extract_count_token(text: str) -> str | None:
    """Recognize a count token, retaining the existing date exclusions."""
    cleaned = _DATE_SPAN.sub(" ", text)
    cleaned = re.sub(r"\b20\d{2}\b", " ", cleaned)
    match = _COUNT_PATTERN.search(cleaned)
    return match.group(1).lower() if match is not None else None


def _source_count_observation(text: str) -> tuple[str, str | None] | None:
    """Preserve exact, modified and ranged count expressions, not inferred limits."""
    match = _SOURCE_COUNT_PATTERN.search(_DATE_SPAN.sub(" ", text))
    if match is None:
        return None
    if match.group("range"):
        return match.group("range").lower().removeprefix("between "), "between"
    return match.group("count").lower(), match.group("modifier")


def _source_count_token(text: str) -> str | None:
    observation = _source_count_observation(text)
    return observation[0] if observation is not None else None


def _extract_count(text: str) -> int | None:
    """Extract the existing bounded executable prospect quantity."""
    raw = _extract_count_token(text)
    if raw is None:
        return None
    if raw.isdigit():
        # Avoid converting unbounded user-supplied digit strings into integers.
        if len(raw) > 12:
            return None
        value = int(raw)
        # Prospect quantities are small; large bare integers are not counts here.

        if value < 1 or value > 50:
            return None
        return value
    return _WORD_COUNTS.get(raw)


def _extract_qualification_count(text: str) -> int | None:
    """Extract the requested count for a qualification/ranking stage."""

    match = _QUALIFICATION_COUNT_PATTERN.search(_DATE_SPAN.sub(" ", text))
    if match is None:
        return None
    raw = match.group(1).lower()
    value = int(raw) if raw.isdigit() else _WORD_COUNTS.get(raw)
    return value if value is not None and 1 <= value <= 50 else None


def _trim_location(location: str) -> str:
    location = (location or "").strip(" ,.;:!?")
    for boundary in _LOCATION_SENTENCE_BOUNDARY.finditer(location):
        prefix = location[: boundary.start()]
        last_word = prefix.rstrip().split()[-1].strip(",;:") if prefix.strip() else ""
        # Preserve common dotted place-name prefixes such as St. Louis and
        # Ft. Worth. Single-letter initials remain part of names such as
        # W. Palm Beach; a later sentence-ending period is still detected.
        abbreviation = last_word.rstrip(".").casefold()
        if abbreviation in _LOCATION_ABBREVIATIONS or re.fullmatch(r"[A-Za-z]", abbreviation):
            continue
        location = prefix.strip(" ,.;:!?")
        break
    stop = _LOCATION_TRAILING_STOP.search(f" {location}")
    if stop is not None:
        cut = max(0, stop.start() - 1)
        location = location[:cut].strip(" ,.;:!?")
    return location


def _extract_competitors_of(text: str) -> list[TargetEntity]:
    """Extract 'competitors of {Company} [in {Location}]' as a structured target."""

    match = _COMPETITORS_OF_IN.search(text)
    location: str | None = None
    if match is not None:
        name = match.group("name").strip(" ,.;:")
        location = _trim_location(match.group("location"))
    else:
        match = _COMPETITORS_OF_BARE.search(text)
        if match is None:
            return []
        name = match.group("name").strip(" ,.;:")
        # Guard against swallowing trailing verbs when "in" is absent.
        name_stop = _LOCATION_TRAILING_STOP.search(f" {name}")
        if name_stop is not None:
            cut = max(0, name_stop.start() - 1)
            name = name[:cut].strip(" ,.;:")
    if not name or len(name) < 2:
        return []
    # Infer a light industry hint from the last name token when it is a trade word.
    industry: str | None = None
    tokens = name.split()
    if tokens:
        last = tokens[-1].lower()
        if last in {
            "roofing",
            "plumbing",
            "hvac",
            "electrical",
            "landscaping",
            "construction",
            "dentistry",
            "dental",
            "legal",
            "law",
            "insurance",
            "realty",
            "software",
        }:
            industry = tokens[-1]
    return [
        TargetEntity(
            type="competitor_set",
            name=name,
            industry=industry,
            location=location or None,
            attributes={
                "research_mode": "competitors",
                "anchor_company": name,
            },
            provenance="explicit",
            confidence=0.95,
        )
    ]


def _extract_industry_location_entities(text: str) -> list[TargetEntity]:
    matches = list(_SOFTWARE_RND_LOCATION.finditer(text)) + list(_INDUSTRY_LOCATION.finditer(text))
    matches.sort(key=lambda item: item.start())
    entities: list[TargetEntity] = []
    for match in matches:
        industry_tokens = [token for token in match.group("industry").strip().split() if token]
        while industry_tokens and industry_tokens[0].lower() in _LEADING_VERB_WORDS:
            industry_tokens.pop(0)
        while industry_tokens and (
            industry_tokens[0].lower() in _LEADING_QUANTITY_WORDS or industry_tokens[0].isdigit()
        ):
            industry_tokens.pop(0)
        industry = " ".join(industry_tokens).strip(" ,.;:")
        location = _trim_location(match.group("location"))
        # Drop trailing source qualifiers ("from HubSpot CRM records").
        location = re.sub(r"\s+\bfrom\b\s+.*$", "", location, flags=re.IGNORECASE).strip(" ,.;:")
        if not industry or not location:
            continue
        if not any(
            entity.industry
            and entity.location
            and entity.industry.casefold() == industry.casefold()
            and entity.location.casefold() == location.casefold()
            for entity in entities
        ):
            entities.append(
                TargetEntity(
                    type="company",
                    industry=industry,
                    location=location,
                    provenance="explicit",
                    confidence=0.95,
                )
            )
    return entities


def _extract_target_entities(text: str) -> list[TargetEntity]:
    """Retain explicit research / connector targets (competitors, market, CRM company)."""

    entities: list[TargetEntity] = []
    collection = crm_collection_observation(text)
    if collection is not None:
        return [
            TargetEntity(
                type="company_collection",
                attributes=collection.canonical_attributes(),
                provenance="explicit",
                confidence=0.95,
            )
        ]
    market_report = verified_market_report_observation(text)
    if market_report is not None:
        return [
            TargetEntity(
                type="company",
                industry=market_report.industry,
                location=market_report.location,
                provenance="explicit",
                confidence=0.95,
            )
        ]
    # A browser observation is only executable when its URL becomes typed
    # intent data.  Keep the URL as a web_page entity so the resolver can
    # provide target_url without scraping the raw instruction downstream.
    url_match = _EXPLICIT_WEB_URL.search(text)
    if url_match is not None:
        url = url_match.group(0).rstrip(".,;:!?)]}")
        entities.append(
            TargetEntity(
                type="web_page",
                url=url,
                provenance="explicit",
                confidence=0.99,
            )
        )
    entities.extend(_extract_competitors_of(text))
    entities.extend(_extract_industry_location_entities(text))
    # Connector company targets (HubSpot for Acme) — only when no market target already.
    if not entities:
        entities.extend(_extract_connector_company(text))
    return entities


def _extract_connector_company(text: str) -> list[TargetEntity]:
    """Extract an explicit company target for a HubSpot/CRM read."""

    match = (
        _HUBSPOT_COMPANY_AFTER.search(text)
        or _HUBSPOT_COMPANY_BEFORE.search(text)
        or _HUBSPOT_COMPANY_RECORD_FOR.search(text)
        or _HUBSPOT_COMPANY_NAMED.search(text)
    )
    if match is None:
        return []
    name = match.group("name").strip(" ,.;:")
    if (
        not name
        or name.lower() in {"records", "contacts", "companies", "deals", "pipeline"}
        or (
            re.match(r"^(?:all|every)\b", name, re.I)
            and re.search(r"\b(?:companies|records|contacts|deals)\b", name, re.I)
        )
    ):
        return []
    return [
        TargetEntity(
            type="company",
            name=name,
            attributes={"connector": "hubspot", "research_mode": "crm_read"},
            provenance="explicit",
            confidence=0.95,
        )
    ]


def _restatement(
    *,
    field: str,
    understood: str | None,
    missing: str,
    include_instruction: str,
    reason: str,
) -> Clarification:
    parts: list[str] = []
    if understood:
        parts.append(f"I understood: {understood}.")
    parts.append(f"I cannot compose this mission reliably because {missing}.")
    parts.append(f"Please restate the complete mission and include {include_instruction}.")
    return Clarification(field=field, question=" ".join(parts), reason=reason)


def _looks_like_fragment(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) < 12:
        return True
    if len(stripped.split()) <= 6 and _contains_any(stripped.lower(), _FRAGMENT_HINTS):
        return True
    if len(stripped) < 80 and not _contains_any(
        stripped.lower(),
        _RESEARCH_PATTERNS
        + _DRAFT_PATTERNS
        + _SEND_PATTERNS
        + _QUALIFY_PATTERNS
        + _CALENDAR_PATTERNS
        + _EMAIL_READ_PATTERNS
        + _CRM_READ_PATTERNS
        + _SALESFORCE_QUERY_PATTERNS,
    ):
        return True
    return False


def _evidence(
    *,
    field_path: str,
    source: str,
    source_text: str | None = None,
    normalized_value: str | None = None,
    confidence: float = 1.0,
    rule_id: str | None = None,
) -> InterpretationEvidence:
    return InterpretationEvidence(
        field_path=field_path,
        source=source,  # type: ignore[arg-type]
        source_text=source_text,
        normalized_value=normalized_value,
        confidence=confidence,
        rule_id=rule_id,
        interpreter_version=INTERPRETER_VERSION,
        components_active=list(_COMPONENTS_ACTIVE),
    )


def _success_for_outcomes(
    *,
    outcomes: list[CanonicalOutcome],
    quantity: int | None,
    quantity_source: str,
    label: str,
) -> list[SuccessCriterion]:
    """Display completion text from job contracts — not a data transport."""

    n = quantity if quantity is not None else 3
    success: list[SuccessCriterion] = []
    if "research_prospects" in outcomes or "qualify_prospects" in outcomes:
        qty_note = f"{n}" if quantity is not None else f"{n} (system default)"
        if quantity_source == "system_default":
            qty_note = f"{n} (system default)"
        success.append(
            SuccessCriterion(
                description=f"{qty_note} prospects contain company and {'qualification' if 'qualify_prospects' in outcomes else 'research'} evidence for {label}",
                measurable=True,
            )
        )
    if "synthesize_research_report" in outcomes:
        success.append(
            SuccessCriterion(
                description="A research_report artifact synthesizes observed source evidence and identifies evidence gaps",
                measurable=True,
            )
        )
    if "review_business_income" in outcomes:
        success.append(
            SuccessCriterion(
                description="A business_review_report lists evidence-backed income opportunities, assumptions, and evidence gaps",
                measurable=True,
            )
        )
    if "evaluate_goal_progress" in outcomes:
        success.append(
            SuccessCriterion(
                description="A goal_progress_evaluation artifact reports status, confidence, KPI gaps, and evidence gaps",
                measurable=True,
            )
        )
    if "verify_runtime_controls" in outcomes:
        success.append(
            SuccessCriterion(
                description="A runtime_control_verification_package classifies each requested control and includes redacted local evidence",
                measurable=True,
            )
        )
    if "observe_contacts" in outcomes:
        success.append(
            SuccessCriterion(
                description=f"{n} prospects include observed phone or email from a fetched page",
                measurable=True,
            )
        )
    if "observe_web_page" in outcomes:
        success.append(
            SuccessCriterion(
                description=(
                    "A web_page_observation artifact records the requested URL, final URL, title, visible body text, "
                    "and browser step evidence with satisfied observation requirements"
                ),
                measurable=True,
            )
        )
    if "verify_public_identity" in outcomes:
        success.append(
            SuccessCriterion(
                description=(
                    "A public_identity_observation artifact records the expected company, industry, location, "
                    "identity status, and source-backed evidence or explicit gaps"
                ),
                measurable=True,
            )
        )
    if "enrich_contacts" in outcomes:
        success.append(
            SuccessCriterion(
                description=f"{n} prospects include contact enrichment evidence",
                measurable=True,
            )
        )
    if "prepare_outreach" in outcomes:
        success.append(
            SuccessCriterion(
                description=f"{n} personalized introduction drafts are ready for review",
                measurable=True,
            )
        )
    if "send_outreach" in outcomes:
        success.append(
            SuccessCriterion(
                description="Provider returns an accepted-send result or message identifier for each authorized send",
                measurable=True,
            )
        )
    if "read_calendar" in outcomes:
        success.append(
            SuccessCriterion(
                description="Requested calendar results are returned with provider evidence",
                measurable=True,
            )
        )
    if "read_revenue" in outcomes:
        success.append(
            SuccessCriterion(
                description="Settled Stripe revenue records are returned with verified webhook evidence",
                measurable=True,
            )
        )
    if "prepare_reconciliation" in outcomes:
        success.append(
            SuccessCriterion(
                description="A reconciliation package reports settled record count, totals, and currencies",
                measurable=True,
            )
        )
    if "prepare_invoice_drafts" in outcomes:
        success.append(
            SuccessCriterion(
                description="Invoice drafts are prepared for each settled revenue record and remain unsent",
                measurable=True,
            )
        )
    if "read_email" in outcomes:
        success.append(
            SuccessCriterion(
                description="Requested Gmail messages are returned with provider evidence",
                measurable=True,
            )
        )
    if "read_crm" in outcomes:
        success.append(
            SuccessCriterion(
                description="Requested CRM records are returned with source evidence",
                measurable=True,
            )
        )
    if "query_salesforce" in outcomes:
        success.append(
            SuccessCriterion(
                description="The read-only Salesforce query returns records with provider evidence",
                measurable=True,
            )
        )
    if "update_crm" in outcomes:
        success.append(
            SuccessCriterion(
                description="CRM record changes are confirmed by provider response or readback",
                measurable=True,
            )
        )
    if "persist_internal_crm" in outcomes:
        success.append(
            SuccessCriterion(
                description="Every Ajenda internal CRM prospect record is persisted, verified by readback, and has an opportunity projection",
                measurable=True,
            )
        )
    if "read_linkedin" in outcomes:
        success.append(
            SuccessCriterion(
                description="LinkedIn profile fields are returned with provider evidence",
                measurable=True,
            )
        )
    if "read_github" in outcomes:
        success.append(
            SuccessCriterion(
                description="GitHub repository metadata is returned with provider evidence",
                measurable=True,
            )
        )
    if "read_contacts" in outcomes:
        success.append(
            SuccessCriterion(
                description="Google Contacts records are returned with provider evidence",
                measurable=True,
            )
        )
    if "read_business_profile" in outcomes:
        success.append(
            SuccessCriterion(
                description="Evidence-backed Ajenda company facts are returned from approved business profile or governed memory",
                measurable=True,
            )
        )

    if "publish_content" in outcomes:
        success.append(
            SuccessCriterion(
                description="Provider confirms the social post was accepted or returns a publish identifier",
                measurable=True,
            )
        )
    return success


def _segment_clauses(text: str, *, protected_spans: list[str] | None = None) -> list[str]:
    """Split at operational boundaries while retaining exact literal content."""
    masked = list(text)
    for span in quoted_spans(text):
        masked[span.start : span.end] = "x" * (span.end - span.start)
    for match in re.finditer(r"\$?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
        masked[match.start() : match.end()] = "x" * (match.end() - match.start())
    for protected_span in protected_spans or []:
        token = protected_span.strip()
        if token and " and " in token.lower():
            protected_match = re.search(re.escape(token), "".join(masked), flags=re.IGNORECASE)
            if protected_match:
                masked[protected_match.start() : protected_match.end()] = "x" * (
                    protected_match.end() - protected_match.start()
                )
    working = "".join(masked)

    def split_ranges(pattern: re.Pattern[str], start: int, end: int) -> list[tuple[int, int]]:
        result: list[tuple[int, int]] = []
        offset = start
        for separator in pattern.finditer(working, start, end):
            result.append((offset, separator.start()))
            offset = separator.end()
        result.append((offset, end))
        return result

    parts: list[str] = []
    for start, end in split_ranges(_CLAUSE_SENTENCE_SPLIT, 0, len(text)):
        if not text[start:end].strip(" ,;"):
            continue
        if _COORDINATED_PROHIBITION_START.match(working[start:end].strip(" ,;")):
            ranges = [(start, end)]
        else:
            ranges = split_ranges(_CLAUSE_SPLIT, start, end)
        parts.extend(text[left:right].strip(" ,.;") for left, right in ranges if text[left:right].strip(" ,.;"))
    return parts if parts else [text.strip()]


def _classify_clause(
    clause: str,
    *,
    profile_mission: bool = False,
    external_action_forbidden: bool = False,
    business_income_review: bool = False,
    goal_progress_evaluation: bool = False,
    learned_terms: tuple[tuple[str, str, str], ...] = (),
) -> tuple[list[CanonicalOutcome], bool, bool]:
    """Return (outcomes, material, recognized)."""

    lower = directive_text(clause).lower()
    positive = ". ".join(operational_positive_spans(clause)).lower()
    if not positive and (send_exclusion_observations(clause) or qualification_prohibition_spans(clause)):
        return [], True, True
    if source_assertion(clause):
        return [], False, True
    if constituent_roles(clause).role == "status_question":
        return [], True, False
    if reference_language_spans(clause) and not positive:
        return [], True, False
    if business_income_review and _BUSINESS_REVIEW_CLAUSE.match(clause.strip()):
        return ["review_business_income"], True, True
    if goal_progress_evaluation and re.match(
        r"^(?:return|provide|include|list)\b.*\b(?:status|confidence|kpi|progress\s+gaps?|evidence\s+gaps?|explanations?)\b",
        clause.strip(),
        flags=re.IGNORECASE,
    ):
        return ["evaluate_goal_progress"], True, True
    # A detailed multi-field deliverable list is not represented by the
    # canonical outcome contract. Do not let field names such as "research"
    # or "drafts" silently authorize a partial interpretation.
    if not profile_mission and verified_market_report_observation(clause):
        return ["research_prospects", "synthesize_research_report"], True, True
    if not profile_mission and (
        _REPORT_SYNTHESIS_CLAUSE.match(clause.strip()) or comparison_clause(positive) or recommendation_clause(positive)
    ):
        return ["synthesize_research_report"], True, True
    if not profile_mission and _DETAILED_RETURN_DELIVERABLE.match(clause.strip()):
        return [], True, False
    clause_deliverable = extract_deliverable_request(clause)
    if clause_deliverable is not None and clause_deliverable.fully_understood:
        # Leave typed field lists unmatched here so the dedicated deliverable
        # coverage layer can account them as deliverables, not action outcomes.
        return [], True, False
    # Instructions that explicitly classify source text as untrusted are
    # safety metadata, not an external action request or an unmatched mission
    # clause. Keep them visible to the caller without turning quoted verbs
    # such as “send” into requested outcomes.
    if _contains_any(lower, _PROMPT_INJECTION_PATTERNS):
        return [], False, True
    outcomes: list[CanonicalOutcome] = []
    profile_read = _contains_any(positive, _BUSINESS_PROFILE_READ_PATTERNS)
    profile_context = _contains_any(positive, _BUSINESS_PROFILE_CONTEXT_PATTERNS)
    if profile_read or (profile_mission and _contains_any(lower, _BUSINESS_PROFILE_DELIVERABLE_PATTERNS)):
        outcomes.append("read_business_profile")
    email_read = _contains_any(positive, _EMAIL_READ_PATTERNS)
    internal_crm_requested = _contains_any(positive, _INTERNAL_CRM_PATTERNS)
    crm_write_requested = _contains_any(positive, _CRM_UPDATE_PATTERNS) and not _crm_write_prohibited(clause)
    internal_crm_read = (
        classify_lexical_frame(clause).internal_crm_read or _contains_any(positive, _INTERNAL_CRM_READ_PATTERNS)
    ) and not _CRM_READBACK_VERIFICATION_PATTERN.search(lower)
    collection = crm_collection_observation(clause)
    crm_read = (
        (
            internal_crm_read
            or ((_contains_any(positive, _CRM_READ_PATTERNS) or collection is not None) and not internal_crm_requested)
        )
        and (internal_crm_read or not _contains_any(positive, _CRM_READ_NEGATION_PATTERNS))
        and (internal_crm_read or not crm_write_requested)
        and (internal_crm_read or collection is not None or not _crm_write_prohibited(clause))
    )
    salesforce_query = _contains_any(positive, _SALESFORCE_QUERY_PATTERNS)
    connector_read = email_read or crm_read or salesforce_query
    # Trailing "summarize the messages/record" after a read is covered by list/read path.
    if (
        re.search(r"\bsummarize\b.{0,40}\b(?:messages?|emails?|records?|results?)\b", lower)
        and not connector_read
        and not internal_crm_requested
    ):
        return [], False, True
    # "from HubSpot CRM records" is a source qualifier for prospect research, not only CRM read.
    hubspot_as_source = bool(
        re.search(r"\bfrom\s+(?:the\s+)?hubspot\b", lower) or re.search(r"\bcompanies\b.*\bhubspot\b", lower)
    )
    explicit_prospect_research = bool(re.search(r"\b(?:prospects?|competitors?|companies\s+in)\b", lower))
    if (
        collection is None
        and not explicit_named_crm_request(clause)
        and _contains_any(lower, _RESEARCH_PATTERNS)
        and (not connector_read or explicit_prospect_research or hubspot_as_source)
    ):
        # Prefer market research when "companies in X from HubSpot" — source is HubSpot, job is discover.
        if hubspot_as_source and re.search(r"\bcompanies\s+in\b|\bprospects?\b", lower):
            outcomes.append("research_prospects")
        elif not connector_read or explicit_prospect_research:
            outcomes.append("research_prospects")
    if _contains_any(lower, _QUALIFY_PATTERNS) and not salesforce_query:
        outcomes.append("qualify_prospects")
    if _contains_any(positive, _OBSERVE_CONTACT_PATTERNS):
        outcomes.append("observe_contacts")
    if _contains_any(positive, _ENRICH_PATTERNS):
        outcomes.append("enrich_contacts")
    if email_read:
        outcomes.append("read_email")
    if crm_read and not (hubspot_as_source and "research_prospects" in outcomes):
        outcomes.append("read_crm")
    if salesforce_query:
        outcomes.append("query_salesforce")
    # A shared lexical observation may account for a clause whose wording
    # did not hit the legacy connector regex; the vocabulary owns outcome IDs.
    domain_outcomes: dict[str, CanonicalOutcome] = {
        "mail": "read_email",
        "calendar": "read_calendar",
        "profile": "read_business_profile",
        "revenue": "read_revenue",
        "github": "read_github",
        "salesforce": "query_salesforce",
    }
    local_reads = source_read_observations(clause, learned_terms=learned_terms)
    if learned_terms:
        local_reads = (
            *local_reads,
            *learned_temporal_observations(temporal_observations(clause, learned_terms=learned_terms), learned_terms),
        )
    for observation in local_reads:
        outcome = domain_outcomes.get(observation.source)
        if outcome is not None and outcome not in outcomes:
            outcomes.append(outcome)
    # Wave A operator reads (before write/publish so "linkedin profile" is not publish).
    if _contains_any(positive, _LINKEDIN_READ_PATTERNS) and not _contains_any(lower, _PUBLISH_PATTERNS):
        outcomes.append("read_linkedin")
    if _contains_any(positive, _GITHUB_READ_PATTERNS):
        outcomes.append("read_github")
    # Contacts read only when not a CRM write ("add/save to contacts").
    if (
        _contains_any(positive, _CONTACTS_READ_PATTERNS)
        and not _contains_any(lower, _CRM_UPDATE_PATTERNS)
        and not _contains_any(lower, _NO_EXTERNAL_ACTION_PATTERNS)
    ):
        outcomes.append("read_contacts")
    if _contains_any(positive, _DRAFT_PATTERNS):
        outcomes.append("prepare_outreach")
    if _contains_any(lower, _SEND_PATTERNS) and not _contains_any(lower, _NO_SEND_PATTERNS):
        outcomes.append("send_outreach")
    if _contains_any(positive, _CALENDAR_PATTERNS):
        outcomes.append("read_calendar")
    if crm_write_requested:
        outcomes.append("persist_internal_crm" if internal_crm_requested else "update_crm")
    if _contains_any(lower, _PUBLISH_PATTERNS) and not _contains_any(lower, _PUBLISH_NEGATION_PATTERNS):
        outcomes.append("publish_content")
    # Ability vocabulary: map short clauses like "score them" before marking unmatched.
    vocab_outcome = phrase_maps_to_outcome(positive)
    if vocab_outcome == "read_crm" and not crm_read:
        vocab_outcome = None
    if vocab_outcome in {"update_crm", "persist_internal_crm"} and not crm_write_requested:
        vocab_outcome = None
    if vocab_outcome is not None and vocab_outcome not in outcomes:
        outcomes.append(vocab_outcome)

    if (
        _crm_write_prohibited(clause)
        or _internal_crm_source_excluded(clause)
        or send_exclusion_observations(clause)
        or qualification_prohibition_spans(clause)
    ):
        return outcomes, True, True
    material = bool(outcomes) or _contains_any(
        lower,
        _NO_SEND_PATTERNS
        + _CONDITIONAL_SEND_PATTERNS
        + _CRM_UPDATE_PATTERNS
        + _CRM_NEGATION_PATTERNS
        + _PUBLISH_PATTERNS
        + _PUBLISH_NEGATION_PATTERNS
        + _NO_EXTERNAL_ACTION_PATTERNS
        + (_BUSINESS_PROFILE_READ_PATTERNS if profile_mission else ())
        + (
            r"\bapprov",
            r"\bdelet",
            r"\bcharg",
            r"\binvoice",
            r"\bfax\b",
            r"\bpurchase order\b",
            r"\bwire (?:transfer|money)\b",
            r"\btransfer funds\b",
            r"\bpay\b",
            r"\brefund\b",
            r"\bdelete\b",
            r"\bterminate\b",
            r"\breturn\b",
            r"\bcompare\b",
            r"\brecommend\b",
            r"\bidentify\s+(?:the\s+)?(?:missing\s+information|scheduling\s+conflicts|unresolved\s+commitments)\b",
        ),
    )
    if profile_context:
        material = True
        recognized = True
    # Bare location/count fragments treated as material when short.
    if not material and (re.search(r"\b\d+\b", lower) or len(clause.split()) <= 4):
        material = True
    recognized = (
        bool(outcomes)
        or profile_context
        or _contains_any(
            lower,
            _NO_SEND_PATTERNS + _CONDITIONAL_SEND_PATTERNS + _CRM_NEGATION_PATTERNS + _NO_EXTERNAL_ACTION_PATTERNS,
        )
    )
    if external_action_forbidden and re.search(
        r"\b(?:browse|contact|send|modify|perform)\b|\bexternal action\b", lower
    ):
        material = True
        recognized = True
    # Industry+location span is recognized material even without a verb.
    if profile_mission and _contains_any(lower, _BUSINESS_PROFILE_DELIVERABLE_PATTERNS):
        material = True
        recognized = True
    if _INDUSTRY_LOCATION.search(clause):
        material = True
        recognized = True
    return outcomes, material, recognized


def qualification_withdrawal_targets(text: str, selection: SemanticSelection) -> frozenset[str]:
    """Determine the bounded source-proven correction, not a provider decision.

    Preserve affirmative qualification or ambiguity; a global prohibition
    cannot silently erase separately requested qualification. A prohibition-only
    instruction also cannot be evidence for discovery.
    """
    if not qualification_prohibition_spans(text, qualification_concept_terms(selection)) or selection.conflicts:
        return frozenset()
    positive = operational_positive_spans(text)
    if any(
        _contains_any(span.lower(), _QUALIFY_PATTERNS)
        or any(hit.outcome == "qualify_prospects" for hit in match_outcome_phrases(span))
        for span in positive
    ) or qualification_terms_for_selection(text, selection):
        return frozenset()
    research_supported = any(
        _contains_any(span.lower(), _RESEARCH_PATTERNS)
        or any(hit.outcome == "research_prospects" for hit in match_outcome_phrases(span))
        for span in positive
    )
    return frozenset({"qualify_prospects"} if research_supported else {"qualify_prospects", "research_prospects"})


def _interpret_instruction_pass(
    instruction: str,
    *,
    profile_context: dict[str, Any] | None = None,
    spelling_enabled: bool | None = None,
    fuzzy_enabled: bool | None = None,
    semantic_selection: SemanticSelection | None = None,
    semantic_outcome_hints: frozenset[str] = frozenset(),
    semantic_outcome_withdrawals: frozenset[str] = frozenset(),
) -> MissionIntent:
    """Execute one interpretation pass without selecting jobs or granting authority."""

    raw_instruction = instruction
    text = instruction.strip()
    if not text:
        raise ValueError("instruction must be non-empty")

    # Settings are optional so unit tests stay free of full app config.
    if fuzzy_enabled is None:
        try:
            from backend.app.config import get_settings

            settings = get_settings()
            if fuzzy_enabled is None:
                fuzzy_enabled = bool(settings.mission_interpreter_fuzzy_enabled)
        except Exception:
            fuzzy_enabled = True if fuzzy_enabled is None else fuzzy_enabled

    norm = normalize_interpretation_source(raw_instruction, spelling_enabled=spelling_enabled)
    text = norm.normalized
    # Resolve concepts before intent construction. Job bindings are evaluated
    # separately by mission composition after job selection.
    if semantic_selection is None:
        semantic_selection = build_semantic_selection(
            instruction=text,
            requested_outcomes=(),
            selected_job_keys=(),
        )
    components_active: list[str] = list(dict.fromkeys([*_COMPONENTS_ACTIVE, *norm.components_active]))

    profile_context = profile_context or {}
    qualification_prohibitions, unresolved_qualification_scope = qualification_prohibition_observations(
        text, qualification_concept_terms(semantic_selection)
    )
    if semantic_outcome_withdrawals and (
        not semantic_outcome_withdrawals.issubset(qualification_withdrawal_targets(text, semantic_selection))
        or semantic_outcome_withdrawals.intersection(semantic_outcome_hints)
    ):
        raise ValueError("Ungrounded semantic outcome withdrawal")
    lower = directive_text(text).lower()
    positive = ". ".join(operational_positive_spans(text)).lower()
    learned_terms = learned_source_terms(semantic_selection)
    read_observations = source_read_observations(text, learned_terms=learned_terms)
    read_sources = {row.source for row in read_observations}
    occurrences = conditional_occurrences(text)
    conditional_relations = tuple(row.observation for row in occurrences)
    verified_selection = verified_result_selection(text)
    comparison_relations = comparison_observations(text)
    temporal_relations = temporal_observations(text, learned_terms=learned_terms)
    source_overrides = temporal_source_overrides(text, semantic_selection)
    if source_overrides:
        read_observations = tuple(
            dict.fromkeys((*read_observations, *learned_temporal_observations(temporal_relations, learned_terms)))
        )
    read_sources.update(row.source for row in read_observations)
    read_sources.update(source for row in temporal_relations for source in (row.before_source, row.after_source))
    quotation_relations = quoted_spans(text)
    references = reference_language_spans(text)
    if literal_identifier_reference(text):
        # Explicitly named opaque identifiers belong to reference language;
        # their internal words are not operations. Keep original text for audit.
        references = (text,)
        positive = ""
    lexical_frame = classify_lexical_frame(text)
    components_active.append("structured_lexical_frame")
    legacy_business_income_review = re.search(
        r"\breview\s+my\s+business\b.{0,120}\b(?:increase|grow|improve)\s+(?:my\s+)?income\b",
        lower,
    )
    profile_review_request = re.search(
        r"\b(?:review|use|assess|analy[sz]e)\b[^.!?]{0,100}"
        r"\b(?:the\s+)?(?:approved\s+)?business\s+profile\b",
        lower,
    )
    opportunity_request = re.search(
        r"\b(?:identify|find|suggest|recommend)\b[^.!?]{0,120}"
        r"\b(?:income|revenue|opportunit(?:y|ies))\b",
        lower,
    )
    business_income_review_requested = bool(
        legacy_business_income_review or (profile_review_request and opportunity_request)
    )
    evidence: list[InterpretationEvidence] = []
    clarifications: list[Clarification] = []
    context_requirements: list[str] = []
    for path, (value, source_text) in quoted_evidence_values(text).items():
        evidence.append(
            _evidence(
                field_path=path,
                source="explicit" if source_text is not None else "inferred_deterministic",
                source_text=source_text,
                normalized_value=value,
                confidence=1.0,
                rule_id="lexical.quoted_literal",
            )
        )
    if any(not quote.closed for quote in quotation_relations):
        context_requirements.append("quotation_unresolved")
        clarifications.append(
            Clarification(
                field="quotation",
                question="Where does the quoted text end? Please close the quotation or identify the literal text.",
                reason="An unmatched quotation delimiter leaves instruction scope unresolved.",
            )
        )
    for correction in norm.spelling_corrections:
        evidence.append(
            _evidence(
                field_path="normalized_instruction",
                source="normalized",
                source_text=correction.original,
                normalized_value=correction.replacement,
                confidence=correction.confidence,
                rule_id=f"spelling.{correction.source}",
            )
        )

    explicit_send_exclusions = send_exclusion_observations(text)
    no_send = _contains_any(lower, _NO_SEND_PATTERNS) or bool(explicit_send_exclusions)
    conditional_send = _contains_any(lower, _CONDITIONAL_SEND_PATTERNS)
    send_contradiction = (
        _contains_any(lower, _SEND_CONTRADICTION_PATTERNS) or (no_send and _contains_unnegated_send(lower))
    ) and not conditional_send
    wants_send = _contains_unnegated_send(positive if references else lower) and not conditional_send
    wants_business_profile = _contains_any(positive, _BUSINESS_PROFILE_READ_PATTERNS) or "profile" in read_sources
    uses_business_profile = _contains_any(positive, _BUSINESS_PROFILE_CONTEXT_PATTERNS)
    existing_prospect_followup = any(
        existing_prospect_followup_clause(span) for span in operational_positive_spans(text)
    )
    # Scope is specifically an existing-record draft; do not discard an
    # independently requested public research clause or send.
    existing_draft_only = existing_prospect_followup and all(
        existing_prospect_followup_clause(span) for span in operational_positive_spans(text)
    )
    wants_draft = _contains_any(positive, _DRAFT_PATTERNS) or existing_draft_only
    wants_qualify = _contains_any(lower, _QUALIFY_PATTERNS) or "qualify_prospects" in semantic_outcome_hints
    wants_email_read = _contains_any(positive, _EMAIL_READ_PATTERNS) or "mail" in read_sources
    internal_crm_requested = _contains_any(positive, _INTERNAL_CRM_PATTERNS)
    crm_write_requested = _contains_any(positive, _CRM_UPDATE_PATTERNS) and not _crm_write_prohibited(text)
    internal_crm_read = lexical_frame.internal_crm_read or _contains_any(positive, _INTERNAL_CRM_READ_PATTERNS)
    internal_crm_as_source = (
        re.search(r"\bfrom\s+(?:the\s+)?internal\s+(?:ajenda\s+)?crm\b", positive) is not None
        or re.search(r"\bfrom\s+(?:the\s+)?ajenda\s+internal\s+crm\b", positive) is not None
        or re.search(r"\b(?:already\s+)?saved\s+in\s+(?:the\s+)?(?:ajenda\s+)?internal\s+crm\b", positive) is not None
    )
    internal_crm_as_source = internal_crm_as_source or (
        lexical_frame.internal_crm_read
        and any(
            source_first_internal_retrieval(span)
            for kind, span in source_relation_spans(text)
            if kind == "internal_crm"
        )
    )
    explicit_internal_crm_read = bool(
        re.search(
            r"\b(?:review|inspect|read|check|list|query|summarize|compare|rank)\b"
            r"[^.!?]{0,120}\b(?:ajenda(?:['\u2019]s)?\s+crm|ajenda\s+internal\s+crm|internal\s+(?:ajenda\s+)?crm)\b",
            positive,
        )
    )
    if crm_write_requested and internal_crm_requested and not explicit_internal_crm_read:
        internal_crm_read = False
    # Read-back after a governed persistence is an acceptance/effect-verification
    # obligation of the write lane, not a second user-requested CRM read job.
    if _CRM_READBACK_VERIFICATION_PATTERN.search(positive) and not internal_crm_as_source:
        internal_crm_read = False
    explicit_hubspot_record_read = bool(re.search(r"\buse\s+(?:the\s+)?(?:hubspot|crm)\s+records?\b", positive))
    collection = crm_collection_observation(text)
    if collection is None and crm_collection_scope_missing(text):
        clarifications.append(
            Clarification(
                field="crm_collection_scope",
                question="Do you mean all matching HubSpot companies? Please restate the full collection, contacts, fields and any restrictions.",
                reason="Collection cardinality was not specified; refusing to widen the requested read.",
            )
        )
    unresolved_named_crm = explicit_named_crm_request(text)
    if unresolved_named_crm:
        clarifications.append(
            Clarification(
                field="crm_named_record",
                question="Which exact HubSpot company record should I read? Please restate the company name and any other requested actions.",
                reason="Explicit provider scope was recognized, but the named record could not be bound losslessly.",
            )
        )
    wants_crm_read = (
        (
            internal_crm_read
            or (
                (
                    explicit_hubspot_record_read
                    or unresolved_named_crm
                    or _contains_any(positive, _CRM_READ_PATTERNS)
                    or collection is not None
                )
                and not internal_crm_requested
            )
        )
        and (internal_crm_read or not _contains_any(positive, _CRM_READ_NEGATION_PATTERNS))
        and (internal_crm_read or explicit_hubspot_record_read or not crm_write_requested)
        and (
            internal_crm_read
            or explicit_hubspot_record_read
            or collection is not None
            or not _crm_write_prohibited(text)
        )
    )
    wants_salesforce_query = _contains_any(positive, _SALESFORCE_QUERY_PATTERNS) or "salesforce" in read_sources
    connector_read = wants_email_read or wants_crm_read or wants_salesforce_query
    explicit_prospect_research = bool(re.search(r"\b(?:prospects?|competitors?|companies\s+in)\b", lower))
    explicit_research_verb = bool(re.search(r"\b(?:research|discover|find)\b", lower))
    hubspot_as_research_source = bool(
        re.search(r"\bfrom\s+hubspot\b", lower) or re.search(r"\bcompanies\b.{0,80}\bhubspot\s+records?\b", lower)
    )
    direct_crm_record_read = _DIRECT_CRM_RECORD_READ.search(positive) is not None
    explicit_qualification_request = bool(re.search(r"\b(?:qualify|score|rank|rate|grade)\b", lower))
    crm_only_ranking = internal_crm_read and explicit_qualification_request and not explicit_research_verb
    if direct_crm_record_read and not explicit_qualification_request and not explicit_research_verb:
        wants_qualify = False
    # Direct CRM-record requests require the CRM authority as their source of
    # truth.  This prevents resolver fallback to public web discovery when the
    # adapter cannot represent an unsupported CRM scope (for example a market
    # wide location filter).
    if (internal_crm_read or internal_crm_as_source) and "internal_crm_source" not in context_requirements:
        context_requirements.append("internal_crm_source")
    elif direct_crm_record_read and not explicit_research_verb and "hubspot_source" not in context_requirements:
        context_requirements.append("hubspot_source")
    market_report = verified_market_report_observation(text)
    wants_research = market_report is not None or (
        collection is None
        and not unresolved_named_crm
        and _contains_any(lower, _RESEARCH_PATTERNS)
        and (not direct_crm_record_read or explicit_research_verb)
        and (not connector_read or explicit_prospect_research or hubspot_as_research_source)
    )
    if existing_draft_only:
        wants_research = False
        wants_crm_read = True
        if "internal_crm_source" not in context_requirements:
            context_requirements.append("internal_crm_source")
        context_requirements.append("existing_prospect_followup")
        evidence.append(
            _evidence(
                field_path="context_requirements.existing_prospect_followup",
                source="inferred_deterministic",
                source_text=next(
                    span for span in operational_positive_spans(text) if existing_prospect_followup_clause(span)
                ),
                normalized_value="existing_prospect_followup",
                confidence=0.95,
                rule_id="lexical.existing_prospect_followup",
            )
        )
    source_relations = source_relation_spans(text)
    source_kinds = {kind for kind, _ in source_relations}
    mixed_sources = {"internal_crm", "public"}.issubset(source_kinds)
    unresolved_research_source = "unresolved_research" in source_kinds
    relation_frequencies = Counter(kind for kind, _ in source_relations)
    repeated_source_operations = any(count > 1 for count in relation_frequencies.values())
    separate_source_operations = mixed_sources or unresolved_research_source or repeated_source_operations
    if mixed_sources or unresolved_research_source:
        # Retain both explicit operations even though the current compiler has
        # only one source mode. A capability gap must not delete user meaning.
        wants_research = True
        if "internal_crm" in source_kinds:
            wants_crm_read = True
            if "internal_crm_source" not in context_requirements:
                context_requirements.append("internal_crm_source")
        if mixed_sources:
            context_requirements.append("mixed_source_scope")
        if unresolved_research_source:
            context_requirements.append("unresolved_research_source")
    if repeated_source_operations:
        context_requirements.append("repeated_source_scope")
    # Keep prior evidence keys for one observation per source. Repeated
    # observations receive ordinal keys in source order, never overwrite.
    relation_records = [
        (kind, span, f"source_relations.{kind}" + (f".{index}" if relation_frequencies[kind] > 1 else ""))
        for index, (kind, span) in enumerate(source_relations)
    ]
    for source_kind, span, path in relation_records:
        evidence.append(
            _evidence(
                field_path=path,
                source="explicit",
                source_text=span[:240],
                normalized_value=source_kind,
                confidence=0.95,
                rule_id="lexical.explicit_source_relation",
            )
        )
    if internal_crm_as_source and not (mixed_sources or unresolved_research_source):
        # "From internal CRM" names the authoritative dataset. The verb
        # "find" must not also create a public-discovery branch.
        wants_research = False
    if crm_only_ranking and not (mixed_sources or unresolved_research_source):
        # Ranking persisted CRM records is qualification over an internal
        # source. The words "companies in ..." must not turn it into public
        # discovery unless the operator explicitly asks to research/find them.
        wants_research = False
    if unresolved_research_source:
        clarifications.append(
            Clarification(
                field="research_source",
                question="For the separate research request, should I use public sources or only the stored CRM records?",
                reason="The research operation is explicit, but its source is unresolved.",
            )
        )
    report_text = without_verified_result_reference(text)
    report_positive = ". ".join(operational_positive_spans(report_text)).lower()
    mail_request_summary = wants_email_read and any(
        mail_request_summary_clause(clause) for clause in _segment_clauses(text) if operational_positive_spans(clause)
    )
    if mail_request_summary:
        context_requirements.append("mail_request_summary")
    calendar_conflict_summary = "calendar" in read_sources and any(
        calendar_conflict_summary_clause(clause)
        for clause in _segment_clauses(text)
        if operational_positive_spans(clause)
    )
    if calendar_conflict_summary:
        context_requirements.append("calendar_conflict_summary")
        # The dependent conflict clause does not independently request prospect discovery.
        if not any(
            _contains_any(clause, _RESEARCH_PATTERNS) and not calendar_conflict_summary_clause(clause)
            for clause in _segment_clauses(text)
        ):
            wants_research = False
    joint_commitments = (
        joint_commitment_requested(text, learned_terms=learned_terms) and {"mail", "calendar"} <= read_sources
    )
    if joint_commitments:
        context_requirements.append("joint_commitment_summary")
        if not any(
            _contains_any(span, _RESEARCH_PATTERNS)
            and not joint_commitment_requested(span, learned_terms=learned_terms)
            and not joint_commitment_summary_clause(span)
            for span in operational_positive_spans(text)
        ):
            wants_research = False
    wants_research_report = (
        joint_commitments
        or calendar_conflict_summary
        or mail_request_summary
        or market_report is not None
        or _REPORT_SYNTHESIS_REQUEST.search(report_positive) is not None
        or (wants_research and service_comparison_requested(positive))
        or (
            wants_research
            and re.search(
                r"\breport\s+(?:only\s+)?(?:the\s+)?verified\s+(?:matches|results|companies|candidates)\b",
                report_positive,
            )
            is not None
        )
    ) and not business_income_review_requested
    if wants_research and wants_research_report and requested_service_report(report_positive):
        context_requirements.append("verified_service_report")
        if strongest_match_requested(positive) and explicit_service_breadth_requested(positive):
            context_requirements.append("verified_service_recommendation")
    if (
        wants_research_report
        and strongest_match_requested(positive)
        and not explicit_service_breadth_requested(positive)
    ):
        clarifications.append(
            Clarification(
                field="recommendation_criterion",
                question="What should determine the strongest match: breadth of verified services, a particular service, or another criterion?",
                reason="The requested recommendation has no confirmed comparison criterion.",
            )
        )
    # "Research companies in X from HubSpot" is market discovery using CRM as a source,
    # not a pure HubSpot record-read mission.
    if wants_research and hubspot_as_research_source and explicit_prospect_research:
        wants_crm_read = False
        connector_read = wants_email_read or wants_crm_read or wants_salesforce_query
    bound_contact_relation = collection is not None and collection.related_object == "contact"
    bound_missing_relation = collection is not None and bool(collection.missing_attribute_fields)
    bound_filter_relation = collection is not None and collection.attribute_filter is not None
    bound_collection_relation = bound_contact_relation or bound_missing_relation or bound_filter_relation
    contact_destination = (
        wants_research
        and crm_write_requested
        and not internal_crm_requested
        and not bound_collection_relation
        and not existing_draft_only
        and not ({"internal_crm_source", "hubspot_source"} & set(context_requirements))
        and contact_destination_requested(text)
    )
    if contact_destination:
        context_requirements.append("crm_contact_destination")
    wants_observe = (
        not existing_draft_only
        and not bound_collection_relation
        and (contact_destination or _contains_any(positive, _OBSERVE_CONTACT_PATTERNS))
    )
    # Enrich only when explicitly requested — not invented from draft+qualify.
    wants_enrich = _contains_any(positive, _ENRICH_PATTERNS)
    wants_calendar = _contains_any(positive, _CALENDAR_PATTERNS) or "calendar" in read_sources
    no_crm = _crm_write_prohibited(text)
    wants_crm = crm_write_requested
    wants_internal_crm = wants_crm and internal_crm_requested
    no_publish = _contains_any(lower, _PUBLISH_NEGATION_PATTERNS)
    wants_publish = _contains_any(lower, _PUBLISH_PATTERNS) and not no_publish
    publish_result_based = _PUBLISH_RESULT_BASED.search(lower) is not None
    # Wave A operator reads — fail closed against publish/write collisions.
    wants_linkedin_read = _contains_any(positive, _LINKEDIN_READ_PATTERNS) and not wants_publish
    wants_github_read = _contains_any(positive, _GITHUB_READ_PATTERNS) or "github" in read_sources
    wants_contacts_read = (
        not bound_collection_relation
        and _contains_any(positive, _CONTACTS_READ_PATTERNS)
        and not wants_crm
        and not _contains_any(lower, _NO_EXTERNAL_ACTION_PATTERNS)
    )

    outcomes: list[CanonicalOutcome] = []
    if wants_business_profile:
        outcomes.append("read_business_profile")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.read_business_profile",
                source="explicit",
                source_text=text[:240],
                normalized_value="read_business_profile",
                confidence=0.95,
                rule_id="profile.governed_memory_read",
            )
        )
    if wants_research:
        outcomes.append("research_prospects")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.research_prospects",
                source="inferred_deterministic",
                source_text=text[:200],
                normalized_value="research_prospects",
                confidence=0.9,
                rule_id="alias.research",
            )
        )
    if wants_research_report:
        outcomes.append("synthesize_research_report")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.synthesize_research_report",
                source="explicit",
                source_text=text[:240],
                normalized_value="synthesize_research_report",
                confidence=0.95,
                rule_id="deliverable.research_report",
            )
        )
    if wants_qualify and not (direct_crm_record_read and not explicit_qualification_request):
        outcomes.append("qualify_prospects")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.qualify_prospects",
                source="inferred_deterministic",
                source_text=text[:200],
                normalized_value="qualify_prospects",
                confidence=0.9,
                rule_id=(
                    "semantic_lattice.qualification_feedback"
                    if "qualify_prospects" in semantic_outcome_hints
                    else "alias.qualify"
                ),
            )
        )
    # Ability vocabulary layer (score/rank/… → canonical outcomes).
    for vocab_hit in (hit for span in operational_positive_spans(text) for hit in match_outcome_phrases(span)):
        # Phrase/pattern matching is intentionally broad for legacy connector
        # wording, but a negated CRM clause must never create a read_crm outcome.
        if bound_collection_relation and vocab_hit.outcome != "read_crm":
            continue
        if existing_draft_only and vocab_hit.outcome not in {"read_crm", "prepare_outreach"}:
            continue
        if vocab_hit.outcome == "read_crm" and not wants_crm_read:
            continue
        if vocab_hit.outcome in {"update_crm", "persist_internal_crm"} and (
            no_crm or ((internal_crm_read or _internal_crm_source_excluded(text)) and not crm_write_requested)
        ):
            continue
        if vocab_hit.outcome == "qualify_prospects" and direct_crm_record_read and not explicit_qualification_request:
            continue
        if vocab_hit.outcome == "read_contacts" and not wants_contacts_read:
            continue
        if vocab_hit.outcome not in outcomes:
            outcomes.append(vocab_hit.outcome)
            evidence.append(
                _evidence(
                    field_path=f"requested_outcomes.{vocab_hit.outcome}",
                    source="inferred_deterministic",
                    source_text=vocab_hit.source_text,
                    normalized_value=vocab_hit.outcome,
                    confidence=vocab_hit.confidence,
                    rule_id=vocab_hit.rule_id,
                )
            )
            if vocab_hit.outcome == "qualify_prospects":
                wants_qualify = True
            if vocab_hit.outcome == "observe_contacts":
                wants_observe = True
    if wants_observe:
        if "observe_contacts" not in outcomes:
            outcomes.append("observe_contacts")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.observe_contacts",
                source="explicit",
                normalized_value="observe_contacts",
                confidence=0.95,
                rule_id="alias.observe_contacts",
            )
        )
    if wants_enrich:
        outcomes.append("enrich_contacts")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.enrich_contacts",
                source="explicit",
                normalized_value="enrich_contacts",
                confidence=0.95,
                rule_id="alias.enrich",
            )
        )
    if wants_email_read and "read_email" not in outcomes:
        outcomes.append("read_email")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.read_email",
                source="explicit",
                normalized_value="read_email",
                confidence=0.95,
                rule_id="connector.gmail_read",
            )
        )
    if wants_crm_read and "read_crm" not in outcomes:
        outcomes.append("read_crm")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.read_crm",
                source="explicit",
                normalized_value="read_crm",
                confidence=0.95,
                rule_id="connector.hubspot_read",
            )
        )
    if business_income_review_requested and "review_business_income" not in outcomes:
        outcomes.append("review_business_income")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.review_business_income",
                source="inferred_deterministic",
                source_text=text[:240],
                normalized_value="review_business_income",
                confidence=0.9,
                rule_id="review.business_income",
            )
        )
    if "evaluate_goal_progress" in outcomes:
        evidence.append(
            _evidence(
                field_path="requested_outcomes.evaluate_goal_progress",
                source="explicit",
                source_text=text[:240],
                normalized_value="evaluate_goal_progress",
                confidence=0.95,
                rule_id="analysis.evaluate_goal_progress",
            )
        )
    # HubSpot-as-source prospect research: one research_prospects outcome (not dual read_crm).
    # Resolver uses context_requirements hubspot_source to require CRM-bound sales.research.
    if hubspot_as_research_source and "research_prospects" in outcomes:
        outcomes = [o for o in outcomes if o != "read_crm"]
        if "hubspot_source" not in context_requirements:
            context_requirements.append("hubspot_source")
    if _CRM_READBACK_VERIFICATION_PATTERN.search(lower) and not internal_crm_as_source:
        outcomes = [o for o in outcomes if o != "read_crm"]
    if wants_salesforce_query and "query_salesforce" not in outcomes:
        outcomes.append("query_salesforce")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.query_salesforce",
                source="explicit",
                normalized_value="query_salesforce",
                confidence=0.95,
                rule_id="connector.salesforce_query",
            )
        )
    if wants_draft:
        outcomes.append("prepare_outreach")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.prepare_outreach",
                source="inferred_deterministic",
                normalized_value="prepare_outreach",
                confidence=0.9,
                rule_id="alias.draft",
            )
        )
    if wants_send:
        outcomes.append("send_outreach")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.send_outreach",
                source="explicit",
                normalized_value="send_outreach",
                confidence=0.95,
                rule_id="alias.send",
            )
        )
    if wants_calendar:
        outcomes.append("read_calendar")
    if wants_linkedin_read and "read_linkedin" not in outcomes:
        outcomes.append("read_linkedin")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.read_linkedin",
                source="explicit",
                normalized_value="read_linkedin",
                confidence=0.95,
                rule_id="connector.linkedin_profile_read",
            )
        )
    if wants_github_read and "read_github" not in outcomes:
        outcomes.append("read_github")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.read_github",
                source="explicit",
                normalized_value="read_github",
                confidence=0.95,
                rule_id="connector.github_repo_read",
            )
        )
    if wants_contacts_read and "read_contacts" not in outcomes:
        outcomes.append("read_contacts")
        evidence.append(
            _evidence(
                field_path="requested_outcomes.read_contacts",
                source="explicit",
                normalized_value="read_contacts",
                confidence=0.95,
                rule_id="connector.google_contacts_read",
            )
        )

    if wants_crm:
        if wants_internal_crm:
            outcomes = [item for item in outcomes if item != "update_crm"]
        outcomes.append("persist_internal_crm" if wants_internal_crm else "update_crm")
    if wants_publish:
        outcomes.append("publish_content")

    # Calendar write/create language is understood via connector schema but not runtime-bound.
    calendar_write_requested = _contains_any(
        positive if calendar_write_exclusion_observations(text) else lower, _CALENDAR_MUTATION_PATTERNS
    )
    calendar_read_intent = bool(
        re.search(
            r"\b(?:what(?:'s| is)|show|check|read|upcoming|brief(?:ing)?)\b.{0,40}\b(?:calend[ae]r|schedule)\b"
            r"|\b(?:calend[ae]r|schedule)\b.{0,40}\b(?:what|show|check|read|upcoming|brief)\b",
            lower,
            flags=re.IGNORECASE,
        )
    )
    if calendar_write_requested and "read_calendar" in outcomes and not calendar_read_intent:
        outcomes = [o for o in outcomes if o != "read_calendar"]

    # Calendar read evidence must be available to existing confidence consumers
    # regardless of whether the observed source name is shared or tenant-local.
    # Do not revive a read outcome removed by calendar mutation interpretation.
    if "read_calendar" in outcomes:
        for observation in read_observations:
            if observation.source == "calendar" and observation.operation != "compare":
                evidence.append(
                    _evidence(
                        field_path="requested_outcomes.read_calendar",
                        source="explicit",
                        source_text=observation.span[:1000],
                        normalized_value="read_calendar",
                        confidence=0.95,
                        rule_id="lexical.source_read_relation",
                    )
                )
                break

    read_domain_outcomes: dict[str, CanonicalOutcome] = {"revenue": "read_revenue"}
    for observation in read_observations:
        outcome = read_domain_outcomes.get(observation.source)
        if outcome is not None and outcome not in outcomes:
            outcomes.append(outcome)
            evidence.append(
                _evidence(
                    field_path=f"requested_outcomes.{outcome}",
                    source="explicit",
                    source_text=observation.span[:1000],
                    normalized_value=outcome,
                    confidence=0.95,
                    rule_id="lexical.source_read_relation",
                )
            )

    for observation_index, observation in enumerate(read_observations):
        if observation.canonical_span is not None:
            evidence.append(
                _evidence(
                    field_path=f"semantic_source_reads.{observation_index}",
                    source="explicit",
                    source_text=observation.span[:1000],
                    normalized_value=observation.source,
                    confidence=0.95,
                    rule_id="lexical.learned_source_read_relation",
                )
            )

    # Optional fuzzy candidates only for unresolved outcome language (never ability select).
    # Use set[str] so mypy accepts the fuzzy helper signature (not a Literal union set).
    fuzzy_already: set[str] = {str(item) for item in outcomes}
    # Explicit draft language is already handled by the deterministic draft
    # patterns; prevent fuzzy matching from misclassifying "prepare drafts" as
    # the unrelated accounting outcome "prepare invoice drafts".
    if wants_draft:
        fuzzy_already.add("prepare_outreach")
        fuzzy_already.add("prepare_invoice_drafts")
    if calendar_write_requested and not calendar_read_intent:
        # Do not let fuzzy re-introduce read_calendar from "my calendar" / "schedule" aliases.
        fuzzy_already.add("read_calendar")
    fuzzy_hits, fuzzy_components = fuzzy_outcome_candidates(
        ". ".join(operational_positive_spans(without_verified_result_reference(text))),
        enabled=bool(fuzzy_enabled),
        already=fuzzy_already,
    )
    components_active.extend(c for c in fuzzy_components if c not in components_active)
    medium_fuzzy: list[str] = []
    for fuzzy_hit in fuzzy_hits:
        if bound_collection_relation and fuzzy_hit.outcome != "read_crm":
            continue
        if fuzzy_hit.outcome == "read_crm" and (no_crm or not wants_crm_read):
            continue
        # Mentioning internal CRM records as a read source must not be
        # promoted by fuzzy vocabulary into a CRM write outcome.
        if fuzzy_hit.outcome in {"update_crm", "persist_internal_crm"} and (
            no_crm or ((internal_crm_read or _internal_crm_source_excluded(text)) and not crm_write_requested)
        ):
            continue
        if fuzzy_hit.outcome == "send_outreach" and (no_send or conditional_send):
            continue
        # Browser deliverable language such as "return the final URL" can
        # score falsely against the legacy "return the contact info" alias.
        # Once an explicit web observation is present, require actual contact
        # wording before admitting observe_contacts from fuzzy matching.
        if (
            fuzzy_hit.outcome == "observe_contacts"
            and ("observe_web_page" in outcomes or "evaluate_goal_progress" in outcomes)
            and not _contains_any(positive, _OBSERVE_CONTACT_PATTERNS)
        ):
            continue
        fuzzy_connector_guards = {
            "read_email": wants_email_read,
            "read_business_profile": wants_business_profile,
            "read_crm": wants_crm_read,
            "read_calendar": wants_calendar,
            "read_linkedin": wants_linkedin_read,
            "read_github": wants_github_read,
            "read_contacts": wants_contacts_read,
            "query_salesforce": wants_salesforce_query,
        }
        if existing_draft_only and fuzzy_hit.outcome not in {"read_crm", "prepare_outreach"}:
            continue
        if fuzzy_hit.outcome in fuzzy_connector_guards and not fuzzy_connector_guards[fuzzy_hit.outcome]:
            continue
        if fuzzy_hit.band == "high" and fuzzy_hit.outcome not in outcomes:
            if calendar_write_requested and not calendar_read_intent and fuzzy_hit.outcome == "read_calendar":
                continue
            outcomes.append(fuzzy_hit.outcome)
            evidence.append(
                _evidence(
                    field_path=f"requested_outcomes.{fuzzy_hit.outcome}",
                    source="inferred_fuzzy",
                    source_text=fuzzy_hit.matched_alias,
                    normalized_value=fuzzy_hit.outcome,
                    confidence=min(0.89, fuzzy_hit.score / 100.0),
                    rule_id="fuzzy.outcome_high",
                )
            )
        elif fuzzy_hit.band == "medium":
            medium_fuzzy.append(f"{fuzzy_hit.matched_alias}≈{fuzzy_hit.outcome}({fuzzy_hit.score:.0f})")

    if semantic_outcome_withdrawals:
        outcomes = [outcome for outcome in outcomes if outcome not in semantic_outcome_withdrawals]
        evidence = [
            entry
            for entry in evidence
            if not (
                entry.field_path.startswith("requested_outcomes.")
                and entry.normalized_value in semantic_outcome_withdrawals
            )
        ]

    # An explicit reference-language-only request is understood as outside
    # the current work catalog; mentioned action verbs are not directives.
    if references and not positive:
        outcomes.clear()
        evidence = [entry for entry in evidence if not entry.field_path.startswith("requested_outcomes.")]
    if references:
        context_requirements.append("reference_language_scope")
    # Preserve conditional structure independently of execution support.
    if conditional_relations:
        context_requirements.append("conditional_operation_scope")
        for index, relation in enumerate(conditional_relations):
            for field, conditional_value in (
                ("connective", relation.connective),
                ("condition", relation.condition),
                ("consequent", relation.consequent),
                ("alternative", relation.alternative),
            ):
                if conditional_value is not None:
                    evidence.append(
                        _evidence(
                            field_path=f"conditional_relations.{index}.{field}",
                            source="explicit",
                            source_text=conditional_value[:1000],
                            normalized_value=conditional_value[:1000],
                            confidence=0.95,
                            rule_id="lexical.conditional_relation",
                        )
                    )
            for field, conditional_value in (("parent", relation.parent), ("parent_branch", relation.parent_branch)):
                if conditional_value is not None:
                    evidence.append(
                        _evidence(
                            field_path=f"conditional_relations.{index}.{field}",
                            source="inferred_deterministic",
                            normalized_value=conditional_value,
                            confidence=0.95,
                            rule_id="lexical.conditional_relation",
                        )
                    )

        for path, (value, source_text) in conditional_predicate_evidence(text).items():
            evidence.append(
                _evidence(
                    field_path=path,
                    source="explicit" if source_text is not None else "inferred_deterministic",
                    source_text=source_text,
                    normalized_value=value,
                    confidence=0.95,
                    rule_id="lexical.conditional_predicate",
                )
            )

    if (
        wants_email_read
        and wants_draft
        and not any(
            outcome in outcomes
            for outcome in ("research_prospects", "qualify_prospects", "enrich_contacts", "read_crm")
        )
        and re.search(r"\bdraft\s+(?:(?:an?|the)\s+)?(?:email|reply|response|message)\b", positive)
    ):
        context_requirements.append("inbox_draft_scope")
    if temporal_relations:
        context_requirements.append("temporal_operation_scope")
        for path, (value, source_text) in temporal_evidence_values(text, learned_terms=learned_terms).items():
            evidence.append(
                _evidence(
                    field_path=path,
                    source="explicit" if source_text is not None else "inferred_deterministic",
                    source_text=source_text,
                    normalized_value=value,
                    confidence=0.95,
                    rule_id="lexical.temporal_relation",
                )
            )
    for path, (value, source_text) in event_graph_evidence(text, learned_terms=learned_terms).items():
        evidence.append(
            _evidence(
                field_path=path,
                source="explicit" if source_text is not None else "inferred_deterministic",
                source_text=source_text,
                normalized_value=value,
                confidence=0.95,
                rule_id="lexical.semantic_event",
            )
        )
    if comparison_relations:
        context_requirements.append("comparison_scope")
        for index, comparison in enumerate(comparison_relations):
            additional = tuple(
                ("additional_operand" if n == 1 else f"additional_operand_{n}", operand_value)
                for n, operand_value in enumerate(comparison.additional, 1)
            )
            metric = (("metric", comparison.metric),) if comparison.metric is not None else ()
            for field, operand_value in (("left", comparison.left), ("right", comparison.right), *additional, *metric):
                evidence.append(
                    _evidence(
                        field_path=f"comparison_relations.{index}.{field}",
                        source="explicit",
                        source_text=operand_value[:1000],
                        normalized_value=operand_value[:1000],
                        confidence=0.95,
                        rule_id="lexical.comparison_relation",
                    )
                )

    # Structured send policy (authoritative for downstream).
    # Conditional approval outranks bare "do not send" when both appear
    # ("do not send anything until I approve").
    constraints: list[str] = []
    forbidden: list[str] = []
    contradictions: list[Contradiction] = []
    for token, candidates in uncertain_negative_operations(text):
        clarifications.append(
            Clarification(
                field="prohibition_scope",
                question=f"Which operation must be excluded: '{token}' ({', '.join(candidates)})?",
                reason="An explicit restriction has an uncertain operation; its meaning cannot be silently dropped.",
            )
        )
    for operand in unresolved_negative_evaluation_operands(text, qualification_concept_terms(semantic_selection)):
        clarifications.append(
            Clarification(
                field="prohibition_scope",
                question=f"What does the restriction '{operand[:240]}' refer to, so I can preserve it?",
                reason="The explicit evaluation restriction has an unresolved operand; its meaning cannot be silently dropped.",
            )
        )
    if unresolved_qualification_scope:
        clarifications.append(
            Clarification(
                field="qualification_scope",
                question="Should qualification be excluded entirely, or only under a particular condition or scope?",
                reason="The qualification exclusion is conditional, questioned, or not globally scoped.",
            )
        )
    if qualification_prohibitions:
        constraints.append("Do not qualify prospects")
        # Existing action identifiers and ordinary composition restriction contract.
        # No new runtime authority, job owner or admission predicate.
        forbidden.extend(["qualify_prospects", "sales.qualify", "sales.score_lead"])
        for span in qualification_prohibitions:
            evidence.append(
                _evidence(
                    field_path="forbidden_canonical_outcomes.qualify_prospects",
                    source="explicit",
                    source_text=span,
                    normalized_value="qualify_prospects",
                    confidence=0.95,
                    rule_id="lexical.qualification_prohibition",
                )
            )
        if not unresolved_qualification_scope and not qualification_withdrawal_targets(text, semantic_selection):
            clarifications.append(
                Clarification(
                    field="qualification_scope",
                    question="Should I qualify prospects or leave them unqualified?",
                    reason="Qualification evidence and an explicit prohibition coexist; their scope is unresolved.",
                )
            )
    if send_contradiction:
        contradictions.append(
            Contradiction(
                field_path="send_policy",
                first_span="send",
                second_span="do not send",
                first_value="allow",
                second_value="forbid",
                risk="high",
                resolution_status="unresolved",
                rule_id="contradiction.send_allow_forbid",
            )
        )
        clarifications.append(
            _restatement(
                field="send_policy",
                understood="the mission contains both send and do-not-send instructions",
                missing="the external-send policy is contradictory",
                include_instruction="one unambiguous choice: draft only, send now, or send only after approval",
                reason="Contradictory external-effect instructions fail closed.",
            )
        )
    if _internal_crm_source_excluded(text):
        constraints.append("Do not use the internal CRM as a source")
        if "internal_crm" in source_kinds:
            excluded_span = next(
                span for span in partition_clause_polarity(text)[1] if _CRM_SOURCE_EXCLUSION.search(span)
            )
            contradictions.append(
                Contradiction(
                    field_path="internal_crm_source",
                    first_span=next(span for kind, span in source_relations if kind == "internal_crm")[:500],
                    second_span=excluded_span[:500],
                    first_value="use_internal_crm",
                    second_value="exclude_internal_crm",
                    rule_id="contradiction.internal_crm_use_forbid",
                )
            )
            clarifications.append(
                Clarification(
                    field="internal_crm_source",
                    question="Should I read the internal CRM records, or exclude the internal CRM from this request?",
                    reason="The request contains conflicting instructions about the internal CRM source.",
                )
            )
    public_exclusions = [span for span in partition_clause_polarity(text)[1] if _PUBLIC_SOURCE_EXCLUSION.search(span)]
    scoped_public_exclusions = [
        span for span in public_exclusions if _PUBLIC_CRM_VERIFICATION_EXCLUSION.fullmatch(span)
    ]
    for span in scoped_public_exclusions:
        constraints.append("Do not use public sources to verify CRM records")
        evidence.append(
            _evidence(
                field_path="source_relations.internal_crm.verification_exclusion",
                source="explicit",
                source_text=span[:240],
                normalized_value="exclude_public_verification",
                confidence=0.95,
                rule_id="lexical.scoped_source_exclusion",
            )
        )
    public_exclusion = next((span for span in public_exclusions if span not in scoped_public_exclusions), None)
    if public_exclusion is not None:
        if "Do not use public sources" not in constraints:
            constraints.append("Do not use public sources")
        if "public" in source_kinds:
            contradictions.append(
                Contradiction(
                    field_path="public_source",
                    first_span=next(span for kind, span in source_relations if kind == "public")[:500],
                    second_span=public_exclusion[:500],
                    first_value="use_public_sources",
                    second_value="exclude_public_sources",
                    rule_id="contradiction.public_source_use_forbid",
                )
            )
            clarifications.append(
                Clarification(
                    field="public_source",
                    question="Should I research using public sources, or exclude public sources from this request?",
                    reason="The request contains conflicting instructions about public sources.",
                )
            )
    write_policy = StructuredPolicy()
    if no_crm:
        if collection is not None:
            write_policy = StructuredPolicy(
                mode="forbid",
                condition="none",
                source="explicit",
                confidence=0.95,
                rule_id="policy.collection_write_forbidden",
            )
            evidence.append(
                _evidence(
                    field_path="write_policy",
                    source="explicit",
                    source_text=next(
                        (
                            span
                            for span in partition_clause_polarity(directive_text(text))[1]
                            if _crm_write_prohibited(span)
                        ),
                        None,
                    ),
                    normalized_value="forbid",
                    confidence=0.95,
                    rule_id="policy.collection_write_forbidden",
                )
            )
        forbidden.append("gtm.crm_upsert")
        forbidden.append("record.write")
        constraints.append("Do not write contacts or CRM records")
        if "update_crm" in outcomes:
            outcomes = [o for o in outcomes if o != "update_crm"]
        if "persist_internal_crm" in outcomes:
            outcomes = [o for o in outcomes if o != "persist_internal_crm"]
    calendar_write_exclusions = calendar_write_exclusion_observations(text)
    if calendar_write_exclusions:
        constraints.append("Do not change the calendar")
        forbidden.append("calendar.create_event")
        for span in calendar_write_exclusions:
            evidence.append(
                _evidence(
                    field_path="forbidden_actions.calendar.create_event",
                    source="explicit",
                    source_text=span,
                    normalized_value="calendar.create_event",
                    confidence=0.95,
                    rule_id="lexical.calendar_write_exclusion",
                )
            )
    if no_publish:
        forbidden.append("gtm.social_publish")
        constraints.append("Do not publish or post to social channels")
        if "publish_content" in outcomes:
            outcomes = [o for o in outcomes if o != "publish_content"]
    if conditional_send:
        send_policy = SendPolicy(
            mode="conditional",
            condition="approval",
            source="explicit",
            confidence=0.95,
            rule_id="policy.send_after_approval",
        )
        constraints.append("Send only after approval")
        forbidden.append("gtm.email_send")
        evidence.append(
            _evidence(
                field_path="send_policy",
                source="explicit",
                normalized_value="conditional:approval",
                confidence=0.95,
                rule_id="policy.send_after_approval",
            )
        )
        # Desired but deferred — do not emit send_outreach as ready outcome.
        if "send_outreach" in outcomes:
            outcomes = [o for o in outcomes if o != "send_outreach"]
    elif no_send or (wants_draft and not wants_send):
        send_policy = SendPolicy(
            mode="forbid",
            condition="none",
            source="explicit" if no_send else "inferred_deterministic",
            confidence=0.98 if no_send else 0.9,
            rule_id="negation.no_send" if no_send else "negation.draft_only",
        )
        constraints.append("Do not send messages")
        forbidden.extend(["gtm.email_send"])
        if "send_outreach" in outcomes:
            outcomes = [o for o in outcomes if o != "send_outreach"]
        evidence.append(
            _evidence(
                field_path="send_policy",
                source=send_policy.source,
                source_text=explicit_send_exclusions[0] if explicit_send_exclusions else None,
                normalized_value="forbid",
                confidence=send_policy.confidence,
                rule_id=send_policy.rule_id,
            )
        )
    elif wants_send:
        send_policy = SendPolicy(
            mode="allow",
            condition="none",
            source="explicit",
            confidence=0.9,
            rule_id="policy.send_allow",
        )
        evidence.append(
            _evidence(
                field_path="send_policy",
                source="explicit",
                normalized_value="allow",
                confidence=0.9,
                rule_id="policy.send_allow",
            )
        )
    else:
        send_policy = SendPolicy(mode="unknown", condition="none", source="unresolved", confidence=0.0)

    count_observation = _source_count_observation(relation_records[0][1]) if len(relation_records) == 1 else None
    local_token, count_modifier = count_observation if count_observation is not None else (None, None)
    # Once the source operation is identified, unrelated dates and identifiers
    # outside that operation cannot supply its quantity.
    count = _extract_count(directive_text(text)) if not relation_records else None
    observed_count = None
    if local_token is not None:
        observed_count = (
            (local_token.lstrip("0") or "0")
            if local_token.isdigit()
            else str(_WORD_COUNTS.get(local_token, local_token))
        )
        count = (
            int(observed_count)
            if count_modifier is None
            and observed_count.isdigit()
            and len(observed_count) <= 2
            and 1 <= int(observed_count) <= 50
            else None
        )
    if verified_selection is not None and not separate_source_operations:
        count = _extract_count(verified_selection.antecedent_span)
    if market_report is not None and not separate_source_operations:
        count = market_report.quantity
        local_token = market_report.quantity_token
    qualification_count = _extract_qualification_count(text)
    quantity: int | None
    quantity_provenance: ProvenanceSource | None
    if separate_source_operations:
        # Do not flatten independently scoped quantities into one global limit.
        quantity = None
        quantity_provenance = None
        for _, span, path in relation_records:
            local_observation = _source_count_observation(span)
            local_token, modifier = local_observation if local_observation is not None else (None, None)
            if local_token is not None:
                # This observation is not the executable requested_quantity.
                # Retain 51 rather than silently substituting the limit or a default.
                local_count = (
                    (local_token.lstrip("0") or "0")
                    if local_token.isdigit()
                    else str(_WORD_COUNTS.get(local_token, local_token))
                )
                rule = (
                    "lexical.source_relation_quantity"
                    if modifier is None and local_count.isdigit()
                    else "lexical.source_relation_quantity_expression"
                )
                if len(local_count) <= 1000:
                    evidence.append(
                        _evidence(
                            field_path=f"{path}.quantity",
                            source="explicit",
                            source_text=span[:240],
                            normalized_value=local_count,
                            confidence=0.95,
                            rule_id=rule,
                        )
                    )
                    if modifier:
                        evidence.append(
                            _evidence(
                                field_path=f"{path}.quantity_modifier",
                                source="explicit",
                                source_text=span[:240],
                                normalized_value=modifier,
                                confidence=0.95,
                                rule_id="entity.quantity_modifier",
                            )
                        )
    elif observed_count is not None and count is None:
        # Preserve explicit meaning without pretending zero or excessive counts
        # can be converted to an executable limit. Existing planner owns support.
        quantity = None
        quantity_provenance = None
        evidence.append(
            _evidence(
                field_path="requested_quantity",
                source="explicit",
                source_text=local_token,
                normalized_value=observed_count[:1000],
                confidence=0.95,
                rule_id="entity.quantity_observed",
            )
        )
        context_requirements.append("quantity_scope_unsupported")
        if count_modifier:
            evidence.append(
                _evidence(
                    field_path="requested_quantity_modifier",
                    source="explicit",
                    source_text=relation_records[0][1][:240],
                    normalized_value=count_modifier,
                    confidence=0.95,
                    rule_id="entity.quantity_modifier",
                )
            )
        if observed_count == "0":
            clarifications.append(
                Clarification(
                    field="requested_quantity",
                    question="Did you intend no records, or a different quantity?",
                    reason="Zero is explicit; the current retrieval plan requires a positive count.",
                )
            )
    elif count is not None:
        quantity = count
        quantity_provenance = "explicit"
        evidence.append(
            _evidence(
                field_path="requested_quantity",
                source="explicit",
                source_text=local_token or str(count),
                normalized_value=str(count),
                confidence=0.95,
                rule_id="entity.quantity",
            )
        )
    elif (
        any(o in outcomes for o in ("research_prospects", "qualify_prospects"))
        or bool(qualification_terms_for_selection(text, semantic_selection))
    ) and not (
        qualification_prohibitions
        and "research_prospects" in qualification_withdrawal_targets(text, semantic_selection)
    ):
        # Default quantity only for a source-grounded prospect operation — not
        # a concept noun, draft, or calendar request. Ground it on the first
        # pass as well as semantic replay so adding a recognized outcome cannot
        # mutate the immutable quantity contract.
        quantity = 3
        quantity_provenance = "system_default"
        evidence.append(
            _evidence(
                field_path="requested_quantity",
                source="system_default",
                normalized_value="3",
                confidence=0.55,
                rule_id="default.quantity_3",
            )
        )
    else:
        quantity = None
        quantity_provenance = None

    if separate_source_operations:
        entities = []
        for source_kind, span, path in relation_records:
            # Use the existing extractor on local source context, not concatenated
            # clauses. Strip explicit discourse prefix, retaining the evidence.
            local_text = re.sub(r"^separately\s+", "", span, flags=re.I)
            local_text = re.sub(
                r"^(?:using|with)\s+public\s+(?:sources?|data|records?)\s*,\s*", "", local_text, flags=re.I
            )
            for entity in _extract_target_entities(local_text):
                attrs = {**entity.attributes, "source_relation": source_kind, "source_relation_path": path}
                entities.append(entity.model_copy(update={"attributes": attrs}))
    else:
        entities = _extract_target_entities(text)
    if not entities and wants_crm_read and not separate_source_operations:
        entities = _extract_connector_company(text)
    # Multiple explicit market scopes are valid only when the instruction
    # clearly asks for a combined comparison. Exclusive wording such as
    # "but only" is a contradiction, not a second executable target. Fail
    # closed before job/ability resolution so downstream actions cannot mix
    # locations or industries from one ambiguous mission.
    market_entities = [
        entity for entity in entities if entity.type == "company" and entity.industry and entity.location
    ]
    exclusive_scope = bool(re.search(r"\b(?:but\s+only|instead|rather\s+than)\b", text, re.IGNORECASE))
    if exclusive_scope and len(market_entities) > 1:
        first, second = market_entities[0], market_entities[1]
        contradictions.append(
            Contradiction(
                field_path="target_entities.industry_location",
                first_span=f"{first.industry} in {first.location}",
                second_span=f"{second.industry} in {second.location}",
                first_value=f"{first.industry}|{first.location}",
                second_value=f"{second.industry}|{second.location}",
                risk="high",
                resolution_status="unresolved",
                rule_id="contradiction.target_scope_exclusive",
            )
        )
        clarifications.append(
            _restatement(
                field="target_scope",
                understood=f"the mission names both {first.industry} in {first.location} and {second.industry} in {second.location}",
                missing="the target industry and location are contradictory",
                include_instruction="one target industry and one location, or an explicit comparison request",
                reason="Contradictory target scope fails closed before runtime work is admitted.",
            )
        )
    if hubspot_as_research_source and "research_prospects" in outcomes and entities:
        head = entities[0]
        attrs = dict(head.attributes or {})
        attrs["research_source"] = "hubspot"
        entities[0] = head.model_copy(update={"attributes": attrs})
    # Named email recipients (draft-to-X without inventing discovery).
    for email_match in re.finditer(
        r"\b([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b",
        text,
    ):
        email = email_match.group(1)
        if not any((e.email or "").lower() == email.lower() for e in entities):
            entities.append(
                TargetEntity(
                    type="recipient",
                    name=email.split("@")[0],
                    email=email,
                    provenance="explicit",
                    confidence=0.95,
                )
            )
            evidence.append(
                _evidence(
                    field_path="target_entities.email",
                    source="explicit",
                    source_text=email,
                    normalized_value=email,
                    confidence=0.95,
                    rule_id="entity.email_recipient",
                )
            )
    if entities and entities[0].type == "competitor_set" and entities[0].name:
        evidence.append(
            _evidence(
                field_path="target_entities[0]",
                source="explicit",
                source_text=(
                    f"competitors of {entities[0].name}"
                    + (f" in {entities[0].location}" if entities[0].location else "")
                ),
                normalized_value=f"competitors_of|{entities[0].name}|{entities[0].location or ''}",
                confidence=entities[0].confidence,
                rule_id="entity.competitors_of",
            )
        )
        label = f"competitors of {entities[0].name}" + (f" in {entities[0].location}" if entities[0].location else "")
    elif entities and entities[0].industry:
        evidence.append(
            _evidence(
                field_path="target_entities[0]",
                source="explicit",
                source_text=f"{entities[0].industry} in {entities[0].location}",
                normalized_value=f"{entities[0].industry}|{entities[0].location}",
                confidence=entities[0].confidence,
                rule_id="entity.industry_location",
            )
        )
        label = f"{entities[0].industry or 'target'} in {entities[0].location or 'specified market'}"
    elif entities and entities[0].email:
        label = entities[0].email
    elif entities and entities[0].type == "company_collection":
        collection_observation = crm_collection_observation(text)
        if collection_observation is not None:
            evidence.append(
                _evidence(
                    field_path="target_entities[0]",
                    source="explicit",
                    source_text=collection_observation.span[:240],
                    normalized_value=f"hubspot:company:{collection_observation.selection}",
                    confidence=entities[0].confidence,
                    rule_id="lexical.crm_collection",
                )
            )
            for collection_relation in collection_observation.relations:
                kind, span = collection_relation.kind, collection_relation.span
                if kind == "contact":
                    field_path = "target_entities[0].attributes.related_object"
                    value = "company:associated:contact"
                    rule = "lexical.crm_collection_reference"
                elif kind == "missing":
                    field_path = "target_entities[0].attributes.missing_attribute_fields"
                    value = "company:missing:" + ",".join(collection_relation.values)
                    rule = "lexical.crm_collection_attribute_predicate"
                elif kind == "filter" and collection_observation.attribute_filter:
                    field_path = "target_entities[0].attributes.company_attribute_filter"
                    value = f"company:{collection_observation.attribute_filter[0]}:equals:{collection_observation.attribute_filter[1]}"
                    rule = "lexical.crm_collection_attribute_predicate"
                else:
                    continue
                evidence.append(
                    _evidence(
                        field_path=field_path,
                        source="explicit",
                        source_text=span[:240],
                        normalized_value=value,
                        confidence=0.95,
                        rule_id=rule,
                    )
                )
        label = "all companies in HubSpot"
    elif entities and entities[0].name:
        label = entities[0].name
    else:
        label = "the requested market"

    # Clause coverage
    clause_models: list[InterpretedClause] = []
    unmatched: list[InterpretedClause] = []
    protected_entity_spans = [
        entity.name for entity in entities if isinstance(entity.name, str) and entity.name.strip()
    ]
    # A standalone reporting constraint may follow a policy sentence. Retain
    # its exact branch evidence and leave execution support to the planner.
    report_constraints = {
        text[row.start : row.end].strip()
        for row in occurrences
        if row.observation.parent is None
        and row.observation.alternative is None
        and re.fullmatch(
            r"(?:report|return|include|show|list)\s+only\s+(?:the\s+)?verified\s+(?:results|matches|companies|records|candidates)",
            row.observation.consequent,
            re.I,
        )
    }
    clauses: list[str] = []
    if verified_selection is not None:
        row = verified_selection.occurrence
        condition_clause = text[row.start : row.end].strip(" .;")
        report_constraints.add(condition_clause)
        segments = [
            *(
                _segment_clauses(text[: row.start], protected_spans=protected_entity_spans)
                if text[: row.start].strip(" .;")
                else []
            ),
            condition_clause,
            *(
                _segment_clauses(text[row.end :], protected_spans=protected_entity_spans)
                if text[row.end :].strip(" .;")
                else []
            ),
        ]
    else:
        segments = _segment_clauses(text, protected_spans=protected_entity_spans)
    for segment in segments:
        prefix, separator, remainder = segment.partition(". ")
        if separator and prefix in qualification_prohibitions and remainder in report_constraints:
            clauses.extend((prefix, remainder))
        else:
            clauses.append(segment)
    if bound_collection_relation and collection is not None and len(collection.relations) > 1:
        clauses = [collection.span, *(relation.span for relation in collection.relations)]
    for index, clause_text in enumerate(clauses):
        mapped, material, recognized = _classify_clause(
            clause_text,
            profile_mission=wants_business_profile,
            external_action_forbidden=_contains_any(lower, _NO_EXTERNAL_ACTION_PATTERNS),
            business_income_review=business_income_review_requested,
            goal_progress_evaluation="evaluate_goal_progress" in outcomes,
            learned_terms=learned_terms,
        )
        if joint_commitments:
            if joint_mail_calendar_read(clause_text, learned_terms=learned_terms):
                mapped, material, recognized = ["read_email", "read_calendar"], True, True
                if joint_commitment_requested(clause_text, learned_terms=learned_terms):
                    mapped.append("synthesize_research_report")
            elif joint_commitment_summary_clause(clause_text):
                mapped, material, recognized = ["synthesize_research_report"], True, True
        if existing_draft_only and any(
            existing_prospect_followup_clause(span) for span in operational_positive_spans(clause_text)
        ):
            mapped, material, recognized = ["read_crm", "prepare_outreach"], True, True
        if calendar_conflict_summary and calendar_conflict_summary_clause(clause_text):
            mapped, material, recognized = ["synthesize_research_report"], True, True
            if any(
                row.source == "calendar" for row in source_read_observations(clause_text, learned_terms=learned_terms)
            ):
                mapped.insert(0, "read_calendar")
        if mail_request_summary and mail_request_summary_clause(clause_text):
            mapped, material, recognized = ["synthesize_research_report"], True, True
        if bound_collection_relation and collection is not None:
            # The lexical owner established both endpoints and their reference
            # against the whole instruction; no independent contact-source job.
            endpoints = {
                span.casefold().strip(" .!?")
                for span in (collection.span, text, *(relation.span for relation in collection.relations))
            }
            if clause_text.casefold().strip(" .!?") in endpoints:
                mapped, material, recognized = ["read_crm"], True, True
        if (
            clause_text in qualification_prohibitions
            or clause_text in report_constraints
            or clause_text in calendar_write_exclusions
        ):
            mapped, material, recognized = [], True, True
        # A recognized local collection relation cannot silently become a
        # generic CRM read when the aggregate cannot represent its source and
        # dependent missingness result together with other operations.
        local_collection = crm_collection_observation(clause_text) if collection is None else None
        if local_collection is not None and local_collection.missing_attribute_fields:
            material, recognized = True, False
        if market_report is None and verified_market_report_observation(clause_text) is not None:
            material, recognized = True, False
        # A leading source phrase is accounted only when linked to an actual
        # positive research operation by the source observation above.
        if re.fullmatch(
            r"(?:using|with|from|in)\s+(?:only\s+)?(?:the\s+)?(?:public\s+(?:sources?|data|records?)|internal\s+crm)",
            clause_text,
            re.I,
        ) and any(span.casefold().startswith(clause_text.casefold() + ",") for _, span in source_relations):
            mapped, material, recognized = [], True, True
        if "qualify_prospects" in semantic_outcome_hints and qualification_terms_for_selection(
            clause_text, semantic_selection
        ):
            recognized = True
            material = True
            if "qualify_prospects" not in mapped:
                mapped.append("qualify_prospects")
        if "verify_runtime_controls" in outcomes and re.search(
            r"\b(?:check|verify|evidence|runtime|network|secure|private|retry|audit|local)\b",
            clause_text,
            flags=re.IGNORECASE,
        ):
            recognized = True
            material = True
        if "observe_web_page" in outcomes and re.search(
            r"\b(?:observe|inspect|open|navigate|follow|click|extract|return|browser|link|title|visible|timestamp|blocked|final\s+url)\b",
            clause_text,
            flags=re.IGNORECASE,
        ):
            # Browser observation owns its bounded navigation/extraction clauses;
            # do not reject a valid step as an unrelated business clause.
            recognized = True
            material = True
            if "observe_web_page" not in mapped:
                mapped.append("observe_web_page")
        # Withdrawn observations may have propagated into clause recognition.
        # An exact accounted prohibition is not an executable action; any other
        # affected clause remains material and unresolved rather than vanishing.
        if set(mapped).intersection(semantic_outcome_withdrawals):
            mapped = [outcome for outcome in mapped if outcome not in semantic_outcome_withdrawals]
            material, recognized = True, False
        # The exact endpoint of a verified temporal relation accounts for the
        # clause even when the leading connective is outside the read verb.
        if source_overrides and temporal_relations:
            endpoint = re.sub(
                r"^(?:after|before|first|then|next|subsequently|afterwards)\s*,?\s+", "", clause_text, flags=re.I
            )
            local = next(
                (
                    row
                    for row in read_observations
                    if row.canonical_span is not None
                    and row.span.casefold() == endpoint.casefold()
                    and any(
                        endpoint.casefold() in (r.before.casefold(), r.after.casefold()) for r in temporal_relations
                    )
                ),
                None,
            )
            if local is not None:
                ordered_source_outcomes: dict[str, CanonicalOutcome] = {
                    "mail": "read_email",
                    "calendar": "read_calendar",
                    "profile": "read_business_profile",
                }
                ordered_outcome = ordered_source_outcomes.get(local.source)
                if ordered_outcome is not None and ordered_outcome in outcomes:
                    mapped = list(dict.fromkeys([*mapped, ordered_outcome]))
                    material, recognized = True, True
        # Do not let one recognized operation conceal an unresolved ordered
        # endpoint. Existing clause coverage owns this interpretation gap.
        unresolved_learned_order = (
            not temporal_relations
            and unresolved_read_order_scope(text)
            and (
                explicit_ordering_scope(clause_text)
                or bool(
                    re.search(
                        r"\b(?:read(?:ing)?|inspect(?:ing)?|check(?:ing)?|review(?:ing)?|list(?:ing)?|query(?:ing)?|retriev(?:e|ing)|fetch(?:ing)?)\b",
                        directive_text(clause_text),
                        re.I,
                    )
                )
            )
        )
        if unresolved_learned_order:
            material, recognized = True, False
        # Non-material filler: short politeness without risk keywords.
        if not material and len(clause_text.split()) <= 3:
            status = "non_material"
            material = False
            recognized = True
        elif recognized:
            status = "recognized"
        elif material:
            status = "unmatched"
        else:
            status = "non_material"
        clause = InterpretedClause(
            clause_id=f"c{index}",
            text=clause_text[:2000],
            status=status,  # type: ignore[arg-type]
            material=material,
            mapped_outcomes=mapped,
            reason=None
            if recognized
            else (
                "Unresolved learned-source ordering"
                if unresolved_learned_order
                else "No deterministic outcome or policy mapping"
            ),
        )
        clause_models.append(clause)
        if status == "unmatched" and material:
            unmatched.append(clause)

    material_total = sum(1 for c in clause_models if c.material)
    material_ok = sum(1 for c in clause_models if c.material and c.status == "recognized")
    coverage = (material_ok / material_total) if material_total else (1.0 if outcomes else 0.0)

    if "prepare_invoice_drafts" in outcomes:
        outcomes[:] = [item for item in outcomes if item != "prepare_outreach"]
    success = _success_for_outcomes(
        outcomes=outcomes,
        quantity=quantity,
        quantity_source=quantity_provenance or "unresolved",
        label=label,
    )

    if bound_contact_relation:
        success.append(
            SuccessCriterion(
                description="Each company has a complete associated contact retrieval with provider identity evidence",
                measurable=True,
            )
        )

    if bound_missing_relation:
        success.append(
            SuccessCriterion(
                description="Each requested company attribute has a provider-backed present or missing observation",
                measurable=True,
            )
        )

    if bound_filter_relation:
        success.append(
            SuccessCriterion(
                description="All stored company records matching the explicit property predicate are returned; unknown values and zero matches are reported with evidence",
                measurable=True,
            )
        )

    if qualification_prohibitions and "qualify_prospects" not in outcomes:
        success = [
            item.model_copy(
                update={
                    "description": item.description.replace(
                        "company and qualification evidence", "company and research evidence"
                    )
                }
            )
            for item in success
        ]
    understood_bits = [o.replace("_", " ") for o in outcomes]
    if entities:
        understood_bits.append(f"target {label}")
    if quantity is not None and quantity_provenance == "explicit":
        understood_bits.append(f"quantity {quantity}")
    understood = ", ".join(understood_bits) if understood_bits else None

    if not outcomes:
        if calendar_write_requested:
            # Connector schema clarification (calendar_write) is enough — avoid dual restatements.
            pass
        elif _looks_like_fragment(text):
            clarifications.append(
                _restatement(
                    field="requested_outcomes",
                    understood=None,
                    missing="this looks like a partial answer, not a complete mission instruction",
                    include_instruction=(
                        "the full objective, target market or scope, deliverable, "
                        "and whether sending or other external actions are permitted"
                    ),
                    reason=(
                        "Fragment answers cannot be merged into a prior MissionIntent; "
                        "each compose submit is a standalone raw instruction."
                    ),
                )
            )
        else:
            clarifications.append(
                _restatement(
                    field="requested_outcomes",
                    understood=None,
                    missing="an executable outcome could not be determined",
                    include_instruction=(
                        "what Ajenda should produce "
                        "(for example research prospects, qualify leads, prepare outreach, "
                        "send email only after approval, or calendar briefing)"
                    ),
                    reason="Could not map the instruction to a canonical executable outcome.",
                )
            )
    elif not success:
        clarifications.append(
            _restatement(
                field="success_criteria",
                understood=understood,
                missing="a measurable completion result could not be determined",
                include_instruction="the deliverable or evidence that should mark the mission complete",
                reason="Mapped outcomes did not yield a completion contract.",
            )
        )

    if unmatched:
        missing_bits = "; ".join(c.text[:120] for c in unmatched[:3])
        clarifications.append(
            _restatement(
                field="clause_coverage",
                understood=understood,
                missing=f"one or more material clauses were not understood ({missing_bits})",
                include_instruction=(
                    "those clauses rewritten in plain business language "
                    "(for example CRM updates, publishing, or external actions)"
                ),
                reason="Unmatched material clauses must not be silently dropped.",
            )
        )
        coverage = min(coverage, max(0.0, (material_ok) / max(material_total, 1)))

    if medium_fuzzy and not outcomes:
        clarifications.append(
            _restatement(
                field="requested_outcomes",
                understood=None,
                missing=(
                    "only medium-confidence phrase matches were found "
                    f"({'; '.join(medium_fuzzy[:3])}); outcomes must be clearer"
                ),
                include_instruction=(
                    "explicit executable outcomes using plain language "
                    "(research, qualify, prepare outreach, send after approval, calendar)"
                ),
                reason="Medium-confidence fuzzy matches must not authorize outcomes.",
            )
        )

    # Imperative calendar create/update/delete — intent understood, op deferred by connector schema.
    if calendar_write_requested:
        connector_note = restatement_for_deferred_op(connector_id="google_calendar", op="write")
        missing = connector_note or (
            "creating, updating, rescheduling, or deleting calendar events is not a composed "
            "runtime outcome yet (only calendar read/briefing is supported)"
        )
        clarifications.append(
            _restatement(
                field="calendar_write",
                understood=understood,
                missing=missing[:500],
                include_instruction=(
                    "whether to read existing calendar events instead, or omit calendar mutations from this mission"
                ),
                reason=(
                    "Connector capability schema: google_calendar write is deferred; "
                    "mutation language must not silently map to google_calendar.events_read."
                ),
            )
        )

    # Tag result-based publish so planners can expand research deps and bind content.
    if publish_result_based and "publish_content" in outcomes:
        if entities:
            entities = [
                entity.model_copy(update={"attributes": {**(entity.attributes or {}), "publish_result_based": True}})
                for entity in entities
            ]
        else:
            entities = [
                TargetEntity(
                    type="publish_context",
                    provenance="inferred_deterministic",
                    confidence=0.9,
                    attributes={"publish_result_based": True},
                )
            ]

    if joint_commitments and set(outcomes) - {"read_email", "read_calendar", "synthesize_research_report"}:
        clarifications.append(
            Clarification(
                field="commitment_summary_scope",
                question="Should the review use only email and the primary calendar?",
                reason="Joint review supports the named read sources without any external effects.",
            )
        )
    if calendar_conflict_summary and set(outcomes) - {"read_calendar", "synthesize_research_report"}:
        clarifications.append(
            Clarification(
                field="calendar_summary_scope",
                question="Should conflicts be evaluated on the primary calendar alone or across other sources?",
                reason="The evidence-bound conflict review supports one calendar.",
            )
        )
    if mail_request_summary and set(outcomes) - {"read_email", "synthesize_research_report"}:
        clarifications.append(
            Clarification(
                field="mail_summary_scope",
                question="Should the request summary be based on email alone, or combine other sources?",
                reason="The current evidence-bound summary supports one mailbox source.",
            )
        )
    emailish = wants_draft or "email" in lower or "message" in lower
    if (
        emailish
        and send_policy.mode == "unknown"
        and not wants_draft
        and not wants_send
        and "send_outreach" not in outcomes
        and "read_email" not in outcomes
    ):
        clarifications.append(
            _restatement(
                field="send_permission",
                understood=understood,
                missing="the instruction does not clearly state whether Ajenda should prepare email only or also send it",
                include_instruction="whether sending is permitted or drafts must stay for review only",
                reason="External send permission is material and ambiguous.",
            )
        )

    # Prospect discovery without target scope (industry/location/competitors) — job-specific.
    if "research_prospects" in outcomes and not entities:
        # Allow trend-like research if no company-hunt shape; only restatement when
        # "companies" / prospect hunt language implies a bounded market.
        if re.search(r"\bcompanies\b|\bprospects\b|\bleads\b|\bcompetitors?\b", lower):
            clarifications.append(
                _restatement(
                    field="target_scope",
                    understood=understood,
                    missing="the target market is missing or could not be extracted",
                    include_instruction=(
                        "the industry or company type and the city/region, "
                        "or competitors of a named company in a location"
                    ),
                    reason="Prospect discovery requires a usable target scope.",
                )
            )

    approval = "review_before_external_action"
    if send_policy.mode == "allow":
        approval = "explicit_approval_for_send"
    elif send_policy.mode == "conditional":
        approval = "explicit_approval_for_send"
    elif wants_draft:
        approval = "review_before_external_action"

    # An available tenant profile is context, not an additional requested
    # dependency. Only a source-bound instruction to use it establishes a
    # requirement. Otherwise an unrelated CRM objective changes meaning merely
    # because the tenant has approved profile facts.
    if uses_business_profile and "business_profile" not in context_requirements:
        context_requirements.append("business_profile")

    # Keep the user's instruction as objective by default. Only rewrite when we have a
    # concrete target label — never "the requested market" which becomes a useless search query.
    objective = text
    if "read_revenue" in outcomes or "prepare_reconciliation" in outcomes:
        objective = f"{text} for this tenant"
    if "prepare_invoice_drafts" in outcomes:
        outcomes[:] = [
            item
            for item in outcomes
            if item not in {"prepare_outreach", "research_prospects", "qualify_prospects", "enrich_contacts"}
        ]
    if (
        "research_prospects" in outcomes
        and "prepare_outreach" in outcomes
        and send_policy.mode == "forbid"
        and entities
        and label != "the requested market"
    ):
        if not qualification_prohibitions:
            objective = f"Identify and prepare outreach for qualified {label} prospects without sending messages."

    # Split forbid concepts: action tokens vs display/legacy mix.
    forbidden_actions = [item for item in forbidden if "." in item and " " not in item]
    forbidden_canonical = [item for item in forbidden if item in CANONICAL_OUTCOMES]
    # Gate confidence on user-derived fields only — system defaults (e.g. qty=3)
    # must not fail ordinary research that intentionally omits quantity.
    confidences = [
        e.confidence
        for e in evidence
        if e.confidence is not None and e.source not in {"system_default", "profile_context"}
    ]
    min_conf = min(confidences) if confidences else None

    # Semantic units from clauses (coverage measured over material units).
    from backend.services.mission_composition.contracts import SemanticUnit

    semantic_units: list[SemanticUnit] = []
    unmatched_units: list[SemanticUnit] = []
    try:
        for clause in clause_models:
            unit = SemanticUnit(
                unit_id=clause.clause_id,
                kind="action" if clause.mapped_outcomes else "other",
                text=clause.text,
                accounted=clause.status == "recognized",
                mapped_outcomes=list(clause.mapped_outcomes),
                risk="high"
                if any(
                    token in clause.text.lower()
                    for token in ("delete", "charge", "invoice", "publish", "send", "overwrite")
                )
                else "low",
                reason=clause.reason,
            )
            semantic_units.append(unit)
            if clause.material and clause.status != "recognized":
                unmatched_units.append(unit)
    except Exception:
        semantic_units = []
        unmatched_units = []

    if semantic_selection.concepts and "semantic_lattice" not in components_active:
        components_active.append("semantic_lattice")

    semantic_evidence_omitted_count = 0

    # Preserve source-qualified lattice findings in the existing evidence contract.
    # Concept matches are semantic context, not new requested outcomes or jobs.
    if semantic_selection.concept_provenance:
        matched_terms = set(semantic_selection.matched_terms)
        for concept in semantic_selection.concept_provenance:
            source_span: str | None = None
            tenant_aliases = tuple(
                alias
                for override in semantic_selection.tenant_overrides
                if override.concept_id == concept.concept_id
                for alias in override.aliases
            )
            for alias in (concept.concept_id, concept.display_name, *concept.aliases, *tenant_aliases):
                normalized_alias = normalize_concept_text(alias)
                if normalized_alias not in matched_terms:
                    continue
                match = re.search(
                    rf"(?<![a-z0-9]){re.escape(normalized_alias)}(?![a-z0-9])",
                    text,
                    flags=re.IGNORECASE,
                )
                if match is not None:
                    source_span = match.group(0)
                    break
            if source_span is None:
                continue
            if len(evidence) >= MAX_INTERPRETATION_EVIDENCE:
                semantic_evidence_omitted_count += 1
                continue
            evidence.append(
                InterpretationEvidence(
                    field_path=f"semantic_concepts.{concept.concept_id}",
                    source="inferred_deterministic",
                    source_text=source_span,
                    normalized_value=concept.concept_id,
                    confidence=1.0,
                    rule_id="semantic_lattice.concept_match",
                    interpreter_version=INTERPRETER_VERSION,
                    components_active=["semantic_lattice"],
                )
            )
            if "semantic_lattice" not in components_active:
                components_active.append("semantic_lattice")

    intent = MissionIntent(
        raw_instruction=raw_instruction,
        normalized_instruction=text,
        objective=objective,
        requested_outcomes=list(outcomes),
        unsupported_outcomes=["reference_language_operation"] if references else [],
        requested_quantity=quantity,
        quantity_provenance=quantity_provenance,
        qualification_quantity=qualification_count,
        send_policy=send_policy,
        write_policy=write_policy,
        target_entities=entities,
        constraints=constraints,
        forbidden_outcomes=forbidden,
        forbidden_actions=forbidden_actions,
        forbidden_canonical_outcomes=forbidden_canonical,
        success_criteria=success
        if success
        else [
            SuccessCriterion(
                description="Mission produces evidence-backed deliverables matching the stated objective",
                measurable=False,
            )
        ],
        urgency="normal",
        approval_preference=approval,
        budget_limits=None,
        context_requirements=context_requirements,
        ambiguity=clarifications,
        contradictions=contradictions,
        interpreted_clauses=clause_models,
        unmatched_material_clauses=unmatched,
        semantic_units=semantic_units,
        unmatched_material_units=unmatched_units,
        interpretation_evidence=evidence,
        temporal_source_overrides=source_overrides,
        semantic_evidence_omitted_count=semantic_evidence_omitted_count,
        coverage_score=round(coverage, 3),
        minimum_field_confidence=min_conf,
        components_available=list(dict.fromkeys([*components_active, "regex_core"])),
        components_executed=list(dict.fromkeys(components_active)),
        components_contributing=list(dict.fromkeys(components_active)),
        components_active=list(dict.fromkeys(components_active)),
        interpreter_version=INTERPRETER_VERSION,
    )
    from backend.services.mission_composition.readiness import evaluate_interpretation_readiness

    readiness = evaluate_interpretation_readiness(intent)
    return intent.model_copy(
        update={
            "interpretation_ready": readiness.ready,
            "interpretation_readiness_reasons": list(readiness.reasons),
            # Align ambiguity with readiness when restatement required.
            "ambiguity": intent.ambiguity
            if intent.ambiguity
            else (
                [
                    _restatement(
                        field="interpretation_readiness",
                        understood=objective[:240] if objective else None,
                        missing="; ".join(readiness.reasons)[:400],
                        include_instruction=(
                            "the full objective, target market or scope, deliverable, "
                            "and whether sending or other external actions are permitted"
                        ),
                        reason="Interpretation readiness policy failed.",
                    )
                ]
                if not readiness.ready
                else []
            ),
        }
    )


def interpret_instruction(
    instruction: str,
    *,
    profile_context: dict[str, Any] | None = None,
    spelling_enabled: bool | None = None,
    fuzzy_enabled: bool | None = None,
    semantic_selection: SemanticSelection | None = None,
    feedback_providers: Iterable[FeedbackProvider] = (),
) -> MissionIntent:
    """Interpret with the existing engine and bounded semantic feedback."""
    from backend.services.mission_composition.interpretation.feedback_loop import (
        interpret_with_semantic_feedback,
    )

    return interpret_with_semantic_feedback(
        instruction,
        profile_context=profile_context,
        spelling_enabled=spelling_enabled,
        fuzzy_enabled=fuzzy_enabled,
        semantic_selection=semantic_selection,
        feedback_providers=feedback_providers,
    )
