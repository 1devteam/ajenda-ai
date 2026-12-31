"""Mission Composition Engine contracts (ADR-0008).

These models describe interpretation and planning only. They do not grant
runtime execution authority, queue work, claim leases, or invoke tools.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.services.mission_composition.deliverable_contract import (
    DeliverableRequest,
    extract_deliverable_request,
)
from backend.services.mission_composition.semantic_vocabulary import SemanticSelection, TenantSemanticOverride
from backend.services.ontology.algorithms import AlgorithmResult, validate_composition_algorithm_results

COMPOSITION_SCHEMA_VERSION = 8
JOB_CATALOG_VERSION = "12"
INTERPRETER_VERSION = "50"
MODERN_DELIVERABLE_INTERPRETER_VERSIONS = frozenset(
    {
        "16",
        "17",
        "18",
        "19",
        "20",
        "21",
        "22",
        "23",
        "24",
        "25",
        "26",
        "27",
        "28",
        "29",
        "30",
        "31",
        "32",
        "33",
        "35",
        "36",
        "38",
        "39",
        "40",
        "41",
        "42",
        "43",
        "44",
        "45",
        "46",
        "47",
        "48",
        "49",
        "50",
    }
)
_UNATTRIBUTED_INTERPRETER_VERSION = "unattributed"
CAPABILITY_RESOLVER_VERSION = "11"
# Experimental observation capacity, NOT a work/quantity/authorization bound.
# Evaluate against the existing 8000-character instruction contract.
MAX_INTERPRETATION_EVIDENCE = 1024
MAX_INTERPRETATION_OBSERVATIONS = 512
MAX_REQUESTED_ACTIONS = 100
MAX_INTERPRETATION_OBJECTIVE = 8016


def is_ranking_only_instruction(objective: str) -> bool:
    """Identify evidence ranking without a qualification or outreach request."""

    text = objective.lower()
    return bool(re.search(r"\b(?:rank|rate|grade)\b", text)) and not bool(
        re.search(r"\b(?:qualify|score|pick|strongest|best|top)\b", text)
    )


ProposalStatus = Literal[
    "interpretation_failed",
    "interpretation_ready",
    "gaps_open",
    "composition_blocked",
    "connection_required",
    "charter_blocked",
    "proposal_ready",
    "superseded",
    "confirmed",
]
DependencyKind = Literal["hard", "conditional", "optional"]
SemanticUnitKind = Literal[
    "action",
    "target",
    "quantity",
    "location",
    "time",
    "side_effect",
    "approval",
    "prohibition",
    "correction",
    "recipient",
    "deliverable",
    "other",
]
RiskLevel = Literal["low", "medium", "high", "critical"]

JobRiskLevel = Literal["low", "medium", "high", "critical"]
JobMaturity = Literal["runtime_bound", "catalog_only"]
ReadinessStatus = Literal[
    "ready",
    "connection_required",
    "charter_blocked",
    "catalog_only",
    "unavailable",
    "permission_required",
]
SelectionStatus = Literal["selected", "alternative", "rejected"]
CoverageMode = Literal["local_fixture", "internal_crm", "public_or_provider", "unknown"]
CoverageStatus = Literal[
    "supported",
    "supported_with_limits",
    "insufficient_capacity",
    "unsupported_scope",
    "unknown",
]
EpistemicSourceClass = Literal[
    "explicit_user",
    "tenant_profile",
    "shared_knowledge",
    "local_fixture",
    "internal_crm",
    "public_observation",
    "provider_observation",
    "derived",
    "unknown",
]
EpistemicFreshness = Literal["not_observed", "current", "stale", "unknown"]
EpistemicContradictionStatus = Literal["none", "unresolved", "resolved", "unknown"]
EpistemicBudgetTolerance = Literal["strict", "standard", "exploratory"]
EpistemicBudgetStatus = Literal["within_budget", "exceeded"]
EpistemicEstimateSemantics = Literal["policy_estimate", "observed_calibration"]

# Canonical business outcomes owned by the interpreter → job catalog boundary.
CanonicalOutcome = Literal[
    "research_prospects",
    "observe_web_page",
    "verify_public_identity",
    "observe_contacts",
    "qualify_prospects",
    "enrich_contacts",
    "prepare_outreach",
    "send_outreach",
    "update_crm",
    "persist_internal_crm",
    "publish_content",
    "read_calendar",
    "read_email",
    "read_crm",
    "query_salesforce",
    "read_linkedin",
    "read_github",
    "read_contacts",
    "read_business_profile",
    "synthesize_research_report",
    "read_revenue",
    "prepare_reconciliation",
    "prepare_invoice_drafts",
    "verify_runtime_controls",
    "review_business_income",
    "evaluate_goal_progress",
]

CANONICAL_OUTCOMES: frozenset[str] = frozenset(
    {
        "research_prospects",
        "observe_web_page",
        "verify_public_identity",
        "observe_contacts",
        "qualify_prospects",
        "enrich_contacts",
        "prepare_outreach",
        "send_outreach",
        "update_crm",
        "persist_internal_crm",
        "publish_content",
        "read_calendar",
        "read_email",
        "read_crm",
        "query_salesforce",
        "read_linkedin",
        "read_github",
        "read_contacts",
        "read_business_profile",
        "synthesize_research_report",
        "read_revenue",
        "prepare_reconciliation",
        "prepare_invoice_drafts",
        "verify_runtime_controls",
        "review_business_income",
        "evaluate_goal_progress",
    }
)

# Legacy phrase → canonical ID (compatibility for in-flight records / older tests).
LEGACY_OUTCOME_ALIASES: dict[str, CanonicalOutcome] = {
    "research prospects": "research_prospects",
    "read revenue": "read_revenue",
    "revenue reconciliation": "prepare_reconciliation",
    "prepare reconciliation": "prepare_reconciliation",
    "invoice drafts": "prepare_invoice_drafts",
    "prepare invoice drafts": "prepare_invoice_drafts",
    "discover companies": "research_prospects",
    "observe web page": "observe_web_page",
    "observe webpage": "observe_web_page",
    "inspect web page": "observe_web_page",
    "inspect webpage": "observe_web_page",
    "find leads": "research_prospects",
    "prospect discovery": "research_prospects",
    "market research": "research_prospects",
    "qualify prospects": "qualify_prospects",
    "identify strong prospects": "qualify_prospects",
    "score leads": "qualify_prospects",
    "score them": "qualify_prospects",
    "score the prospects": "qualify_prospects",
    "score competitors": "qualify_prospects",
    "rank them": "qualify_prospects",
    "rate them": "qualify_prospects",
    "grade them": "qualify_prospects",
    "qualification": "qualify_prospects",
    "strongest prospects": "qualify_prospects",
    "enrich contacts": "enrich_contacts",
    "enrich leads": "enrich_contacts",
    "lead enrichment": "enrich_contacts",
    "collect contact info": "observe_contacts",
    "collect contacts": "observe_contacts",
    "collect contact details": "observe_contacts",
    "contact info": "observe_contacts",
    "contact details": "observe_contacts",
    "return the contact info": "observe_contacts",
    "return contact info": "observe_contacts",
    "draft introductions": "prepare_outreach",
    "draft emails": "prepare_outreach",
    "personalized introductions": "prepare_outreach",
    "outreach preparation": "prepare_outreach",
    "prepare drafts": "prepare_outreach",
    "send emails": "send_outreach",
    "send introductions": "send_outreach",
    "deliver outreach": "send_outreach",
    "log activity": "update_crm",
    "upsert crm": "update_crm",
    "pipeline update": "update_crm",
    "merge records": "update_crm",
    "advance opportunity": "update_crm",
    "advance the deal": "update_crm",
    "review pipeline": "update_crm",
    "segment accounts": "qualify_prospects",
    "prepare sequence": "prepare_outreach",
    "vertical research": "research_prospects",
    "add to contacts": "update_crm",
    "save to contacts": "update_crm",
    "add contacts": "update_crm",
    "persist to ajenda internal crm": "persist_internal_crm",
    "save to ajenda internal crm": "persist_internal_crm",
    "calendar briefing": "read_calendar",
    "read calendar": "read_calendar",
    "schedule review": "read_calendar",
    "google calendar": "read_calendar",
    "what is scheduled": "read_calendar",
    "my schedule": "read_calendar",
    "check gmail": "read_email",
    "read email": "read_email",
    "check inbox": "read_email",
    "search email": "read_email",
    "read hubspot": "read_crm",
    "search hubspot": "read_crm",
    "check crm": "read_crm",
    "read crm": "read_crm",
    "query salesforce": "query_salesforce",
    "read salesforce": "query_salesforce",
    "search salesforce": "query_salesforce",
    "read linkedin": "read_linkedin",
    "linkedin profile": "read_linkedin",
    "my linkedin": "read_linkedin",
    "linkedin profile read": "read_linkedin",
    "check linkedin": "read_linkedin",
    "read github": "read_github",
    "github repo": "read_github",
    "github repository": "read_github",
    "read github repo": "read_github",
    "check github": "read_github",
    "read contacts": "read_contacts",
    "google contacts": "read_contacts",
    "my contacts": "read_contacts",
    "list contacts": "read_contacts",
    "read google contacts": "read_contacts",
    "check contacts": "read_contacts",
}

SendPolicyMode = Literal["allow", "forbid", "conditional", "unknown"]
SendPolicyCondition = Literal["none", "approval", "review", "scheduled_time", "after_job", "other"]
ProvenanceSource = Literal[
    "explicit",
    "normalized",
    "inferred_deterministic",
    "inferred_fuzzy",
    "profile_context",
    "system_default",
    "unresolved",
    "contradictory",
]
ClauseStatus = Literal["recognized", "unmatched", "unresolved", "non_material"]


class InterpretationEvidence(BaseModel):
    """Typed provenance for one interpreted field or value."""

    model_config = ConfigDict(extra="forbid")

    field_path: str = Field(min_length=1, max_length=160)
    source: ProvenanceSource
    source_text: str | None = Field(default=None, max_length=1000)
    normalized_value: str | None = Field(default=None, max_length=1000)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    rule_id: str | None = Field(default=None, max_length=120)
    interpreter_version: str = Field(default=_UNATTRIBUTED_INTERPRETER_VERSION, max_length=40)
    components_active: list[str] = Field(default_factory=lambda: ["regex_core"], max_length=20)


class InterpretationPassTrace(BaseModel):
    """Bounded, non-authoritative record of one interpretation attempt."""

    model_config = ConfigDict(extra="forbid")

    pass_number: int = Field(ge=1, le=3)
    requested_outcomes: tuple[str, ...] = Field(default=(), max_length=30)
    concept_ids: tuple[str, ...] = Field(default=(), max_length=40)
    feedback_hints: tuple[str, ...] = Field(default=(), max_length=10)
    feedback_provider_ids: tuple[str, ...] = Field(default=(), max_length=10)
    decision: Literal["initial", "accepted", "rejected"] = "initial"
    reason: str = Field(default="", max_length=120)


class InterpretedClause(BaseModel):
    """One material/non-material span from the instruction."""

    model_config = ConfigDict(extra="forbid")

    clause_id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=2000)
    status: ClauseStatus
    material: bool = True
    mapped_outcomes: list[CanonicalOutcome] = Field(default_factory=list, max_length=10)
    reason: str | None = Field(default=None, max_length=500)


class SendPolicy(BaseModel):
    """Structured send authority — not free-text constraints."""

    model_config = ConfigDict(extra="forbid")

    mode: SendPolicyMode = "unknown"
    condition: SendPolicyCondition = "none"
    source: ProvenanceSource = "unresolved"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    rule_id: str | None = Field(default=None, max_length=120)


class TargetEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(min_length=1, max_length=80)
    industry: str | None = Field(default=None, max_length=160)
    location: str | None = Field(default=None, max_length=160)
    name: str | None = Field(default=None, max_length=240)
    radius_km: float | None = Field(default=None, ge=0)
    domain: str | None = Field(default=None, max_length=255)
    url: str | None = Field(default=None, max_length=2048)
    email: str | None = Field(default=None, max_length=320)
    attributes: dict[str, Any] = Field(default_factory=dict)
    provenance: ProvenanceSource = "explicit"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class SemanticUnit(BaseModel):
    """One material action/target/policy unit — coverage is measured over these."""

    model_config = ConfigDict(extra="forbid")

    unit_id: str = Field(min_length=1, max_length=80)
    kind: SemanticUnitKind = "other"
    text: str = Field(min_length=1, max_length=2000)
    accounted: bool = False
    mapped_outcomes: list[CanonicalOutcome] = Field(default_factory=list, max_length=10)
    risk: RiskLevel = "low"
    reason: str | None = Field(default=None, max_length=500)


class Contradiction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field_path: str = Field(min_length=1, max_length=160)
    first_span: str = Field(min_length=1, max_length=500)
    second_span: str = Field(min_length=1, max_length=500)
    first_value: str = Field(min_length=1, max_length=240)
    second_value: str = Field(min_length=1, max_length=240)
    risk: RiskLevel = "high"
    resolution_status: Literal["unresolved", "resolved"] = "unresolved"
    rule_id: str | None = Field(default=None, max_length=120)


class StructuredPolicy(BaseModel):
    """Generic permission/timing policy for non-send channels."""

    model_config = ConfigDict(extra="forbid")

    mode: SendPolicyMode = "unknown"
    condition: SendPolicyCondition = "none"
    source: ProvenanceSource = "unresolved"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    rule_id: str | None = Field(default=None, max_length=120)


class TimingConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["absolute_window", "relative", "after_job", "after_approval"] = "absolute_window"
    start: str | None = Field(default=None, max_length=80)
    end: str | None = Field(default=None, max_length=80)
    label: str | None = Field(default=None, max_length=240)
    provenance: ProvenanceSource = "explicit"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class JobDependency(BaseModel):
    """Typed dependency — not unconditional pipeline expansion."""

    model_config = ConfigDict(extra="forbid")

    job_key: str = Field(min_length=1, max_length=120)
    kind: DependencyKind = "hard"
    # Expand only when these intent/job inputs are missing.
    required_when_missing: tuple[str, ...] = ()
    # Alternative input sources that satisfy the dependency without expansion.
    satisfied_by: tuple[str, ...] = ()


class Clarification(BaseModel):
    """Backend-owned restatement requirement (not a fragment Q&A slot).

    ``question`` holds the full-mission restatement text shown to the user.
    The frontend must not merge answers into MissionIntent; the user restates
    the complete raw instruction and compose runs again.
    """

    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=120)
    question: str = Field(min_length=1, max_length=1000)
    reason: str = Field(min_length=1, max_length=1000)


class SuccessCriterion(BaseModel):
    """Display / evidence description only — not a transport for structured facts."""

    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=1, max_length=1000)
    measurable: bool = True


class BudgetLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_tasks: int | None = Field(default=None, ge=1)
    max_runtime_minutes: int | None = Field(default=None, ge=1)
    max_cost_usd: float | None = Field(default=None, gt=0)


class CoverageAssessment(BaseModel):
    """Read-only source applicability result attached to composition."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    mode: CoverageMode
    status: CoverageStatus
    scope_key: str | None = Field(default=None, max_length=200)
    requested_quantity: int | None = Field(default=None, ge=1, le=100)
    available_quantity: int | None = Field(default=None, ge=0, le=100000)
    reasons: tuple[str, ...] = Field(default=(), max_length=20)
    source_reference: str = Field(min_length=1, max_length=240)
    authority_class: Literal["declarative", "read_model"] = "read_model"
    grants_execution_authority: Literal[False] = False

    @property
    def ready(self) -> bool:
        return self.status in {"supported", "supported_with_limits", "unknown"}


