# PR #569 forward lineage: interpretation, scope and downstream contracts

**Status:** Source-backed chronological investigation, **not** a production-code change or proof of full runtime recovery.  
**Start:** Immediately after frozen merged PR #569. Historical PR range #570–#731 (last main-targeted PR observed in current index), indexed by exact PR number.  
**Main observed:** `6c90f7933fd23bacfe7a28bc11d56d8a8c50986a`.  
**Recovery observed before audit:** `d261a61dfb5cd9451356b87258ebf8cf7cba7204`.  
**Evidence source:** GitHub's own PR descriptions, merge metadata, complete changed-file listing, selected source patches, current source as comparative end state, and linked test/workflow references. `scripts/validation/audit_pr569_forward_lineage.py` generates **one indexed record per PR**, full path-level source and excerpt evidence, with separate Markdown and JSON artifacts in the audit workflow.

## Contract examined

`instruction → source clauses → normalized requested/forbidden meaning → entity and quantity scope → semantic evidence → feedback → MissionIntent → job catalog/resolver → typed action inputs → governed plan → confirmation → task graph → queue/worker → artifacts and mission report`.

This investigation asks which changes **actually advance this chain** and whether later PRs preserved or lost necessary relations. It does not judge success by a single prompt passing.

## Historical causal distinction

The operator reports that Ajenda's recurring *software-development companies in Austin plus report* mission stopped succeeding in the period beginning with #570. That is valuable incident evidence. But **PR #570 itself changed graph/filesystem projection tooling, not operational mission interpretation or runtime modules**, based on the complete four-file PR diff. It is not valid to attribute the executable regression directly to that PR without a historical runtime bisect. The first major *operational relocation* sequence appears at #575, #577, #578, #580, #581 and #585. The PRs describe maintaining public seams and passing their stated CI tests, but those claims do not replace real mission-lifecycle proof.

## Sequential high-impact stages, in PR number order

### #570–#574: graph-driven planning, no direct interpreter behavior

