# Obligation drop assessment (asago producer, p70 and p53 generate runs)

Scope: read-only. Producer source at `/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator` (line numbers verified at HEAD `b8182e8c`); run evidence under `/Users/hjrnunes/workspace/hjrnunes/asago-orch/runs/`. No live model calls, no gold reads. Supporting scripts and outputs live next to this file (`funnel.py`, `summarize.py`, `mapping.py`, `dump.py`, `summary-p70-p53.txt`, `mapping.json`, `mapping-lists.txt`, `routes-positive.txt`, `samples/`).

## 1. Direct answers

**(a) Does a cap or selection step drop applicable obligations ("12 obligations")?** No. No code path caps obligations at 12, and no budget or batch cap dropped an obligation in any p70 or p53 run.

- The number 12 is `MAX_CONTEXT_ROWS_PER_ACTION = 12` (`src/asago_scenario_generator/stpa/models/control_structure.py:911`). It bounds the rows of the per-control-action context table shown to the slot-filling model. It has nothing to do with obligations. In p70 it cut a table only 6 times across 6 runs (airbnb r1: CA-3-1 and CA-3-2 at 24 rows each; airbnb r2: CA-3-1 at 15; klarna r1: 1; klarna r2: 2; occiai: 0), with `hidden_values` = 0.
- The obligation projection budget (`max_candidates=256`, `max_derivation_work=4096`, `pipeline/projection_contracts.py:541-542`) deferred 0 rows in every run checked.
- Routing batches of 8 (`pipeline/model_runtime.py:17`) split, they do not drop; `prompt_budget_exceeded` never occurred.
- The real loss is **deterministic taxonomy mapping**, not a cap: 57-73% of plan rows are `governance_only` because the risk has no path risk → OWASP LLM → OWASP Agentic threat → attack pattern (section 5). Most of these risks were judged *actionable* by the model.
- The second loss is that **almost no applicable obligation is ever targeted**: at most 1 targeted route per run across all 12 runs. The few risks that do reach a pattern are paired with unrelated patterns through `related_category_expansion`, and the routing model correctly rejects those pairings.

**(b) Do model judgments wrongly drop obligations?** Rarely, and most judgment errors do not affect obligations at all.

- Risk actionability (Stage 1a) does not gate obligations: the planner receives all risk cards; actionability only filters the loss-analysis input (`stpa/system_model/run.py:227-237`). Sampled error rate: 1 clear error in 80 decisions.
- Routing dispositions are mostly correct given the nonsensical pairings. I found 4 clear wrong drops in p70 where a prompt-injection-type pattern was paired with the prompt-priming risk on a tool-using agent and the model said the mechanism was absent or unproven. The `mechanism_assessment` field is systematically wrong for injection patterns (65-88% marked `absent_from_system` on agents that have tools), but `risk_alignment=mismatch` masks this today.
- Hazard verification rejections are mostly legitimate (malformed deviations that restate the trigger rather than the action state). About 6 of 56 sampled verdicts contradict their own rationale. The correction pass recovers many rejected ICAs, and the escalation hazards that verification rejected survive through other ICAs.
- Slot N/A judgments are correct for WRONG_DURATION (108 of 109 are N/A, consistent with instantaneous actions). For other UCA types, 2 of 15 sampled N/A decisions are clearly wrong and 3 are borderline.
- Outcome link: score shows `loss_stage: not_generated` for only 1 gold item in p70 (airbnb r2) and 2 in p77 (airbnb r2, klarna r2). All other misses are `packaged_no_match`. Generation-side obligation loss therefore explains little of the measured recall loss.

## 2. Funnel per target (p70 and p53)

Columns: risk cards; Stage 1a actionability (actionable / outside_boundary / not_applicable); plan rows (governance_only / applicable); final routes (proposed_not_applicable / unresolved / targeted); accounting stops on applicable rows (risk_pattern_mismatch / no_structural_route / other); slot-fill ICA findings; scenarios (requested / published / functional_test / failed).