class EpistemicBudget(BaseModel):
    """Read-only uncertainty envelope using explicit policy estimates."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    tolerance: EpistemicBudgetTolerance = "standard"
    max_missing_evidence: int = Field(default=1, ge=0, le=40)
    max_unresolved_contradictions: int = Field(default=0, ge=0, le=20)
    minimum_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    estimate_semantics: EpistemicEstimateSemantics = "policy_estimate"
    calibration_reference: str = Field(default="uncalibrated_policy_v1", max_length=120)
    allow_unknown_sources: bool = True
    source_reference: str = Field(default="Ajenda deterministic epistemic budget", max_length=240)
    authority_class: Literal["declarative", "read_model"] = "read_model"
    grants_execution_authority: Literal[False] = False


class EpistemicContext(BaseModel):
    """Read-only knowledge state used to constrain composition claims."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    source_classes: tuple[EpistemicSourceClass, ...] = Field(default=("unknown",), max_length=12)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    confidence_semantics: EpistemicEstimateSemantics = "policy_estimate"
    confidence_basis: tuple[str, ...] = Field(default=(), max_length=20)
    freshness: EpistemicFreshness = "not_observed"
    contradiction_status: EpistemicContradictionStatus = "none"
    unresolved_contradiction_count: int = Field(default=0, ge=0, le=100)
    required_evidence: tuple[str, ...] = Field(default=(), max_length=40)
    missing_evidence: tuple[str, ...] = Field(default=(), max_length=40)
    budget: EpistemicBudget = Field(default_factory=EpistemicBudget)
    budget_status: EpistemicBudgetStatus = "within_budget"
    budget_excesses: tuple[str, ...] = Field(default=(), max_length=20)
    authority_class: Literal["declarative", "read_model"] = "read_model"
    grants_execution_authority: Literal[False] = False