- **[#570](https://github.com/1devteam/ajenda-ai/pull/570)**: add graph-filesystem projection and its tests; 4 files; **no production mission code edit**.
- **[#571](https://github.com/1devteam/ajenda-ai/pull/571)**: graph-derived business-profile neighborhood relocation, touching profile routes and a one-line composition service reference.
- **[#572](https://github.com/1devteam/ajenda-ai/pull/572)**: federate GRAFT evidence into filesystem Shadow frontier, read-oriented tooling.
- **[#573](https://github.com/1devteam/ajenda-ai/pull/573)**: target filesystem placement audit tooling.
- **[#574](https://github.com/1devteam/ajenda-ai/pull/574)**: ASCII-v2 and repository source topology investigation scripts. These PRs are architecture *observation* tools rather than resolved source-to-entity contracts.

### #575–#585: major ownership relocation

- **[#575](https://github.com/1devteam/ajenda-ai/pull/575)**: extract 51 Pydantic mission API models into `mission_contracts.py`; re-export stable route names. The PR body claims unchanged route functions and passed gates.
- **#576**: proposed runtime route move, **not merged**; do not classify as adopted code.
- **[#577](https://github.com/1devteam/ajenda-ai/pull/577)**: extract 16 runtime operations behind mission route adapters; preserve handlers and patch seams.
- **[#578](https://github.com/1devteam/ajenda-ai/pull/578)**: split `intent_interpreter.py` and `interpretation/rule_engine.py`; deterministic regex, scope extraction and clause classification moved, public interpreter entrypoint preserved. The PR explicitly *intended* behavior equivalence; it did not introduce a typed clause-to-target relation.
- **#579**: facade-only action-input extraction, **not merged**.
- **[#580](https://github.com/1devteam/ajenda-ai/pull/580)**: split the monolithic action input dispatcher into research, analysis, sales, communication, provider-read and shared input families. The PR documented a large projected graph impact (209 upstream consumers and 62 impacted tests). Public `build_action_input` surface retained. Actual behavior equivalence needs input-by-input proof.
- **[#581](https://github.com/1devteam/ajenda-ai/pull/581)**: relocate composition into proposal, confirmation and compilation phase owners, retaining `MissionCompositionService` as wrapper and call-time patch bindings. This materially increases the number of cross-module lifecycle boundaries to verify.
- **#582**: alternate action-input refactor, **not merged**.
- **[#584](https://github.com/1devteam/ajenda-ai/pull/584)**: graph resolution enhancement. **[#585](https://github.com/1devteam/ajenda-ai/pull/585)**: coordinated runtime, mission, ability, RevOps and action-handler relocation. Preserve independently owned runtime authority; do not import the whole refactor to recovery merely for smaller source files.

### #586–#621: graph, observation and semantic revision

- **#587/#588/#589/#591/#597/#598**: improve dependency graph, identify registration versus selection semantics, and reconcile GRAFT evidence. Reusable as external diagnostics; graph import edges alone cannot prove runtime equivalence.
- **#596 and #600**: runtime ledger proposals **not merged** on their named PRs; do not assign their code directly to main from those PR numbers. **[#601](https://github.com/1devteam/ajenda-ai/pull/601)** and **#602** introduce/reconcile causal runtime evidence and first-divergence projection. This is valuable for observing producer→consumer handoffs.
- **[#603](https://github.com/1devteam/ajenda-ai/pull/603)**: one-line deterministic-rule correction preserving typed deliverable coverage; an example of a later semantic correction, not a complete relational redesign.
- **[#608](https://github.com/1devteam/ajenda-ai/pull/608)**: preserve explicit public-web-only source restrictions through the interpreter, research action inputs and runtime observations. Its PR describes 10-lane fixture proof but explicitly excludes live external-provider verification.
- **[#609](https://github.com/1devteam/ajenda-ai/pull/609)**: persisted charter authority on composition path. **[#617](https://github.com/1devteam/ajenda-ai/pull/617)**: source-verified revalidation transaction problem caused tenant RLS context loss before quota write; fix moved tenant-context reactivation to the correct boundary. Important execution-contract evidence; not an interpreter semantic improvement.
- **[#619](https://github.com/1devteam/ajenda-ai/pull/619)**: introduced `SemanticSnapshot`, `ReviewedCompositionSnapshot`, `SemanticRevisionComparison`, content fingerprints and reviewed-versus-revalidated meaning comparison, along with Change C lifecycle changes. These are potential **high-value reusable read-model contracts**. But the `SemanticSnapshot` captures `interpreted_clauses`, `requested_outcomes` and `target_entities` separately; it does not establish their relationship. Also contains a broad set of business measurement and persistence changes that should not be imported into interpretation wholesale.
- **#618** was merged into the Change C feature branch; classify as intermediate lineage incorporated through #619, not a direct main PR.

### #622–#658: governed runtime/public evidence and broad research strengthening

- **#622/#629–#632**: business-measurement/assessment evidence and ontology changes; inspect when assessment context crosses composition boundaries, not as substitutes for sentence-level scope.
- **#633/#634**: unmerged PRs; record their patches as proposals, **not automatically deployed functionality**.
- **[#636](https://github.com/1devteam/ajenda-ai/pull/636)**: public research evidence-first rebuild over tool execution, schema and producer responsibilities; **[#647](https://github.com/1devteam/ajenda-ai/pull/647)** later promotes the rebuild branch. PRs #646 and #648–#655 targeted the intermediate rebuild branch; their actual ancestry must be checked through #647 rather than assumed independently.
- **[#657](https://github.com/1devteam/ajenda-ai/pull/657)**: large interpreter, rule engine, action input, capability, plan, artifact and runtime behavior expansion. Adds relation requirements for reference-company business type, website observation and social-draft distinctions. Reusable **conceptual boundaries** exist, but they cover many concerns and do not prove canonical cross-clause relation preservation.
- **[#658](https://github.com/1devteam/ajenda-ai/pull/658)**: honest valid-empty research report handling; distinguishes empty observed result from provider error. Relevant to the Austin report mission's terminal truth, not direct clause scope.

### #663–#687: advisory clause proposal and targeted interpretation repairs

- **[#663](https://github.com/1devteam/ajenda-ai/pull/663)**: introduced `OutcomeClauseProposal` and `validate_outcome_proposal`, an optional canonical-outcome model adapter. Validation enforces known clause IDs and canonical vocabulary. **Source inspection of current main shows it then appends accepted outcomes to a global list**, without a typed entity/polarity binding; model proposals are off by default absent explicit provider. This is a **partial architectural advance**, not a completed interpretation loop. The PR body expressly deferred production wiring.
- **[#675](https://github.com/1devteam/ajenda-ai/pull/675)**: derive contact observation for research-backed internal CRM persistence. Useful dependency semantics; still uses instruction-wide matching and context conditions.
- **[#678](https://github.com/1devteam/ajenda-ai/pull/678)**: separates plural discovery candidate verification from singleton direct public identity and aligns intake quality at proposal/confirmation; valuable **typed-input distinction**, not general multi-target mapping.
- **[#683](https://github.com/1devteam/ajenda-ai/pull/683)**: distinguishes provider-specific HubSpot prohibitions from allowed internal CRM work and guards provider selection. Valuable **scope-specific prohibition concept**; implementation still relies on regex/flags rather than canonical clauses with bound targets.
- **[#687](https://github.com/1devteam/ajenda-ai/pull/687)**: separates descriptive purchase comparisons from named organizations, maintaining unsupported comparisons as explicit clarification. Useful principle: do not let a noun or quoted title authorize a company lookup.

### #692–#717: repeated semantic/source/readiness repair

- **[#693](https://github.com/1devteam/ajenda-ai/pull/693)**: explicitly documents a prohibition being mistaken for a research company. It added sentence/contrast-local guards to named interaction subject extraction. This is historical **direct evidence** the scope defect class was encountered; it is not a full source-to-target contract.
- **[#697](https://github.com/1devteam/ajenda-ai/pull/697)**: fixes named-prospect identity, quantity default, missing qualification as unknown instead of zero, and profile readback. Strong candidate for typed quantity and identity preservation; inspect surrounding source before reuse.
- **[#701](https://github.com/1devteam/ajenda-ai/pull/701)**: protects explicit no-recipient-lookup constraints from adding discovery/enrichment as a hidden draft dependency; introduces clause filtering and a downstream resolver guard. A key contract insight: prohibitions must survive dependency expansion, not merely be interpreted upstream.
- **[#710](https://github.com/1devteam/ajenda-ai/pull/710)**: preserves no-public-web/no-external-action boundaries through proposal and confirmation, and makes explicit goals/report outcomes visible. Again adds a targeted constraint handoff.
- **[#711](https://github.com/1devteam/ajenda-ai/pull/711)**: profile-sourced internal introduction rather than an unwanted external lookup; **[#712](https://github.com/1devteam/ajenda-ai/pull/712)**: separate relative goal time windows from quantity parsing. Both contain useful scope-disambiguation distinctions.
- **#714–#717**: public research scope, identity, evidence, and candidate handoff improvements. Do not equate passing isolated public research tests with complete deployed Austin mission execution.

### #718–#731: external observation and Austin regression

- **[#718](https://github.com/1devteam/ajenda-ai/pull/718)**: reinforces external Shadow/GRAFT separation from execution.
- **[#719](https://github.com/1devteam/ajenda-ai/pull/719)**: adds `scripts/validation/shadow_interpreter_trace.py`; source uses an opt-in local trace and restores the previous trace function. It observes decisions and bounded field changes without production interpreter imports, queue or worker side effects. This is a **strong candidate for recovery-compatible observation tooling**, subject to its current module dependencies and redaction review.
- **[#720](https://github.com/1devteam/ajenda-ai/pull/720)**: graph-runtime-impact evidence tool.
- **[#721](https://github.com/1devteam/ajenda-ai/pull/721)**: moves runtime observation delivery after transaction commit; source distinguishes observation sessions from authority-bearing transaction work. Useful observer ownership principle; do not pull its governance policy wholesale.
- **[#722](https://github.com/1devteam/ajenda-ai/pull/722)**: adds `scripts/validation/mission_information_flow.py` that correlates runtime export, saved records, deliverables, optional Shadow replay, GRAFT and known passing reference. PR references [342 integration tests, two skipped](https://github.com/1devteam/ajenda-ai/actions/runs/44911611674/job/136868449038) and controlled first-party Austin fixtures. **Its own PR states that original dev Austin mission replay remained open.** This is strong evidence of a partial test restoration, not proof that the operator's real mission was cured.
- **[#723](https://github.com/1devteam/ajenda-ai/pull/723)**: recognizes “give me a short report with source links” as report synthesis rather than only discovery; confirms the observed mission lacked a synthesis outcome. Local tests reported passing, **live dev replay pending**.
- **[#724](https://github.com/1devteam/ajenda-ai/pull/724)**: merged WIP Austin research/evidence checkpoint across web extraction, acceptance, tools and worker contracts; explicitly separate its changes and proof from #722–#723. Its WIP label and merge status do not imply end-to-end success.
- **#725–#728**: DNS/dependency/frontend maintenance; not a new interpretation contract.
- **#731**: frontend dependency maintenance, last merged PR to `main` in the inspected history. Later #729, #730, #732–#735 and #740–#741 are recovery-branch work and **not** part of this `main` lineage.

## Architectural reconciliation decision

**Do not import all post-569 code.** Reuse only source-proven mechanisms after tracing both the original introduction and every subsequent correction.

1. **Adapt, not transplant, the #663 clause proposer:** it provides clause identity and bounded advisory vocabulary; it is missing polarity, normalized target identity, explicit source offsets and scope-safe projection. Feed any future proposer into a single typed reconciler before global outcomes.
2. **Adapt #619 snapshots:** preserve immutable semantic/reviewed read models and revision comparison, but snapshot the **validated clause→outcome→target relations** instead of independently hashing possibly inconsistent flat fields.
3. **Evaluate #719 and #722 as observation tools:** they are particularly aligned with Shadow's non-interference contract. Reuse only after verifying their dependencies and capture coverage; never make Shadow/GRAFT runtime authorities.
4. **Carry semantic distinctions from #683/#687/#693/#697/#701/#710/#712:** provider-specific prohibitions, comparative noun versus named entity, excluded interaction subjects, named-prospect uncertainty, dependency restrictions, public-web no-use, goal temporal scope. Model these as relation rules/constraints rather than adding the historical regex patches one by one.
5. **Treat #575/#578/#580/#581/#585 as regression-risk boundaries:** compare their relocation contracts, caller alias identities, runtime task bindings and real proof history; do not treat a green unit suite as evidence that the old complete Austin report was preserved.
6. **Keep owner boundaries:** semantic interpreter owns meaning; composer projects governed work; planner binds typed inputs; worker/Assurance enforce runtime authority; Shadow/GRAFT observe only. Neither feedback nor snapshots grant action authority.

## Verification that is still missing

- Independent branch-by-branch merged SHA ancestry, including intermediate-branch work and overlapping changes.
- A source/behavior replay at the **pre-#575** and **post-#581** milestones, without conflating that with current recovery work.
- Full runtime evidence of the original Austin mission at each suspected milestone. The historical #722/#723 PRs **themselves** say original dev replay remained open.
- Exact scoped relation handling for positive/negative clauses, multiple target entities, conflicting quantities, and derived dependencies.
- A verified consumer graph through `action_input_research.py` first-entity selection, composition and confirmation, with no shadow-write authority.
- Proof that a later mechanism survives subsequent PR changes, not merely that its introduction PR tests passed.

## Sign-off

**Historical source inventory: substantial and actionable; complete dynamic causality: not yet proven.** The recommended next engineering decision is a **coherent relational interpretation contract** integrated with existing recovery ownership, informed by the historical mechanisms above. The audit does not alter project main, recovery runtime, database or workers.