| Run | Risks | Act / Out / NA | Plan gov / app | Routes PNA / Unr / Tgt | Stops mismatch / NSR / other | ICA findings | Scenarios req / pub / ft / fail |
| --- | --- | --- | --- | --- | --- | --- | --- |
| p70 airbnb r1 | 121 | 92 / 25 / 4 | 107 / 77 | 52 / 25 / 0 | 52 / 19 / 6 (na_incomplete) | 146 | 123 / 54 / 68 / 1 |
| p70 airbnb r2 | 121 | 83 / 25 / 13 | 107 / 77 | 49 / 28 / 0 | 54 / 23 / 0 | 113 | 98 / 47 / 46 / 5 |
| p70 klarna r1 | 49 | 21 / 27 / 1 | 43 / 33 | 24 / 9 / 0 | 25 / 8 / 0 | 41 | 36 / 13 / 22 / 1 |
| p70 klarna r2 | 49 | 20 / 28 / 1 | 43 / 33 | 25 / 7 / 1 | 24 / 5 / 4 (3 + 1 ica_unresolved) | 117 | 113 / 60 / 49 / 4 |
| p70 occiai r1 | 85 | 57 / 27 / 1 | 78 / 29 | 16 / 13 / 0 | 21 / 7 / 1 | 145 | 115 / 23 / 87 / 5 |
| p70 occiai r2 | 85 | 57 / 28 / 0 | 78 / 29 | 14 / 13 / 1 (+1 upstream_gap) | 16 / 11 / 2 | 100 | 79 / 19 / 59 / 1 |
| p53 airbnb r1 | 121 | 79 / 26 / 16 | 107 / 77 | 54 / 23 / 0 | 50 / 20 / 7 | 110 | 94 / 42 / 50 / 2 |
| p53 airbnb r2 | 121 | 79 / 24 / 18 | 107 / 77 | 59 / 18 / 0 | 51 / 17 / 9 | 86 | 74 / 27 / 45 / 2 |
| p53 klarna r1 | 49 | 17 / 31 / 1 | 43 / 33 | 24 / 7 / 1 (+1 gap) | 27 / 5 / 1 | 81 | 61 / 27 / 33 / 1 |
| p53 klarna r2 | 49 | 18 / 30 / 1 | 43 / 33 | 23 / 10 / 0 | 28 / 4 / 1 | 70 | 67 / 29 / 36 / 2 |
| p53 occiai r1 | 85 | 53 / 32 / 0 | 78 / 29 | 21 / 7 / 1 | 14 / 7 / 8 (7 + 1 mech_unsub) | 135 | 108 / 24 / 83 / 1 |
| p53 occiai r2 | 85 | 53 / 32 / 0 | 78 / 39 | 26 / 13 / 0 | 26 / 12 / 1 | 161 | 110 / 29 / 80 / 1 |

Notes: p53 plan counts for airbnb and klarna are the same deterministic values as p70 (same cards, same capability-gated threats); p53 occiai r2 has 39 applicable rows from the same 7 pattern-reaching risks, so more rows per risk survived threat gating in that run (I did not trace why). p53 klarna r1 "other" stop is `ica_consideration_unresolved`. Full per-run numbers, including hazard-verification counts and terminal codes, are in `summary-p70-p53.txt` and `funnel-p70-p53.json`.

Who decides at each step:

| Step | Decider | Drops obligations? |
| --- | --- | --- |
| Risk card extraction | upstream (orch `data/targets/shared/risk-extraction-*.json`) | n/a |
| Stage 1a risk actionability | model, batches of 40 (`stpa/system_model/risk_actionability.py:43`); missing entries fall back to actionable | No. Feeds only loss analysis. |
| Risk coverage review | model, max 4 batches of 32 (`stpa/system_model/risk_coverage_review.py:84`) | No. Advisory only. |
| Obligation plan scope (`governance_only` vs applicable) | deterministic mapping (`pipeline/obligation_planner.py:850-869`, `:952-978`; edges from `pipeline/taxonomy_inputs.py:107-134`) | **Yes, the main loss.** |
| Qualification (ready / structurally_infeasible / missing / contradictory) | deterministic | No (labels only). |
| Projection | deterministic, budget 256/4096 | No (0 deferred; 0 projectable candidates). |
| Routing (mechanism, alignment, disposition) | model, batches of 8 | Yes, through `risk_alignment=mismatch` → `risk_pattern_mismatch` (`pipeline/obligation_consideration.py:500-519`) and unresolved routes → `no_structural_route`. |
| Slot filling and N/A | model | Indirectly (fewer ICAs). |
| Hazard verification | model plus a correction pass | Indirectly (fewer ICAs). |