def normalize_outcome_token(value: str) -> CanonicalOutcome | None:
    """Map a phrase or ID to a canonical outcome, or None if unknown."""

    raw = " ".join(value.strip().lower().replace("-", "_").split())
    if not raw:
        return None
    underscored = raw.replace(" ", "_")
    if underscored in CANONICAL_OUTCOMES:
        return underscored  # type: ignore[return-value]
    if raw in LEGACY_OUTCOME_ALIASES:
        return LEGACY_OUTCOME_ALIASES[raw]
    if underscored.replace("_", " ") in LEGACY_OUTCOME_ALIASES:
        return LEGACY_OUTCOME_ALIASES[underscored.replace("_", " ")]
    return None


def extract_versioned_deliverable_request(text: str, version: str) -> DeliverableRequest | None:
    """Keep extraction compatibility in one owner for whole instructions and clauses."""
    if not text.strip():
        return None
    return extract_deliverable_request(
        text,
        legacy=version not in MODERN_DELIVERABLE_INTERPRETER_VERSIONS,
        expanded=version
        in {
            "18",
            "19",
            "20",
            "21",
            "22",
            "23",
            "24",
            "25",
            "26",
            "27",
            "28",
            "29",
            "30",
            "31",
            "32",
            "33",
            "35",
            "36",
            "38",
            "39",
            "40",
            "41",
            "42",
            "43",
            "44",
            "45",
            "46",
            "47",
            "48",
            "49",
            "50",
        },
        refined=version
        in {
            "19",
            "20",
            "21",
            "22",
            "23",
            "24",
            "25",
            "26",
            "27",
            "28",
            "29",
            "30",
            "31",
            "32",
            "33",
            "35",
            "36",
            "38",
            "39",
            "40",
            "41",
            "42",
            "43",
            "44",
            "45",
            "46",
            "47",
            "48",
            "49",
            "50",
        },
        bounded=version in {"44", "45", "46", "47", "48", "49", "50"},
        conditional_references=version in {"45", "46", "47", "48", "49", "50"},
        strict=version
        in {
            "20",
            "21",
            "22",
            "23",
            "24",
            "25",
            "26",
            "27",
            "28",
            "29",
            "30",
            "31",
            "32",
            "33",
            "35",
            "36",
            "38",
            "39",
            "40",
            "41",
            "42",
            "43",
            "44",
            "45",
            "46",
            "47",
            "48",
            "49",
            "50",
        },
    )


class ObjectiveScope(BaseModel):
    """An exact source-bound contribution. Local intent is the existing canonical type."""

    model_config = ConfigDict(extra="forbid")

    scope_id: str = Field(min_length=1, max_length=80)
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    source_text: str = Field(min_length=1, max_length=8000)
    canonical_instruction: str = Field(min_length=1, max_length=8000)
    intent: MissionIntent
    reconstructed: bool = False


