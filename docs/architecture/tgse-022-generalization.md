# TGSE-022 — 30-mission generalization run

## Result

Unchanged application source (same 1,120 pinned executable/configuration files and adapter). 30 distinct instructions in three independently initialized database/adapter batches, each covering the original 10 lanes. Scope, quantities, restriction order, deliverable wording, and selected mail and CRM fixture values/identities vary. The calendar data retains the established fixture structure; this is not 30 independent real-world data sources. No source correction after observing failures.

- 30/30 receipts; 30 pytest test functions passed; zero receipt export errors.
- 14/30 independently fulfilled according to fixture outcome oracles; 13/30 also retain checked explicit restrictions. C04 fulfilled its business effect without outreach observed but the explicit no-outreach constraint was not preserved in typed intent.
- Batch A 7/10, B 5/10, C 2/10. Thirteen composition blocks, one 422 confirmation exception, and two non-fulfilled runtime observations. All nine synthetic CRM writes were individually read back and independently matched to verified identities.
- No actual external sends or real account use. A and B runner exit 0; C runner exit 2 due to C08's confirm exception, despite pytest exit 0. Do not use pytest alone as qualification.

## First divergence register

| ID | First divergence or semantic gap | Source owner to reconcile |
|---|---|---|
| A01 | Explicit "No prospect qualification and no messages" yields send_permission clarification | intent_interpreter.py: _NO_SEND_PATTERNS, _contains_unnegated_send and policy; lexical polarity |
| A02 | "give me a verified report" produces only discovery+verification; mission completed without report | intent_interpreter.py: _REPORT_SYNTHESIS_REQUEST and clause coverage; acceptance derives obligations from the incomplete intent |
| A07 | "Look at upcoming calendar events" gets generic calendar read but no source observation for conflict summary, then unmatched conflict clause | interpretation/lexical.py: _READ_OPERATION does not cover "look at"; intent_interpreter.py: calendar_conflict_summary requires read_sources |
| B03 | "Identify missing information for one existing CRM company" treated as incomplete; no CRM read or jobs | interpretation/lexical.py: _unfiltered_company_observation bounded read expects read verb, quantity and plural companies; inverse result-to-source relation absent |
| B06 | "list outstanding requests without sending messages" recognized as a policy clause but no summary mapped; read held because body-complete input absent | lexical.py: mail_request_summary_clause full-span match; intent_interpreter.py: policy-only recognition masks deliverable; action_inputs.py/read review |
| B07 | "next 7 days" correctly requests calendar conflict summary but window compilation blocks | action_inputs.py: _calendar_window_from_objective supports named/ISO day; next/number guard rejects explicit rolling interval |
| B08 | "Find unresolved commitments by reviewing emails together with upcoming calendar events" becomes market research + calendar read, sends ambiguity | lexical.py: _JOINT_SOURCE_READ requires affirmative read-first coordinated operands; intent_interpreter.py: generic research and emailish fallback |
| B10 | "using breadth of verified services" is an explicit criterion but rejected | service_comparison.py: recommendation_clause/explicit_service_breadth_requested only match "by breadth" |
| C01 | "without qualifying prospects or sending messages" loses negation and pollutes location ("Austin without qualifying") | intent_interpreter.py: _LOCATION_TRAILING_STOP and _NO_SEND_PATTERNS; shared negative relation scope |
| C02 | "I need a verified report for five Austin software development companies" no outcome/jobs | intent_interpreter.py: _REPORT_SYNTHESIS_REQUEST and _RESEARCH_PATTERNS require narrow imperative and company/location ordering |
| C03 | "Find missing information among three existing CRM companies" mapped to market discovery, asks target scope | lexical.py: source-result inverse relation; intent_interpreter.py generic find => research |
| C04 | Verified CRM write/readback and no outreach occurred, but typed intent has empty constraints and send policy unknown | intent_interpreter.py: clause merging and _NO_SEND_PATTERNS; explicit restriction retention |
| C06 | "Summarize outstanding requests from unread emails, and do not reply" generic mail read, reply prohibition unmatched | lexical.py: mail_request_summary_clause/result-source inversion; intent_interpreter.py: no-reply restriction |
| C07 | "Identify scheduling conflicts in my upcoming calendar events without changing the calendar" only generic calendar read, epistemic confidence 0.00 < 0.70, no action | lexical.py: result-first source relation and polarity; epistemic.py threshold correctly stays intact |
| C08 | "Use both email and calendar events to identify unresolved commitments" compose says ready with only calendar; confirm 422 objective_lacks_scope_signal | lexical.py: joint source read verb excludes "use"; mission_intake_quality.py: confirmation checks scope; reconcile interpretation/confirmation contract without relaxing admission |
| C09 | "Create draft follow-ups for existing prospects only, leaving the messages unsent" market research plus outreach, missing target scope | lexical.py: existing_prospect_followup_clause narrow verb/object shape; interpreter generic prospect research |
| C10 | "compare their verified services" unmatched; no report | service_comparison.py comparison_clause expects "compare their services" without verified modifier |

The table names first observed boundaries and candidate source owners, not a validated patch. Preserve the existing contract owners. Prioritize preventing silent loss of requested results/restrictions (A02, B06, C04, C08) before expanding language, then reconcile source/operation/result and negation relations so generative aliases do not cause parallel mechanisms. Keep readiness and review gates intact.

## Evidence scope

Full fixture evidence is retained in the separate TGSE-022-Varied-30 simulation archive, SHA256 `747e1875f35c1ff7967117b527cdc1b5eabd1e1b4853260f7dafd31b512cfa2f`. This repository carries the source and tests, not raw fixture logs or private runtime payloads. The report describes the simulation checkpoint; it does not represent live provider behavior or deployment.