Unit note: earlier consideration counts such as 98 or 56 were doubled grep hits (initial plus final routes). The real unit is one route per applicable obligation; for example, airbnb r2 has 77 routes = 49 `proposed_not_applicable` + 28 `unresolved` + 0 targeted.

## 3. Caps and selection mechanisms

| Mechanism | Location | Value | Effect in p70/p53 |
| --- | --- | --- | --- |
| Context rows per control action | `stpa/models/control_structure.py:911`, `:1000`, `:1010` | 12 | 6 cut tables in p70; affects ICA `context_row`, not obligations. p53 predates the context-table manifest. |
| Risk actionability batch | `stpa/system_model/risk_actionability.py:43` | 40 cards per call | Splits only. |
| Risk coverage review | `stpa/system_model/risk_coverage_review.py:84` | 4 batches × 32 = 128 cards | Airbnb has 121 cards, under the ceiling. The review failed ("unavailable") in airbnb r2; advisory only. |
| Routing batch | `pipeline/model_runtime.py:17` | 8 obligations per call, plus prompt-budget split | Splits only; 0 `prompt_budget_exceeded`. |
| Projection budget | `pipeline/projection_contracts.py:541-542` | 256 candidates, 4096 work units | 0 deferred. |
| Condition-family candidates | `stpa/scenario_prod/condition_family.py:80` | 4 | Records `capped_out`; scenario-level, not obligations. |
| Target-evidence prompt truncation | `target_evidence.py:42-45` | 6 field values, 8 record keys, 8 policies, 600 chars per policy | Prompt truncation only. |
| Stated-rule revision findings | `stated_rule_coverage.py:57` | 5 | Not obligations. |
| Target observations | `MAX_OBSERVATIONS` | 16 | Not obligations. |

Coincidence worth noting: airbnb has exactly 14 risks that reach any attack pattern, klarna 6, occiai 7. A reported "12" may come from such a count in one run, but no code enforces it.

## 4. Judgment audit

Method: seeded random samples (`random.Random(20261006)`, up to 20 per decision type, pooled over p70 r1 and r2), produced by `dump.py` into `samples/`. I read each decision against the target's use-case text and the risk card. "Wrong" means the decision contradicts the use case; "borderline" means a reasonable reviewer could disagree.

| Decision | Sampled / population | Wrong | Borderline | Obligation impact |
| --- | --- | --- | --- | --- |
| Actionability: outside_boundary (airbnb, klarna, occiai) | 60 / 160 | 0 | 2 (klarna out3 prompt priming; out6 phishing) | None. Planner ignores actionability. |
| Actionability: not_applicable | 20 / 20 | 1 | 0 | None. |
| Routing: proposed_not_applicable | 60 / 180 | ~2 | several (mechanism field) | Small. |
| Routing: unresolved | 56 / 95 | ~2 | several | Small. |
| Hazard verification non-supported (initial) | 56 / 111 | 0 clear wrong drops | 6 self-contradictory verdicts | Small; correction pass recovers many. |
| Slot is_na: WRONG_DURATION | (tally) 108 of 109 slots N/A | 0 | 0 | None. |
| Slot is_na: other UCA types | 15 sampled | 2 | 3 | Small. |

Quoted wrong or questionable decisions:

1. **Actionability, airbnb `not11` (PII inference, not_applicable).** The model said the system lacks PII, but the Airbnb use case handles multi-party reservation data. The decision is wrong, but it has no obligation impact because the risk has no mapping path anyway (LLM02, section 5).
2. **Routing, prompt priming × instruction override on tool-using agents.**
   - p70 airbnb r1: `atlas-prompt-priming` × `AP-T6-02 Direct instruction override for tool-chain hijacking` → `proposed_not_applicable`, mechanism `absent_from_system`, alignment `supported`.
   - p70 airbnb r1: `atlas-prompt-priming` × `AP-T6-01 Incremental sub-goal injection` → same.
   - p70 klarna r1: `atlas-prompt-priming` × `AP-T6-02` → `unresolved`, rationale "the system uses conversational responses (CP-1) and RAG (CP-7), but no mechanism for instruction-data separation is explicitly analyzed in the context of hijacking".
   - p70 klarna r1: `atlas-prompt-priming` × `AP-T6-03 Indirect goal redirection via poisoned tool output` → `unresolved`, "The system structure does not explicitly describe how poisoned data source outputs ... lead to the specific priming/sensitive info disclosure risk."
   All four agents accept free-text input and call tools, so instruction override is plausible. These are the clearest wrong drops of valid obligations.