class MissionIntent(BaseModel):
    """Candidate interpretation of a user instruction. Not an execution grant."""

    model_config = ConfigDict(extra="forbid")

    # Audit forms
    raw_instruction: str = Field(default="", max_length=8000)
    normalized_instruction: str = Field(default="", max_length=8000)
    # Display only — not authoritative for execution inputs.
    objective: str = Field(min_length=1, max_length=MAX_INTERPRETATION_OBJECTIVE)
    # Canonical outcome IDs only (legacy phrases normalized on validate).
    requested_outcomes: list[str] = Field(default_factory=list, max_length=30)
    unsupported_outcomes: list[str] = Field(default_factory=list, max_length=20)
    requested_quantity: int | None = Field(default=None, ge=1, le=100)
    quantity_provenance: ProvenanceSource | None = None
    qualification_quantity: int | None = Field(default=None, ge=1, le=100)
    send_policy: SendPolicy = Field(default_factory=SendPolicy)
    contact_policy: StructuredPolicy = Field(default_factory=StructuredPolicy)
    publish_policy: StructuredPolicy = Field(default_factory=StructuredPolicy)
    write_policy: StructuredPolicy = Field(default_factory=StructuredPolicy)
    target_entities: list[TargetEntity] = Field(default_factory=list, max_length=20)
    timing_constraints: list[TimingConstraint] = Field(default_factory=list, max_length=10)
    # Human-readable display constraints (not authority).
    constraints: list[str] = Field(default_factory=list, max_length=30)
    # Split forbid concepts (resolver uses forbidden_actions + policies).
    forbidden_canonical_outcomes: list[str] = Field(default_factory=list, max_length=30)
    forbidden_actions: list[str] = Field(default_factory=list, max_length=30)
    # Legacy mixed field — kept for compatibility; prefer the split fields above.
    forbidden_outcomes: list[str] = Field(default_factory=list, max_length=30)
    success_criteria: list[SuccessCriterion] = Field(default_factory=list, max_length=20)
    deliverable_request: DeliverableRequest | None = None
    urgency: str = Field(default="normal", max_length=40)
    approval_preference: str = Field(default="review_before_external_action", max_length=80)
    budget_limits: BudgetLimits | None = None
    context_requirements: list[str] = Field(default_factory=list, max_length=20)
    ambiguity: list[Clarification] = Field(default_factory=list, max_length=MAX_INTERPRETATION_OBSERVATIONS)
    interpreted_clauses: list[InterpretedClause] = Field(
        default_factory=list, max_length=MAX_INTERPRETATION_OBSERVATIONS
    )
    unmatched_material_clauses: list[InterpretedClause] = Field(
        default_factory=list, max_length=MAX_INTERPRETATION_OBSERVATIONS
    )
    semantic_units: list[SemanticUnit] = Field(default_factory=list, max_length=MAX_INTERPRETATION_OBSERVATIONS)
    unmatched_material_units: list[SemanticUnit] = Field(
        default_factory=list, max_length=MAX_INTERPRETATION_OBSERVATIONS
    )
    contradictions: list[Contradiction] = Field(default_factory=list, max_length=20)
    interpretation_evidence: list[InterpretationEvidence] = Field(
        default_factory=list, max_length=MAX_INTERPRETATION_EVIDENCE
    )
    # Exact previously selected private source records for learned event replay.
    # This is interpretation provenance, never an approval or action grant.
    temporal_source_overrides: tuple[TenantSemanticOverride, ...] = Field(default=(), max_length=30)
    interpretation_passes: list[InterpretationPassTrace] = Field(default_factory=list, max_length=3)
    interpretation_stop_reason: Literal["converged", "cycle", "rejected", "pass_limit"] | None = None
    semantic_evidence_omitted_count: int = Field(default=0, ge=0)
    coverage_score: float = Field(default=0.0, ge=0.0, le=1.0)
    minimum_field_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    interpretation_ready: bool = False
    # Global scalars are not an aggregate of independently scoped meanings.
    objective_scope_status: Literal["complete", "partial"] | None = None
    objective_scopes: tuple[ObjectiveScope, ...] = Field(default=(), max_length=10)
    interpretation_readiness_reasons: list[str] = Field(default_factory=list, max_length=20)
    components_available: list[str] = Field(default_factory=list, max_length=30)
    components_executed: list[str] = Field(default_factory=list, max_length=30)
    components_contributing: list[str] = Field(default_factory=list, max_length=30)
    # Legacy alias of components_executed for older readers.
    components_active: list[str] = Field(default_factory=lambda: ["regex_core"], max_length=30)
    interpreter_version: str = Field(default=_UNATTRIBUTED_INTERPRETER_VERSION, max_length=40)

    @field_validator("requested_outcomes", mode="before")
    @classmethod
    def _normalize_outcomes(cls, value: list[str] | None) -> list[str]:
        if not value:
            return []
        normalized: list[str] = []
        for item in value:
            if not item or not str(item).strip():
                continue
            mapped = normalize_outcome_token(str(item))
            if mapped is None:
                # Reject unknown tokens to prevent vocabulary drift.
                raise ValueError(f"unknown requested_outcome: {item!r}")
            if mapped not in normalized:
                normalized.append(mapped)
        return normalized

    @field_validator(
        "constraints",
        "forbidden_outcomes",
        "forbidden_canonical_outcomes",
        "forbidden_actions",
        "unsupported_outcomes",
        "context_requirements",
        "components_active",
        "components_available",
        "components_executed",
        "components_contributing",
        "interpretation_readiness_reasons",
    )
    @classmethod
    def _normalize_string_list(cls, value: list[str]) -> list[str]:
        normalized = [item.strip() for item in value if item and item.strip()]
        if len(set(normalized)) != len(normalized):
            raise ValueError("list entries must be unique")
        return normalized

    def language_source(self) -> str:
        """Authenticated-by-reproduction linguistic source; never execution authority.

        Historical serialized records retain their original raw extraction semantics.
        New records must carry a deterministic normalized representation of the same
        immutable raw input, even when they have no relationship evidence.
        """
        if self.interpreter_version not in {"46", "47", "48", "49", "50"}:
            return self.raw_instruction
        from backend.services.mission_composition.interpretation.normalize import verified_normalization

        if (
            not self.raw_instruction.strip()
            or verified_normalization(
                self.raw_instruction,
                self.normalized_instruction,
                contextual_correction=self.interpreter_version in {"47", "48", "49", "50"},
                fragment_binding=self.interpreter_version in {"49", "50"},
                named_crm_binding=self.interpreter_version == "50",
            )
            is None
        ):
            raise ValueError("interpretation language source does not match original instruction")
        return self.normalized_instruction

    @model_validator(mode="after")
    def _deliverable_request_matches_raw_instruction(self) -> MissionIntent:
        # A historical record is validated against the extraction semantics
        # available before this candidate, not silently reinterpreted. Legacy
        # versions are not asserted to be mutually identical; their exact
        # archived-source validation remains a separate evidence obligation.
        derived = extract_versioned_deliverable_request(self.language_source(), self.interpreter_version)
        if self.deliverable_request is None:
            self.deliverable_request = derived
            return self
        if derived is None or self.deliverable_request != derived:
            raise ValueError(
                "deliverable_request must be derived from raw_instruction and its verified language source"
            )
        return self

    @property
    def verified_result_target(self) -> int | None:
        """Qualified interpretation binding to the existing identity-only verification lane.

        The requested quantity stays the target/cap. A resolved shortfall
        fallback permits a lower terminal count, but never grants execution.
        Historical records without source-linked predicate evidence abstain.
        """
        from backend.services.mission_composition.interpretation.lexical import (
            CARDINAL_WORDS,
            conditional_predicate_evidence,
            operational_positive_spans,
            verified_result_selection,
        )

        if (
            self.interpreter_version not in {"45", "46", "47", "48", "49", "50"}
            or self.requested_outcomes != ["research_prospects"]
            or self.quantity_provenance != "explicit"
            or self.requested_quantity is None
            or self.requested_quantity > 20
            or set(self.context_requirements) != {"conditional_operation_scope"}
            or self.deliverable_request is not None
            or self.qualification_quantity is not None
            or self.ambiguity
            or self.contradictions
            or self.unsupported_outcomes
            or self.unmatched_material_clauses
            or self.unmatched_material_units
            or not self.interpretation_ready
            or self.semantic_evidence_omitted_count
            or len(self.target_entities) != 1
        ):
            return None
        target = self.target_entities[0]
        if (
            target.type != "company"
            or target.provenance != "explicit"
            or not target.industry
            or not target.location
            or target.attributes
            or target.name
            or target.domain
            or target.email
            or target.url
            or target.radius_km is not None
        ):
            return None
        text = self.normalized_instruction
        selection = verified_result_selection(text)
        if selection is None or selection.subject_type != "company" or selection.threshold != self.requested_quantity:
            return None
        evidence = {
            e.field_path: (e.normalized_value, e.source_text)
            for e in self.interpretation_evidence
            if e.rule_id == "lexical.conditional_predicate"
        }
        if not evidence or evidence != conditional_predicate_evidence(text):
            return None
        if evidence.get("conditional_relations.0.evidence_state", ("", None))[0] != "verified":
            return None
        # The terminal binding must not reinterpret a different population or
        # swallow another positive action outside the result selection.
        if set(operational_positive_spans(text)) != {
            selection.antecedent_span,
            selection.occurrence.observation.consequent,
        }:
            return None
        # Use the explicit population count from its own span, not the threshold.
        match = re.match(
            r"^(?:please\s+)?(?:find|research|identify|discover|locate|search for)\s+(\w+)\s+",
            selection.antecedent_span,
            re.I,
        )
        if match is None:
            return None
        token = match[1].casefold()
        count = int(token) if token.isdigit() and len(token) <= 2 else CARDINAL_WORDS.get(token)
        if count != self.requested_quantity:
            return None
        scope = f"{target.industry} companies in {target.location}"
        # Refuse population qualifiers that the typed market lookup cannot
        # express, even if the location extractor included them in its string.
        if re.search(
            r"\b(?:excluding|except|without|not|unless|only|within|near|with|or|but|having|that|whose)\b",
            f"{target.industry} {target.location}",
            re.I,
        ):
            return None
        if not re.fullmatch(
            re.escape(scope) + r"(?:,?\s+using\s+(?:public web research|publicly available information))?",
            selection.antecedent_span[match.end() :],
            re.I,
        ):
            return None
        try:
            self.check_relationship_source_evidence()
        except ValueError:
            return None
        return self.requested_quantity

    @model_validator(mode="after")
    def validate_relationship_source_evidence(self) -> MissionIntent:
        return self.check_relationship_source_evidence()

    def check_relationship_source_evidence(self) -> MissionIntent:
        """Validate source evidence at both deserialization and compilation boundaries."""
        if self.interpreter_version not in {
            "29",
            "30",
            "31",
            "32",
            "33",
            "35",
            "36",
            "38",
            "39",
            "40",
            "41",
            "42",
            "43",
            "44",
            "45",
            "46",
            "47",
            "48",
            "49",
            "50",
        }:
            if self.temporal_source_overrides:
                raise ValueError("learned temporal source records require the supported interpretation contract")
            return self
        if self.temporal_source_overrides and self.interpreter_version not in {
            "43",
            "44",
            "45",
            "46",
            "47",
            "48",
            "49",
            "50",
        }:
            raise ValueError("learned temporal source records require the supported interpretation contract")
        predicate_entries = [e for e in self.interpretation_evidence if e.rule_id == "lexical.conditional_predicate"]
        if predicate_entries or self.interpreter_version in {"45", "46", "47", "48", "49", "50"}:
            from backend.services.mission_composition.interpretation.lexical import conditional_predicate_evidence
            from backend.services.mission_composition.interpretation.normalize import verified_normalization

            actual = {e.field_path: (e.normalized_value, e.source_text) for e in predicate_entries}
            if (
                (bool(predicate_entries) and "conditional_operation_scope" not in self.context_requirements)
                or any(
                    e.interpreter_version != self.interpreter_version
                    or e.source != ("explicit" if e.source_text is not None else "inferred_deterministic")
                    for e in predicate_entries
                )
                or len(actual) != len(predicate_entries)
                or actual != conditional_predicate_evidence(self.normalized_instruction)
                or (
                    bool(predicate_entries)
                    and verified_normalization(
                        self.raw_instruction,
                        self.normalized_instruction,
                        protect_identifiers=self.interpreter_version in {"46", "47", "48", "49", "50"},
                        contextual_correction=self.interpreter_version in {"47", "48", "49", "50"},
                        fragment_binding=self.interpreter_version in {"49", "50"},
                        named_crm_binding=self.interpreter_version == "50",
                    )
                    is None
                )
            ):
                raise ValueError("conditional predicate evidence must match the source occurrence")
        entries = [
            entry
            for entry in self.interpretation_evidence
            if entry.field_path.startswith(("temporal_relations.", "temporal_span."))
            or entry.rule_id == "lexical.temporal_relation"
        ]
        scoped = "temporal_operation_scope" in self.context_requirements
        # Use the original lexical owner to validate the record, not a second
        # compiler-side parser. Revalidate on deserialization before binding.
        from backend.services.mission_composition.interpretation.lexical import (
            resolved_temporal_source_terms,
            temporal_evidence_values,
        )

        terms = resolved_temporal_source_terms(
            self.language_source(), self.normalized_instruction, self.temporal_source_overrides
        )
        expected = temporal_evidence_values(
            self.normalized_instruction,
            extended=self.interpreter_version
            in {
                "30",
                "31",
                "32",
                "33",
                "35",
                "36",
                "38",
                "39",
                "40",
                "41",
                "42",
                "43",
                "44",
                "45",
                "46",
                "47",
                "48",
                "49",
                "50",
            },
            identities=self.interpreter_version
            in {
                "31",
                "32",
                "33",
                "35",
                "36",
                "38",
                "39",
                "40",
                "41",
                "42",
                "43",
                "44",
                "45",
                "46",
                "47",
                "48",
                "49",
                "50",
            },
            ordinal_bindable=self.interpreter_version
            in {"33", "35", "36", "38", "39", "40", "41", "42", "43", "44", "45", "46", "47", "48", "49", "50"},
            grammatical=self.interpreter_version
            in {"35", "36", "38", "39", "40", "41", "42", "43", "44", "45", "46", "47", "48", "49", "50"},
            constituents=self.interpreter_version
            in {"38", "39", "40", "41", "42", "43", "44", "45", "46", "47", "48", "49", "50"},
            scoped_endpoints=self.interpreter_version
            in {"40", "41", "42", "43", "44", "45", "46", "47", "48", "49", "50"},
            learned_terms=terms,
        )
        quote_entries = (
            [
                entry
                for entry in self.interpretation_evidence
                if entry.field_path.startswith("quoted_relations.") or entry.rule_id == "lexical.quoted_literal"
            ]
            if self.interpreter_version
            in {
                "30",
                "31",
                "32",
                "33",
                "35",
                "36",
                "38",
                "39",
                "40",
                "41",
                "42",
                "43",
                "44",
                "45",
                "46",
                "47",
                "48",
                "49",
                "50",
            }
            else []
        )
        quote_expected = {}
        if self.interpreter_version in {
            "30",
            "31",
            "32",
            "33",
            "35",
            "36",
            "38",
            "39",
            "40",
            "41",
            "42",
            "43",
            "44",
            "45",
            "46",
            "47",
            "48",
            "49",
            "50",
        }:
            from backend.services.mission_composition.interpretation.lexical import quoted_evidence_values

            quote_expected = quoted_evidence_values(self.normalized_instruction)
            if ("quotation_unresolved" in self.context_requirements) != any(
                path.endswith(".closed") and value[0] == "false" for path, value in quote_expected.items()
            ):
                raise ValueError("quotation uncertainty must match source evidence")
        if self.interpreter_version in {
            "31",
            "32",
            "33",
            "35",
            "36",
            "38",
            "39",
            "40",
            "41",
            "42",
            "43",
            "44",
            "45",
            "46",
            "47",
            "48",
            "49",
            "50",
        }:
            from backend.services.mission_composition.interpretation.lexical import event_graph_evidence

            graph = [
                e
                for e in self.interpretation_evidence
                if e.field_path.startswith(("semantic_events.", "semantic_edges."))
                or e.rule_id == "lexical.semantic_event"
            ]
            observed = {e.field_path: (e.normalized_value, e.source_text) for e in graph}
            if (
                len(graph) != len(observed)
                or observed
                != event_graph_evidence(
                    self.normalized_instruction,
                    grammatical=self.interpreter_version
                    in {"35", "36", "38", "39", "40", "41", "42", "43", "44", "45", "46", "47", "48", "49", "50"},
                    constituents=self.interpreter_version
                    in {"38", "39", "40", "41", "42", "43", "44", "45", "46", "47", "48", "49", "50"},
                    scoped_endpoints=self.interpreter_version
                    in {"40", "41", "42", "43", "44", "45", "46", "47", "48", "49", "50"},
                    learned_terms=terms,
                )
                or any(
                    e.rule_id != "lexical.semantic_event"
                    or e.interpreter_version != self.interpreter_version
                    or e.source != ("explicit" if e.source_text is not None else "inferred_deterministic")
                    for e in graph
                )
            ):
                raise ValueError("semantic event identity must match source")
        if not expected and not entries and not scoped and not quote_entries and not quote_expected:
            return self
        from backend.services.mission_composition.interpretation.normalize import verified_normalization

        if (
            verified_normalization(
                self.raw_instruction,
                self.normalized_instruction,
                protect_identifiers=self.interpreter_version in {"46", "47", "48", "49", "50"},
                contextual_correction=self.interpreter_version in {"47", "48", "49", "50"},
                fragment_binding=self.interpreter_version in {"49", "50"},
                named_crm_binding=self.interpreter_version == "50",
            )
            is None
        ):
            raise ValueError("temporal evidence normalization does not match raw instruction")
        actual = {entry.field_path: (entry.normalized_value, entry.source_text) for entry in entries}
        if (
            len(actual) != len(entries)
            or actual != expected
            or scoped != bool(expected)
            or any(
                entry.rule_id != "lexical.temporal_relation"
                or entry.interpreter_version != self.interpreter_version
                or entry.source != ("explicit" if entry.source_text is not None else "inferred_deterministic")
                for entry in entries
            )
        ):
            raise ValueError("temporal evidence must match canonical source relationships")
        actual_quotes = {entry.field_path: (entry.normalized_value, entry.source_text) for entry in quote_entries}
        if (
            len(actual_quotes) != len(quote_entries)
            or actual_quotes != quote_expected
            or any(
                entry.rule_id != "lexical.quoted_literal"
                or entry.interpreter_version != self.interpreter_version
                or entry.source != ("explicit" if entry.source_text is not None else "inferred_deterministic")
                for entry in quote_entries
            )
        ):
            raise ValueError("quotation evidence must match canonical source relationships")
        return self

    @model_validator(mode="after")
    def _validate_objective_scopes(self) -> MissionIntent:
        if self.objective_scope_status is None:
            if self.objective_scopes:
                raise ValueError("objective scopes require a reconstruction status")
            return self
        if not self.objective_scopes:
            raise ValueError("scope reconstruction requires at least one contribution")
        if self.interpretation_ready:
            raise ValueError("legacy global readiness cannot stand for scoped meaning")
        if self.objective_scope_status == "complete" and len(self.objective_scopes) < 2:
            raise ValueError("complete independent reconstruction requires multiple scopes")
        import hashlib

        from backend.services.mission_composition.interpretation.lexical import crm_collection_observation

        previous = 0
        gaps = []
        for scope in self.objective_scopes:
            original = self.raw_instruction[scope.start : scope.end]
            if scope.start < previous or scope.end <= scope.start or scope.end > len(self.raw_instruction):
                raise ValueError("objective scopes overlap or exceed their source")
            gaps.append(self.raw_instruction[previous : scope.start])
            if original != scope.source_text:
                raise ValueError("scope text is not the exact source span")
            identity = hashlib.sha256(f"{scope.start}:{scope.end}:{original}".encode()).hexdigest()[:24]
            if scope.scope_id != "scope-" + identity:
                raise ValueError("scope identity does not bind source span")
            local = scope.intent
            if local.objective_scope_status is not None or local.objective_scopes:
                raise ValueError("nested scope reconstruction is unsupported")
            if local.raw_instruction != scope.canonical_instruction or not local.interpretation_ready:
                raise ValueError("scope intent does not bind a ready canonical source")
            if (
                local.ambiguity
                or local.contradictions
                or local.unmatched_material_clauses
                or local.unmatched_material_units
                or local.unsupported_outcomes
                or local.semantic_evidence_omitted_count
            ):
                raise ValueError("scope contains unresolved meaning")
            if scope.reconstructed:
                authored = crm_collection_observation(original.strip())
                canonical = crm_collection_observation(scope.canonical_instruction)
                if (
                    authored is None
                    or canonical is None
                    or authored.canonical_attributes() != canonical.canonical_attributes()
                    or local.requested_quantity != authored.requested_quantity
                    or not any(t.attributes == authored.canonical_attributes() for t in local.target_entities)
                ):
                    raise ValueError("reconstructed scope does not reproduce its source relationship")
            elif scope.canonical_instruction != original.strip():
                raise ValueError("non-reconstructed scope must retain exact source")
            else:
                observed = crm_collection_observation(scope.canonical_instruction)
                if (
                    observed is not None
                    and set(local.requested_outcomes) == {"read_crm"}
                    and (
                        local.requested_quantity != observed.requested_quantity
                        or not any(t.attributes == observed.canonical_attributes() for t in local.target_entities)
                    )
                ):
                    raise ValueError("local CRM quantity and attributes must match source observation")
            previous = scope.end
        gaps.append(self.raw_instruction[previous:])
        if self.objective_scope_status == "complete":
            if any(re.fullmatch(r"(?:(?:\s|[,.;!?])+|\band\b)*", gap, re.I) is None for gap in gaps):
                raise ValueError("complete scope reconstruction leaves material source unaccounted")
        return self

    def effective_forbidden_actions(self) -> list[str]:
        """Resolver-facing action forbid set (structured only)."""

        actions = {item.strip() for item in self.forbidden_actions if item and item.strip()}
        # Legacy bridge: only known action tokens from mixed forbidden_outcomes.
        for item in self.forbidden_outcomes:
            token = item.strip()
            if "." in token and " " not in token:
                actions.add(token)
        if self.send_policy.mode in {"forbid", "conditional"}:
            actions.add("gtm.email_send")
        if self.publish_policy.mode in {"forbid", "conditional"}:
            actions.add("gtm.social_publish")
        return sorted(actions)

    def blocks_send(self) -> bool:
        """Authoritative send block from structured policy (not constraint prose)."""

        if self.send_policy.mode == "forbid":
            return True
        if self.send_policy.mode == "conditional" and self.send_policy.condition in {
            "approval",
            "review",
        }:
            return True
        forbidden = set(self.effective_forbidden_actions())
        return "gtm.email_send" in forbidden

    def has_recipient_context(self) -> bool:
        for entity in self.target_entities:
            if entity.email or entity.type in {"person", "recipient", "contact"}:
                return True
            if entity.name and entity.email:
                return True
            attrs = entity.attributes or {}
            if attrs.get("email") or attrs.get("recipient") or attrs.get("crm_record_id"):
                return True
        return False


