# TGSE-023 — Interpretation failure-origin register and PR #773 correction

Scope: retain TGSE-022 exact realization commit 3ca9745665df77f36affccaf6ea4b89b275a4233. Correct repository proof failures separately from subsequent intelligence development. Analysis is based on the 30-mission archive, input/compose/confirm/launch/runtime receipts and immutable executable source; not a claim of production operation.

## Repository regression reconciliation

| Finding | Origin and implemented correction |
|---|---|
| Lead-quality pinned output digest | Projection diff against main showed **only** removal of the second `$.input.prospects` binding from `research.observe_contacts`; the independent identity verifier owns the candidate set and contact observation supplies `$.input.context.observed_contacts`. The existing binder merges same-path lists, so restoring the competing path would expand authority and mix identity sets. Reviewed the exact diff, refreshed digest, and added assertions for single verifier-owned prospect binding and separate contact evidence. |
| Add-to-contacts graph | Verified-only company save specialization treated explicit contact destination as company persistence. Shared lexical owner now observes affirmative add/save-to-contacts; typed context retains the relation. Existing CRM job specializes to verified identity plus observed-contact dependencies; qualification only when requested. Existing compiler binds both distinct products; existing upsert handler requires real verified company identities and one distinct, unambiguous observed email for each eligible company, refuses incomplete/unrelated/non-real/duplicate evidence and identity overlays before provider call. No synthetic address or arbitrary qualification. Existing human approval and readback path retained. |
| Evidence projection fixture | Current durable EvidenceRecord requires non-null mission_id. Inherited test double omitted it. Fixture aligned to actual schema; runtime tenant/mission identity filtering untouched. |
| CI quality gates | Ruff lint/format corrected with Unicode literal values retained; mypy repairs use precise generic/container/return annotations, validated typed credential references and source-type narrowing without bypassing checks. Existing workflow gates unchanged. |

## Interpretation audit: 17 material findings from 30 missions

14/30 independent effects, 13/30 with checked explicit restrictions retained. 16 nonfulfilled missions and one extra explicit restriction-loss case. The restriction checker is not exhaustive: it misses some nominal/gerund/unsent/calendar mutation prohibitions, so 13/30 is not a full polarity qualification. A10 (clarify strongest-match criterion and use supplied answer) is an appropriate clarification, not a defect. B05's “websites only” modifier may attach to the filter or to output fields; the identity oracle alone does not qualify strict field projection.

### Priority 1: prevent silent loss of user meaning

- **A02:** requested verified report omitted; runtime accepted completed discovery because acceptance consumed incomplete aggregate intent.
- **B06:** outstanding-request summary clause recognized as a policy-only clause; no report obligation, mailbox input omitted complete body, reviewer correctly held it. Repair interpretation, not review.
- **C04:** actual CRM writes/readbacks completed without outreach, but explicit no-outreach restriction not retained in typed policy or forbiddances. Effect proof alone is insufficient.
- **C08:** coordinated email/calendar directive marked ready with calendar only; confirm correctly returned 422 scope error. Restore both sources and result relation before planning; preserve confirmation.
- **C03/C10:** material clauses map to canonical outcomes that are absent globally (read_crm / synthesize_research_report). Central reconcile each material clause, bound relationship, restriction and deliverable with aggregate intent. Do not accept one recognized neighbor as accounting for another unrecognized result or negative relation.

### Shared mechanism register

| Family | Cases | Verified origin and proposed reconciliation |
|---|---|---|
| Polarity, segmentation and entity boundaries | A01 C01 C04 C06 C07 C09 | `intent_interpreter._CLAUSE_ACTION_START/_CLAUSE_SENTENCE_SPLIT` exclude nominal "No ..."; `_NO_SEND_PATTERNS`, `_LOCATION_TRAILING_STOP` and lexical `qualification_prohibition_observations/_NEGATIVE_LIST_PREFIX` do not consume the same polarity spans. C01 loses send/qualification, clause mapping falsely includes send, location polluted with "without qualifying." Reuse `partition_clause_polarity` to preserve explicit prohibitions including nominal, gerund, reply/unsent/outreach and write restrictions with exact action scopes. C03 already retains forbidden CRM write actions and constraint but typed write policy remains unknown. |
| Source–operation–result relations | A07 B03 B06 B08 C03 C06 C07 C08 | `lexical.source_read_observations`, `joint_mail_calendar_read/joint_commitment_requested`, `crm_collection_observation`, `mail_request_summary_clause/calendar_conflict_summary_clause` are strongly source/read-first. Result-first, "by reviewing", "from", "use both" reorder equivalent roles and generic "find" can imply public market research instead of existing CRM retrieval. Support reciprocal typed source/operation/result roles via the existing lexical owner; preserve bounded singular one/company, dual sources, explicit result, no inferred additional source. |
| Report and comparison deliverable | A02 C02 B10 C10 | `_REPORT_SYNTHESIS_REQUEST` misses "give me"/"I need"; `service_comparison.comparison_clause` misses "verified services"; `recommendation_clause/explicit_service_breadth_requested` miss "using breadth". Treat result relation separately from directive phrasing; retain evidence requirements and criterion, reconcile clause/aggregate outcomes and acceptance. |
| Stored-prospect follow-up | C09 | `existing_prospect_followup_clause` accepts narrow write/draft/prepare shapes. "Create draft follow-ups ... existing prospects only" becomes new market discovery and outreach. Bind existing stored-prospect source, explicit unsent policy, local draft output; no inferred discovery, qualification, enrichment, or send. |
| Calendar interval compiler, **not interpretation** | B07 | Correct calendar/read/report intent, but `action_inputs._calendar_window_from_objective` only accepts named/ISO calendar day and conflict guard rejects explicit "next 7 days." Represent explicit rolling interval against shared UTC anchor without silently widening or relaxing complete provider read. |

C07 epistemic gate and C08 confirmation gate behaved conservatively. B06 held review for incomplete input. Do not bypass those controls to improve pass counts.

Proposed simulation order: (1) material-clause/aggregate/acceptance completeness plus polarity; (2) reciprocal result/source relationships; (3) lexical report/comparison criteria and existing prospect scope; (4) typed rolling calendar window. For each pass, use held-out contrary examples and reciprocal reproduction; require no lost negation, demanded artifacts independently verified, same scope and actual source evidence, no unauthorized writes/sends. GRAFT remains observational, no competing interpreter or governance mechanism. The known generalization register is deliberately **not** normalized by the CI repair.

## Corrected candidate execution

- Ruff lint and formatting pass on backend, tests, validation scripts; mypy passes on 453 source files. All four static contract sentinels pass.
- Focused reproduction: 167 passed (including original three failing regression tests and new contact route/evidence checks). Production provider calls were mocked for the new contact-write unit cases.
- Real isolated PostgreSQL/Redis fixture replay against the corrected repository source: original 10/10 independently fulfilled, M04 retained; 30 variants A=7/10, B=5/10, C=2/10. All 40 receipts captured, no export errors; identical per-case fulfillment and outcome to the prior varied suite. C08 still produces a 422 confirmation rejection. Three independently verified CRM company writes in each batch; no live provider access.
- Prior graph-selected full proof replay independently executed; see final run evidence and CI for outcome. Do not claim full CI or merge readiness until completed on the correction commit. Interpretation defects listed above remain explicit subsequent simulation obligations.