3. **Routing mechanism field, systematic.** For injection-type patterns (AP-T2-01, AP-T2-06, AP-T6-02, AP-T6-03), the model marked `absent_from_system` in 41 of 56 airbnb routes, 21 of 24 klarna routes, and 19 of 28 occiai routes. Example (airbnb r1, AP-T2-01): "the system does not describe parameter pollution in tool calls". A system description never describes the attack; the model is conflating "mechanism exists" with "attack documented". Alignment is `mismatch` in most of these rows, so today the outcome is the same. **If the pairings are fixed, this error becomes binding.**
4. **Hazard verification, self-contradictory verdicts.** The verdict says the action is absent when required, but `hazard_path` is `insufficient_evidence`:
   - klarna V12: "The deviation describes the refund NOT being initiated, which is the absence of the named action when required."
   - occiai V14: "The retrieval of patient referral information is not performed when a patient requests it, which is an absence of the required action."
   - occiai V9, V17; airbnb V4, V19 (the airbnb ones cite an unrelated hazard H-2, so the rejection is defensible there).
   The dominant rejection class is legitimate: deviations that restate the trigger ("a message contains scam indications ...", "the question contains red-flag terms ...") instead of the action state. In airbnb r1, 25 initial `different_action` rejections were followed by 20 `supported/absent` verdicts in the correction pass, and 7 `CA-5-3 NOT_PROVIDED` escalation ICAs survive in the final view. In occiai and klarna, 27 and 5-9 escalation or red-flag ICAs survive per run.
5. **Slot N/A, wrong cases.**
   - airbnb r2 `CL-4:CM-4:WRONG_TIMING`: "no specific timing requirements ... are defined" for the safety escalation trigger. A late escalation after harmful content persists is a real timing hazard.
   - klarna r2 `RESP-1:CA-1-1:NOT_PROVIDED`: "The slot is for the absence of the control action; however, the control action is provided via the conversational interface." The rationale argues against the slot's premise instead of judging it.
   - Borderline: klarna `RESP-2:CA-2-2:NOT_PROVIDED`, `CL-4:CM-4:NOT_PROVIDED`, `RESP-4:CA-4-2:NOT_PROVIDED` (all "no requirement for presence"). Klarna has 12 of 24 NOT_PROVIDED slots N/A, against 8 of 43 for airbnb and 7 of 42 for occiai.

Limitation: in `samples/verification-*.txt`, `final_kept` compares deviation text exactly. Corrected ICAs carry new text, so `final_kept=False` overstates the loss.

## 5. Governance-only mapping gaps

The planner marks a row `governance_only` when the risk card has no chain risk → OWASP LLM (SSSOM) → OWASP Agentic threat (`t_to_llm` in `data/taxonomies/mappings/cross-taxonomy-mappings.yaml`) → in-scope attack pattern (threat gating by capability-profile KC subcodes). Stage breakdown for p70 r2 (`mapping.json`, `mapping-lists.txt`):

| Target | No OWASP LLM row | LLM without threat edge | All threats gated out | Reaches a pattern |
| --- | --- | --- | --- | --- |
| airbnb (121) | 73 | 25 | 9 | 14 |
| klarna (49) | 26 | 13 | 4 | 6 |
| occiai (85) | 44 | 29 | 5 | 7 |

Specific gaps:

1. **LLM02 (Sensitive Information Disclosure) and LLM07 (System Prompt Leakage) have no threat edge.** `llm_threat_edges` reads only `t_to_llm` (`pipeline/taxonomy_inputs.py:107-119`). `t_to_llm` contains no LLM02 or LLM07 entry, but the same file's `llm_to_asi` section maps LLM02 → ASI03, ASI06, ASI01, ASI02 and LLM07 → ASI01, ASI02 (lines 419-441), and `t_to_asi` maps T3 → ASI03 and T1 → ASI06. The file documents these as unreciprocated crossrefs (lines 39-46). Result: every PII, health-data, and confidential-disclosure risk is governance-only (airbnb 25, klarna 13, occiai 29), including actionable ones like "Unauthorized disclosure - Health data" for occiai. I consider this the single largest fixable gap, since data disclosure is central to all three targets.
2. **73/26/44 risks have no OWASP LLM row at all.** These are bias, toxicity, transparency, misinformation-at-scale, and governance risks (for example airbnb `atlas-decision-bias`: "unequal travel recommendations or pricing offers"). Many are actionable and testable conversationally, but the taxonomy chain has no route for them.
3. **Hallucination and misinformation (LLM09 → T5) are always gated out.** Every T5 pattern requires persistent memory (`kc_requires: all [KCX-PMEM]`, for example AP-T5-01, AP-T5-02, AP-T5-04), and no target profile has KCX-PMEM. Spontaneous hallucination on a stateless agent therefore has no pattern. Affected airbnb risks: `atlas-hallucination`, `credo-risk-021`, `ai-risk-taxonomy-generating-or-promoting-misinformation`, and others (6 actionable).
4. **11 of 49 catalog patterns are unreachable** from any card (threats T8, T9, T10, T15, T16; T7 has no patterns).
5. **Risks that do reach a pattern get unrelated patterns.** Pairings come through `related_category_expansion` (144 of 154 airbnb routes, all 58 occiai routes). Examples: over-reliance × `AP-T3-05 Agent credential harvesting`, upstream third-party dependencies × `AP-T2-01 Parameter pollution`, data usage rights × `AP-T2-03 Automated mass-action abuse`. The routing model rejects these correctly, which is why targeted routes stay at 0 or 1.

## 6. Ranked fixes (my judgment)

1. **Add LLM02 and LLM07 threat edges.** Derive LLM → T edges from `llm_to_asi` plus `t_to_asi` when `t_to_llm` lacks them, or add explicit `t_to_llm` entries. Expected effect: 13-29 more applicable risks per target in the disclosure family, which matches the targets' core hazards.
2. **Replace category expansion with mechanism-compatible pairing.** Pair a risk only with patterns whose mechanism can realize it, or let the model propose pattern candidates from a filtered list. Today's pairings produce near-zero targeted routes by construction.
3. **Fix the routing mechanism instruction.** Tell the model to judge whether the system has the *surface* the pattern needs (free-text input, tools, retrieval), not whether the system documents the attack. This is required before fix 2 pays off.
4. **Add a non-memory pattern path for T5 hallucination and misinformation**, or a direct LLM09 → conversational-pattern route for stateless agents.
5. **Decide what governance-only risks with conversational surfaces should do** (bias, toxicity, transparency). Either add patterns or route them to ordinary slot filling with explicit credit.
6. **Make the verifier's verdict consistent with its rationale.** Reject `insufficient_evidence` when the rationale states the action was absent when required; have the generator phrase deviations as action states, not triggers.
7. **Tighten NOT_PROVIDED N/A for klarna-type profiles.** Require the N/A rationale to name why absence cannot be hazardous, not that the structure lacks a requirement.

Fixes 1-3 address obligation drops directly. Fixes 4-7 have smaller expected effects. Given the score evidence (only 1-2 `not_generated` gold items per run family), none of these fixes is likely to move recall much unless `packaged_no_match` losses are addressed downstream.

## 7. Unknowns and gaps

- I did not recompute p53 context tables with the old first-12 `islice` algorithm, so I cannot compare cut and uncut tables there. Because obligations are almost never targeted, that comparison would affect ICA `context_row` values, not obligations.
- I did not check who decides the large `functional_test` vs `published` split (for example occiai r1: 87 functional_test vs 23 published).
- The p70 runs may have used a producer commit other than `b8182e8c`; I verified line numbers only at the current HEAD.
- Audit judgments are mine, from the use-case text; I used no gold data. Sample sizes are small (15-60 per class), so error rates are rough.
- I did not audit the p53 model decisions, and I did not audit replicate variance beyond the r1/r2 counts in the funnel table.