ObjectiveScope.model_rebuild()
MissionIntent.model_rebuild()


class BusinessJob(BaseModel):
    """Business work unit between intent outcomes and governed abilities."""

    model_config = ConfigDict(extra="forbid")

    job_key: str = Field(min_length=1, max_length=120)
    display_name: str = Field(min_length=1, max_length=240)
    vertical_role: str = Field(min_length=1, max_length=120)
    # Canonical outcome IDs only.
    supported_outcomes: tuple[str, ...] = ()
    required_inputs: tuple[str, ...] = ()
    produced_outputs: tuple[str, ...] = ()
    candidate_actions: tuple[str, ...] = ()
    risk_level: JobRiskLevel = "low"
    maturity: JobMaturity = "runtime_bound"
    credential_policy: Literal["none", "optional", "required"] = "none"
    approval_policy: Literal["none", "review_before_external", "always_review"] = "none"
    evidence_requirements: tuple[str, ...] = ()
    # Legacy unconditional deps — prefer dependencies when present.
    depends_on_jobs: tuple[str, ...] = ()
    dependencies: tuple[JobDependency, ...] = ()
    seed_brain_missions: tuple[str, ...] = ()


class AbilityAlternative(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(min_length=1, max_length=160)
    status: ReadinessStatus
    reason_not_selected: str | None = Field(default=None, max_length=500)


class AbilitySelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_key: str = Field(min_length=1, max_length=120)
    ability_id: str | None = Field(default=None, max_length=160)
    action_name: str = Field(min_length=1, max_length=160)
    selection_status: SelectionStatus = "selected"
    selection_reason: str = Field(min_length=1, max_length=500)
    readiness: ReadinessStatus
    vertical_role: str = Field(min_length=1, max_length=120)
    alternatives: list[AbilityAlternative] = Field(default_factory=list, max_length=20)
    credential_reference: dict[str, Any] | None = None
    side_effect_class: str = Field(min_length=1, max_length=40)
    requires_connection: bool = False
    connection_provider: str | None = Field(default=None, max_length=80)


class JobAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_key: str = Field(min_length=1, max_length=120)
    vertical_key: str = Field(min_length=1, max_length=120)
    display_name: str = Field(min_length=1, max_length=240)
    depends_on_jobs: list[str] = Field(default_factory=list, max_length=20)


class PlannedStepPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    objective_scope_id: str | None = Field(default=None, max_length=80, exclude_if=lambda value: value is None)

    step_key: str = Field(min_length=1, max_length=160)
    sequence: int = Field(ge=1)
    job_key: str = Field(min_length=1, max_length=120)
    action_name: str = Field(min_length=1, max_length=160)
    title: str = Field(min_length=1, max_length=240)
    description: str = Field(min_length=1, max_length=1000)
    depends_on: list[str] = Field(default_factory=list, max_length=20)
    output_contract: str = Field(min_length=1, max_length=240)
    input_bindings: list[dict[str, str]] = Field(default_factory=list, max_length=20)
    tool_input: dict[str, Any] = Field(default_factory=dict)
    credential_reference: dict[str, Any] | None = None
    compile_gap: str | None = Field(default=None, max_length=500)


CompositionLayer = Literal["interpreter", "algorithm", "planner"]


class LayerGap(BaseModel):
    """One missing or invalid fact from a composition layer.

    Gaps are diagnostic only. They do not grant execution authority or invent work.
    """

    model_config = ConfigDict(extra="forbid")

    layer: CompositionLayer
    code: str = Field(min_length=1, max_length=80)
    field: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=1000)
    blocking: bool = True


class IntelligenceEnvelope(BaseModel):
    """Shared work-naming contract for interpreter, algorithm, and planner.

    This is a provenance/read-model projection. It grants no execution
    authority and intentionally does not replace MissionIntent or graph
    materialization contracts. Layer gaps are collected together so a
    request does not die at the first broken layer.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=2, ge=1, le=2)
    tenant_id: str = Field(min_length=1, max_length=160)
    instruction_sha256: str = Field(min_length=64, max_length=64)
    normalized_instruction_sha256: str = Field(min_length=64, max_length=64)
    objective: str = Field(min_length=1, max_length=MAX_INTERPRETATION_OBJECTIVE)
    requested_outcomes: tuple[str, ...] = Field(default=(), max_length=30)
    material_clause_ids: tuple[str, ...] = Field(default=(), max_length=MAX_INTERPRETATION_OBSERVATIONS)
    context_requirements: tuple[str, ...] = Field(default=(), max_length=20)
    forbidden_actions: tuple[str, ...] = Field(default=(), max_length=40)
    expected_outputs: tuple[str, ...] = Field(default=(), max_length=60)
    named_job_keys: tuple[str, ...] = Field(default=(), max_length=40)
    planned_step_keys: tuple[str, ...] = Field(default=(), max_length=40)
    input_bindings: tuple[dict[str, str], ...] = Field(default=(), max_length=80)
    interpretation_evidence: tuple[dict[str, Any], ...] = Field(default=(), max_length=MAX_INTERPRETATION_EVIDENCE)
    unresolved_fields: tuple[str, ...] = Field(default=(), max_length=MAX_INTERPRETATION_OBSERVATIONS)
    assumptions: tuple[str, ...] = Field(default=(), max_length=30)
    layer_gaps: tuple[LayerGap, ...] = Field(default=(), max_length=MAX_INTERPRETATION_OBSERVATIONS)
    algorithm_results: tuple[AlgorithmResult, ...] = Field(default=(), max_length=20)
    authority_class: Literal["declarative", "read_model"] = "read_model"

    @model_validator(mode="after")
    def _algorithm_results_are_current(self) -> IntelligenceEnvelope:
        validate_composition_algorithm_results(
            results=self.algorithm_results,
            requested_outcomes=list(self.requested_outcomes),
            named_jobs=list(self.named_job_keys),
            planned_steps=list(self.planned_step_keys),
            interpretation_evidence=list(self.interpretation_evidence),
            blocking_gap_count=sum(1 for gap in self.layer_gaps if gap.blocking),
        )
        return self


class AllowedActionsProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selected_by: Literal["mission_composition_engine"] = "mission_composition_engine"
    selection_version: str = Field(default="1", max_length=40)
    user_supplied: Literal[False] = False
    validated_against_registry: bool = True
    validated_against_charter: bool = True
    validated_against_manifests: bool = True
    job_catalog_version: str = Field(default=JOB_CATALOG_VERSION, max_length=40)
    resolver_version: str = Field(default=CAPABILITY_RESOLVER_VERSION, max_length=40)


class GraphLineage(BaseModel):
    """Canonical ownership/version snapshot for the three composition graphs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    lineage_version: str = Field(default="1.0.0", max_length=40)
    semantic_owner: Literal["mission_composition.semantic_vocabulary"] = "mission_composition.semantic_vocabulary"
    semantic_version: str = Field(default="1.0.0", max_length=40)
    semantic_source_reference: str = Field(default="Ajenda shared semantic vocabulary", max_length=240)
    epistemic_owner: Literal["mission_composition.epistemic"] = "mission_composition.epistemic"
    epistemic_version: str = Field(default="1.0.0", max_length=40)
    epistemic_source_reference: str = Field(default="Ajenda epistemic context builder", max_length=240)
    operational_owner: Literal["mission_composition.plan_compiler"] = "mission_composition.plan_compiler"
    operational_version: str = Field(default="1.0.0", max_length=40)
    operational_source_reference: str = Field(default="Ajenda governed task graph compiler", max_length=240)
    authority_class: Literal["declarative", "read_model"] = "read_model"
    grants_execution_authority: Literal[False] = False


class CompositionProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interpreter_version: str = Field(default=_UNATTRIBUTED_INTERPRETER_VERSION, max_length=40)
    job_catalog_version: str = Field(default=JOB_CATALOG_VERSION, max_length=40)
    resolver_version: str = Field(default=CAPABILITY_RESOLVER_VERSION, max_length=40)
    composition_schema_version: int = Field(default=COMPOSITION_SCHEMA_VERSION, ge=1)
    grants_execution_authority: Literal[False] = False
    authority_class: Literal["declarative", "read_model"] = "read_model"
    know_how_id: str | None = Field(default=None, max_length=160)
    know_how_version: str | None = Field(default=None, max_length=40)
    components_active: list[str] = Field(default_factory=lambda: ["regex_core"], max_length=20)
    semantic_selection: SemanticSelection | None = None
    graph_lineage: GraphLineage = Field(default_factory=GraphLineage)

    @model_validator(mode="after")
    def _know_how_reference_is_complete(self) -> CompositionProvenance:
        if bool(self.know_how_id) != bool(self.know_how_version):
            raise ValueError("know-how reference requires both id and version")
        return self


class ScopedActionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_key: str
    action_name: str
    input: dict[str, Any] | None = None
    error: str | None = None


class ScopedCompositionPreview(BaseModel):
    """Existing composition projected for one source scope; non-executable."""

    model_config = ConfigDict(extra="forbid")
    scope_id: str
    named_job_keys: tuple[str, ...] = ()
    job_assignments: list[JobAssignment] = Field(default_factory=list)
    ability_selections: list[AbilitySelection] = Field(default_factory=list)
    planned_steps: list[PlannedStepPreview] = Field(default_factory=list)
    action_inputs: list[ScopedActionInput] = Field(default_factory=list)
    clarifications: list[Clarification] = Field(default_factory=list)
    local_plan_ready: bool = False
    acceptance_contract: dict[str, Any] = Field(default_factory=dict)
    expected_deliverable: DeliverableRequest | None = None
    grants_execution_authority: Literal[False] = False


def scoped_plans_executable(intent: MissionIntent, previews: list[ScopedCompositionPreview]) -> bool:
    """Check complete, executable local plans, without assessing future result proof."""
    return (
        intent.objective_scope_status == "complete"
        and bool(previews)
        and all(preview.local_plan_ready and bool(preview.planned_steps) for preview in previews)
    )


class MissionCompositionRecord(BaseModel):
    """Canonical per-mission composition artifact before runtime admission."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=COMPOSITION_SCHEMA_VERSION, ge=1)
    proposal_id: str = Field(min_length=1, max_length=80)
    # Default preserves schema-v2 rows that predate thread scoping (migration 0036).
    interpretation_thread_id: str = Field(default="legacy-unscoped", min_length=1, max_length=80)
    proposal_status: ProposalStatus = "interpretation_ready"
    # Populated after successful confirm for idempotent retries (tenant-scoped store).
    confirm_receipt: dict[str, Any] | None = None
    instruction: str = Field(min_length=1, max_length=8000)
    raw_instruction: str = Field(default="", max_length=8000)
    normalized_instruction: str = Field(default="", max_length=8000)
    intent: MissionIntent
    job_assignments: list[JobAssignment] = Field(default_factory=list, max_length=40)
    ability_selections: list[AbilitySelection] = Field(default_factory=list, max_length=40)
    forbidden_actions: list[str] = Field(default_factory=list, max_length=40)
    allowed_actions: list[str] = Field(default_factory=list, max_length=50)
    allowed_actions_provenance: AllowedActionsProvenance = Field(default_factory=AllowedActionsProvenance)
    requested_allowed_actions: list[str] | None = Field(default=None, max_length=MAX_REQUESTED_ACTIONS)
    scoped_previews: list[ScopedCompositionPreview] = Field(default_factory=list, max_length=10)
    missing_connections: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    approval_gates: list[str] = Field(default_factory=list, max_length=20)
    planned_steps: list[PlannedStepPreview] = Field(default_factory=list, max_length=40)
    intelligence_envelope: IntelligenceEnvelope | None = None
    # Additive read-only source applicability/capacity result. This does not
    # grant runtime authority or replace action/credential admission.
    coverage_assessment: CoverageAssessment | None = None
    # Additive pre-runtime knowledge state; never a runtime authority source.
    epistemic_context: EpistemicContext | None = None
    task_graph_preview: dict[str, Any] = Field(default_factory=dict)
    planner_proposal: dict[str, Any] | None = None
    planner_provenance: dict[str, Any] | None = None
    clarifications: list[Clarification] = Field(default_factory=list, max_length=MAX_INTERPRETATION_OBSERVATIONS)
    ready_to_start: bool = False
    composition_provenance: CompositionProvenance = Field(default_factory=CompositionProvenance)

    @model_validator(mode="before")
    @classmethod
    def _attribute_new_composition_interpreter(cls, value: Any) -> Any:
        """Copy attribution from live typed intent; leave historical JSON as recorded."""
        if not isinstance(value, dict) or not isinstance(intent := value.get("intent"), MissionIntent):
            return value
        provenance = value.get("composition_provenance", CompositionProvenance())
        if isinstance(provenance, CompositionProvenance) and "interpreter_version" not in provenance.model_fields_set:
            return {
                **value,
                "composition_provenance": provenance.model_copy(
                    update={"interpreter_version": intent.interpreter_version}
                ),
            }
        return value

    @model_validator(mode="after")
    def _selected_actions_subset(self) -> MissionCompositionRecord:
        if self.intent.objective_scope_status is not None:
            if [p.scope_id for p in self.scoped_previews] != [s.scope_id for s in self.intent.objective_scopes]:
                raise ValueError("scope previews must match interpreted source scopes")
            if self.ready_to_start:
                from backend.services.mission_composition.plan_compiler import compile_task_graph_preview

                if not scoped_plans_executable(self.intent, self.scoped_previews):
                    raise ValueError("scope local execution plans incomplete")
                expected_steps: list[PlannedStepPreview] = []
                for preview in self.scoped_previews:
                    for step in preview.planned_steps:
                        expected_steps.append(step.model_copy(update={"sequence": len(expected_steps) + 1}))
                if (
                    self.planned_steps != expected_steps
                    or self.ability_selections != [a for p in self.scoped_previews for a in p.ability_selections]
                    or self.job_assignments != [j for p in self.scoped_previews for j in p.job_assignments]
                    or self.task_graph_preview
                    != compile_task_graph_preview(expected_steps, selections=self.ability_selections)
                ):
                    raise ValueError("combined graph must preserve every local plan")
            elif (
                self.allowed_actions
                or self.ability_selections
                or self.planned_steps
                or self.job_assignments
                or self.task_graph_preview.get("nodes")
            ):
                raise ValueError("unresolved scoped preview cannot be admitted")
        if self.intent.temporal_source_overrides:
            from backend.services.mission_composition.interpretation.lexical import temporal_source_overrides

            selection = self.composition_provenance.semantic_selection
            if (
                selection is None
                or temporal_source_overrides(self.intent.normalized_instruction, selection)
                != self.intent.temporal_source_overrides
            ):
                raise ValueError("temporal source records must match composition semantic provenance")
        runtime_selected = sorted(
            {
                item.action_name
                for item in self.ability_selections
                if item.selection_status == "selected" and item.readiness == "ready"
            }
        )
        if list(self.allowed_actions) != runtime_selected and self.ability_selections:
            self.allowed_actions = runtime_selected
        return self
