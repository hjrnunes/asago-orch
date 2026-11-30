# Refactoring and simplification review: synthesis

Scope: read-only review of the producer (`asago-scenario-generator`, HEAD `04bdee66`) and the consumer (`asago-artifact-generator`, HEAD `8dd52f6`). The goal is better code quality and fewer lines of code. Twelve parallel reviews wrote the reports listed in section 10. No repository file changed. All line counts are estimates unless marked measured. Every line reference points at those commits.

Revised later on 2026-10-08, in three ways:

- **Stage 5 is now measured.** Six complete `w3b1` generate recordings, made at `04bdee66`, replay byte-identical and now cover Stage 5 and later. Every coverage-based claim behind a deletion still holds (section 9).
- **Producer main has moved.** It is now at `8e108133`, 33 commits past the review. That changes prerequisite 1, the branch table, and D4 (sections 3 and 4).
- **The X1 report is rewritten** with the complete coverage map.

## 1. Bottom line

You can remove about 7,400–9,400 producer source lines (8–10% of 92.4k) and 1,100–1,450 consumer source lines (6–7.5% of 19.2k). About 4,000 producer lines and 900 consumer lines need no owner decision and leave every recorded run byte-identical.

Test-side code can shrink by about 19–23k lines if the Gherkin acceptance layer stays. It can shrink by about 48–52k lines if you retire that layer, which line coverage shows adds only 13–57 source statements that the unit suite does not already run.

| Area | Current lines (measured) | Estimated cut | Needs a decision |
| --- | --- | --- | --- |
| Producer source | 92,417 | 7,400–9,400 | about half |
| Consumer source | 19,235 | 1,100–1,450 | about 15% |
| Producer tests, acceptance, features | 162,108 | 19–23k (option B) or 48–52k (option A) | option A is a process decision |
| Consumer tests | 20,897 | 400–750 | small |

The code is not complex: no function in either repo exceeds radon grade B, and textual duplication is 0.2%. Every producer module except `replay_gate.py` is reachable from production. The lines come from five patterns instead:

1. **The same invariant checked at several layers.** Risk accounting is checked three times, `rule_span` containment six times, ICA identity four times. Stage 7 re-runs Stage 5 checks, compile re-runs validate, and the consumer hand-validates fields that the mirrored handoff schema validates again.
2. **Validation ordering that forces hand-written checks.** ID-format validators reject IDs before normalization can repair them, so Stage 2 and the critic bypass pydantic and re-implement shape checks by hand (P2-06, 600–800 lines).
3. **Indirection that production does not use.** Five re-export hubs (one exports 190 names to 2 production importers), three compatibility façades, and 19 `Protocol` classes that no type checker enforces.
4. **Paths that never run.** Compatibility branches for wire forms that no recording contains, a strict-schema transform no profile enables, a repair that never fired in 280 repair records, fallback tiers no run reached, and test-only features.
5. **Outputs nobody reads.** `eval-scorecard.yaml`, `coverage-gaps.json`, and the envelope `consumer_hints`/`system_context` enrichment are written on every run and read by no code in any repo.

## 2. Bugs found

| ID | Repo | Bug | Status |
| --- | --- | --- | --- |
| P4-03 | Producer | Stage 5 renders `compatible_mechanisms` to the model, but the provider factor wire has no `mechanism` field. `compile.py:312` falls back to `CausalMechanism.none` for every factor, so `_validate_factor_mechanisms` (`stage5/validate.py:1002`) never sees a real value. 0 of 18,734 recorded Stage 5 calls contain `mechanism`. | Verified by hand: `_ContextSemanticFactorWireBase` fields are `evidence`, `source_handle`; `stage5/schema.py` never mentions `mechanism`. Confirmed by coverage: the validator runs on every response, but its mismatch branch (`validate.py:1017-1018`) runs only in tests. Still present at `8e108133`: the prompt view and template still render `compatible_mechanisms`. Fixing either side changes prompts or schema. |
| P6-03 | Producer | `asago-target-scan --timeout` is stored in `_timeout` (`target_discovery/transport.py:43`) and never read. | Verified by hand: the only occurrence. |
| P8-03 | Producer | 10 acceptance scenarios pass without asserting anything, because every `Then` step resolves to the no-op table (for example SP2-SLOT-08, ParallelSP1-05). | Reported by P8. |
| C2-08 | Consumer | The setup-recipe check is wrapped once per step, so its error text always names `setup_recipe[0]` (`checks.py:1429-1447,2315-2375`). | Reported by C2; never runs in recordings. |
| X2-08 | Orch | The discover model client (`qualification/model_runtime.py`) makes no transport retry, unlike the producer and consumer rule of one recorded retry. | Observation; decide whether discover should match. |

Stale documentation: the lazy-import comment at `stpa/models/scenario_spec.py:286-297` names a cycle that no longer exists (P7), and `docs/development/swarmforge.md:67-69` describes unit tests that read `build/acceptance/`, which none do (P8).

## 3. Prerequisites

1. **Record a full producer replay baseline at the commit the lanes start from.**
   - **`04bdee66` has one.** Six `w3b1` generate stages were recorded at `04bdee66` by `phase1/w3/base1-live/`: airbnb, klarna and occiai, two runs each, with 1,873 provider calls, 497 of them Stage 5. All six replay byte-identical, so `04bdee66` has a complete gate through Stage 5, handoff, and presentation.
   - **Main does not.** At main `8e108133` the same recordings fail. Stage 1b now votes KC sub-codes over 18 draws, and the Stage 1a gap-analysis request differs.
   - **Before any producer lane starts,** record a new full generate baseline at the lane's base commit and replay it before and after the change.
   - **The consumer is unaffected;** its gate (item 3) is unchanged.
2. **Settle the in-flight producer branches.** Land or drop them before the lanes that collide with them (state rechecked against `8e108133`):

   | Branch | State | Collides with |
   | --- | --- | --- |
   | `w2/p-item4-c-orig`, `w3/ab-b` | Already applied (`git cherry` shows no unapplied commit); delete | — |
   | `w3/int-35`, `w3/int-36` | Integration branches already on main | — |
   | `w2/p-gen` | 4 unmerged commits, 201 behind | `system_model/run.py`, `synthesis*` lanes (P2-11, P5 lane A) |
   | `w2/p-tax-d2` | 1 commit, 180 behind | `ica_verification.py`, `pipeline/obligation_consideration.py` (P3 lane E, P5 lane B) |
   | `w3/tree-exp` | 1 commit, 165 behind | `synthesis_defaults/types.py`, `cli/synthesis.py`, `scenario_prod/run.py`, `presentation.py` (P5 lane A, P4 lanes C and D, P7-12) |
   | `w3/int-32`, `w3/p-order` | The removals landed as `061a2cba`; 5 commits each remain (the held order-rule text) | `stage5/prompt_view.py`, `scenario_spec.py`, Stage 5 prompts (P4 lane B, P7) |
   | `w2/x-cond-c` | 1 commit, 182 behind | Stage 5 prompts, one test (P4 lane B) |
   | `w3/s1a-iso-R-all`, `-R-cov`, `-R-V4`, `-R-O3` | New: Stage 1a measurement arms, 1 to 3 commits each, 33 behind | `loss_analysis*.py`, `stated_rule_coverage.py`, `models/loss_analysis.py`, Stage 1a prompts (r-p-stage1a, r-p-accounting, r-p-repair-wire) |

   Main itself changed 23 source files after the review. The lanes p-kc, p-s1a-ref, p-route, and t-phrase-p merged, along with the p-order removals. Lanes that touch those files must recheck their line references before they start:
   - r-p-stage1a and D4: `loss_analysis.py`, `loss_analysis_repair.py`, and the reference-repair templates.
   - r-p-synth: `synthesis*.py`.
   - r-p-oblig: `ica_verification.py`, `prompts.py`, and `provider.py`, plus the new `hazard_offer.py`.
   - r-p-models: `scenario_spec.py`.
   - r-p-stage5: `prompt_view.py`.
   - P2-14: `system_model/profile.py`.

3. **Keep the consumer replay corpus.** The six C6 author stages replay with 203 of 219 items identical (the other 16 hit recorded unavailable responses). They are the consumer gate for every C lane.

## 4. Decisions for you

| ID | Decision | Lines at stake | Source |
| --- | --- | --- | --- |
| D1 | Retire the acceptance layer (option A) or keep Gherkin as the SwarmForge specification (option B). `swarmforge.md:40-53` makes `features/` the pipeline's spec; mutation testing has not proven assertion-level equivalence. | about 42k test lines (A) vs 11.5k (B) | P8-01 |
| D2 | Remove the unread outputs `eval-scorecard.yaml`, `coverage-gaps.json`, and envelope `consumer_hints`/`system_context`. The enrichment uses keyword matching, which the producer guide forbids for semantic choices. Confirm nobody reads them by hand; needs re-recording. | about 900 src, 2,900 test | P4-07, P4-08 = P7-05 |
| D3 | Fix the Stage 5 `mechanism` mismatch: add the field to the response schema, or drop mechanisms from the prompt view and delete the dead validator. | 60–90 src if removed | P4-03 |
| D4 | Remove the duplicate-reference repair (decision 47b); let the existing correction retry handle repeated IDs. **Changed on main:** lane p-s1a-ref (`4005ed54`) renamed `select_duplicate_reference_repairs` to `select_reference_repairs` and extended the same repair to unknown references, dropping references a failed correction leaves unresolved. The duplicate half still never ran in production in the six new recordings, but the path now also serves a behavior you just chose. Re-scope P1-01 against main before deciding; only the duplicate-specific part may go. | was about 500 src and templates, 420 test; smaller now, re-estimate | P1-01 |
| D5 | Remove the OpenAI strict-schema transform (documented, never enabled). | about 340 src, 425 test | P6-04 |
| D6 | Remove discovery active-inspection mode and its unused CLI options; wire or remove `--timeout`. | 250–300 src, 250 test | P6-03 |
| D7 | Delete `calls_html.py` or move it and `replay_gate.py` to `scripts/`, as the consumer did with its gate. | 383 src, 1,700 test (if deleted) | P2-01, X2-05 |
| D8 | Delete the Stage 2 fallback assembly tiers that no recorded run reached. | about 280 src, 1,760 test | P2-08 |
| D9 | Consumer: keep or drop the cross-run spend guard flags, the retired-detector shim, the reviewer stage-check summary that always reads "passed", and the transport type checks the profile loader already makes. | 20–60 src, up to 300 test | C2-10, C2-14, C1-13, C1-12 |
| D10 | Retire v3. The producer emits only v4, but some orch runs still reuse pre-v4 generate stages and `runs/replay-baselines` is v3. Stop reusing pre-v4 stages and re-record the baselines on v4; that unlocks the consumer's v3 input and package-v3 writer. | consumer v3 paths; producer V1–V3 chain is removable now (P4-01) | C2, P4-01 |
| D11 | Smaller semantic choices: the solution-neutrality keyword scan (P2-15), threat-gating order (P7-07), unused condition kinds and the LAAF axis (P7-08), legacy routing branches (P3-13), manifest digest keys (P5-10). | about 600 src | as listed |

## 5. Ranked opportunities

Ranked by lines removed per unit of risk. Overlapping findings are merged; the IDs point to the detailed reports.

| Rank | Opportunity | IDs | Src cut | Test cut | Risk | Replay-safe |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Retire the acceptance layer | P8-01 | — | about 42k | High (process) | Yes |
| 2 | Test-layer cleanups that hold under either option (no-op steps, duplicated builders, Call 3 file merge, single-test classes) | P8-03, P8-08–10 | — | about 2.3k | Low | Yes |
| 3 | Empty five re-export hubs and delete three façades | P7-01–04, P2-05, P6-02, X2-01, X2-02, C1-02 | P about 1,150, C about 145 | import edits | Low | Yes (experiment: all 195 modules import, suite passes) |
| 4 | Remove unread outputs | D2 | about 900 | about 2,900 | Medium | No (output files) |
| 5 | Defer ID-format validation through a validation context; delete hand validators and `unvalidated_decode.py` | P2-06, P2-07 | 700–900 | 300–500 | Medium | No (correction text) |
| 6 | If Gherkin stays: retire 20 features already mirrored by unit tests, one-line signatures, merge duplicate handlers, slim the infrastructure | P8-02, P8-04–07 | — | about 9.2k | Low–medium | Yes |
| 7 | Delete the 19 unenforced `Protocol` classes and unused ports | P5-01, P5-02 | about 380 | small | Low | Yes |
| 8 | Delete dead Stage 5 compatibility paths; build the condition universe once; collapse `_Stage5Plan` | P4-02, P4-04, P4-05, P4-09 | 360–520 | 150–250 | Low | Yes (needs prerequisite 1) |
| 9 | Remove `calls_html.py`, the Stage 2 fallback tiers, and the duplicate-reference repair | D7, D8, D4 | about 660, plus D4 after re-scoping (was about 500) | about 3,460, plus D4 | Medium | Yes for recordings |
| 10 | Flatten the handoff V1→V4 model chain; validate frozen kits by schema | P4-01 | 250–350 | 600–1,000 | Medium | Yes if V4 schema and digests stay byte-identical |
| 11 | Projection and planner: drop unread `ProjectedCandidate` fields, merge planner input models, one context object, one canonical-JSON helper | P5-05–07, P5-09, P7-06, X2-06 | 470–620 | 450–650 | Low–medium | Yes (digest-equality test first) |
| 12 | Target realization: generic `Systemic*` projection, build the union once, delete the rematch fallback | P6-01, P6-06, P6-07 | 520–710 | 250–650 | Medium | Partly (P6-07 may change `effective_view`) |
| 13 | Consumer handoff validation: let the mirrored schema check fields; keep the 9 hand-only rules, ownership, and shape | X2-03 (replaces C2-05) | 180–240 | about 50 | Medium | Yes for valid inputs; error text changes |
| 14 | Consumer authoring: drop the unrendered packet payload, merge the orchestrator's parallel decode paths, dead policy options, test-only correction inputs | C1-01, C1-03, C1-05, C1-09 | about 310 | about 105 | Low–medium | Yes |
| 15 | Consumer checks and bindings: one binding validator, one closed-object field helper, de-duplicated repair builders, test-only features | C2-01–04, C2-06, C2-07 | 450–610 | about 190 | Low–medium | Yes if text and order stay identical |
| 16 | Obligation-aware STPA: one slot-path resolver, one index, shared batcher with the pipeline | P3-03, P3-04, P3-09, P5-13 | about 290 | small | Medium | Yes if outputs identical |
| 17 | Stage 1a: one risk-accounting function, one `rule_span` predicate, drop test-only canonicalization | P1-03, P1-04, P1-06, P1-07, P1-09 | about 350 | about 80 | Low–medium | Yes |
| 18 | Run the Stage 1a repair engine on the provider wire (last; replay the 92 recorded repair calls) | P1-02 | about 250 | 100–200 | High | Must be proven |

## 6. Suggested lanes

Each lane is one mergeable batch. Gate each with the owning repository's `./scripts/quality.sh`, its tests, and its replay gate; mirror any contract change byte-identically and pass `uv run asago-orch doctor`.

### Wave R1: mechanical, replay-safe, no decision

| Lane | Repo | Findings | Est. src cut | Waits for |
| --- | --- | --- | --- | --- |
| r-hubs | P, C | P7-01–04, P2-05, X2-01 (`pipeline`, `infra`), X2-02, C1-02 | about 1,300 | nothing; run first, it touches imports everywhere |
| r-p-infra | P | P2-02–04, P2-13, P2-14, P6-08, X2-06 atomic writes | about 250 | r-hubs |
| r-p-stage1a | P | P1-04, P1-06–09, P1-11 | about 340 | r-hubs |
| r-p-stage2 | P | P2-09, P2-10, P2-12 | about 145 | r-hubs |
| r-p-oblig | P | P3-01, P3-02, P3-04, P3-06–08, P3-11, P3-12, P3-15 | about 255 | `w2/p-tax-d2` for `ica_verification.py` |
| r-p-synth | P | P5-01–04, P5-08 | about 455 | `w2/p-gen`, `w3/tree-exp` |
| r-p-projection | P | P5-05 + P7-06, P5-06, P5-07, P5-09, P5-11, P5-12, P5-14 | 560–680 | `w2/p-tax-d2`; digest-equality test first |
| r-p-realization | P | P6-01, P6-06, P6-09 | 310–420 | r-hubs |
| r-p-models | P | P7-09, P7-11, P7-12 | 110–130 | `w3/int-32` for `scenario_spec.py`; `w3/tree-exp` for P7-12 |
| r-p-stage5 | P | P4-02, P4-04, P4-05, P4-09 | 360–520 | prerequisite 1; `w3/int-32`, `w3/p-order`, `w3/ab-b` |
| r-c-authoring | C | C1-01, C1-03, C1-05–11, C1-14, C1-15 | about 400 | r-hubs |
| r-c-checks | C | C2-01, C2-02, C2-04, C2-06–09, C2-11–13 | 450–650 | r-hubs; C2-01 before C2-07 (both edit `checks.py`) |
| r-t-producer | P | P8-03, P8-08–10 | about 2.3k test | nothing |

### Wave R2: structural, medium or high risk

Run after R1 lands, one lane per area, each re-baselined on the replay gate:

- **r-p-ids:** P2-06, P2-07 (deferred ID validation; re-record correction prompts).
- **r-p-accounting:** P1-03, P1-05, P1-10.
- **r-p-routing:** P3-03, P3-09 with P5-13, then P3-05, P3-10, P3-14 if schema names hold.
- **r-p-union:** P6-07, then P6-05.
- **r-p-stage7:** P4-06, then P4-01 (handoff chain), then P4-10 later.
- **r-c-input:** X2-03, X2-04 (ownership vocabulary as kit data, producer authority first), X2-07 (orch-owned `runtime-context.json` kit).
- **r-c-journal:** C1-04, last in the consumer.
- **r-p-repair-wire:** P1-02, last in the producer.

### Wave R3: decision-gated

D1 to D11 in section 4. Each becomes its own lane once decided. D1 option A replaces P8-02 and P8-04–07, and absorbs the acceptance share of every slice's test cut.

## 7. Checked and rejected

The reviewers checked these and recommend keeping them:

- **No second LLM loop exists.** Every producer model call goes through `call_with_policy` (28 call sites, 15 modules). Only `stpa/target_realization/provider.py` adds an outer correction loop.
- **Deliberate parallels stay separate.** The two condition evaluators (`condition_check.py`, `tool_call_binding.py`) follow different rules on purpose. `calls.jsonl` and `provider-calls.jsonl` are two levels, not two formats. The critic and Stage 2 Call 3 review do different jobs. The two replay gates replay different recordings.
- **No shared cross-repo package.** Producer, consumer, and orch already share contract data with test vectors; a shared Python package costs more than it saves for every pair examined (X2).
- **Live repair paths stay.** Every repair kind that actually fires (826 `repair`, 235 `salvage` records), the target-derived ICA and extension paths, and `context_coverage.py` are live.
- **Options orch never passes stay.** `--loss-analysis`, `--replay-*`, `--live-stage`, `--max-live-requests`, and `--max-workers` serve the replay gate and documented live controls.
- **Vulture's unused-method hits are mostly false positives.** They are pydantic validators, typer commands, journal dispatch handlers, and Protocol members.
- **Moving local imports to the top of `synthesis.py` saves nothing.** They defer `openai` and `httpx`; no cycle hides there.

## 8. Method

- **Baseline:** vulture, radon, xenon, and pylint `symilar` over both repos (`/tmp/asago-refactor-review/`).
- **Slice reviews:** eight producer slices (P1–P8) and two consumer slices (C1, C2), each by one reviewer with file-and-line evidence, LOC estimates, risk, and a replay-safety label.
- **Production coverage (X1):** offline replays of recorded orch runs under coverage, through each repo's own replay gate with sockets refused and no fill flags. Consumer: six C6 author stages, 890 recorded calls. Producer: six complete `w3b1` generate runs at `04bdee66` (all stages), one failed `w3b1` run, and four C6 runs (through target realization). Unit and acceptance suites ran under coverage too.
- **Cross-repo review (X2):** paired implementations, contract seams, and a static import-reachability graph from every entry point.
- **Recorded-run evidence:** reviewers scanned `asago-orch/runs/` offline (for example 212 `provider-calls.jsonl` files and 798 gate records for Stage 1a, 18,734 Stage 5 calls, 645 `target-realization.yaml` files, 579 author `stage.json` files).
- **Hand checks in this synthesis:** the two hub importers in `src`, the 19 `Protocol` classes with no type checker in the gates, the unread discovery `_timeout`, the Stage 5 `mechanism` wire gap, and four "test-only" claims against the coverage tables (`collect_plan_findings`, `snapshot_input`, `render_calls_html`, the `owner_scope` early return).

No live model call or target contact was made. The `w3b1` live runs belong to the separate `phase1/w3/base1-live/` harness; this review only replayed them offline.

## 9. Caveats

- Line counts are estimates from reviewers; ranges overlap where findings share files. Totals in section 1 subtract the known overlaps (hubs, enrichment, canonical JSON, the routing batcher, handoff validation). They still include about 500 producer lines for D4, which the main-branch change in section 4 makes smaller.
- **Producer coverage is now complete except for `target_discovery/`,** which runs only in orch's discover stage and has no offline replay. "Unmeasured" there does not mean unused.
  - **Totals:** 79.2% of producer statements ran in production, and 83.0% of the measured modules' statements.
  - **Stage 5 and later:** 87.0% of statements ran in production. Only 290 lines in 27 whole functions never ran there.
- **The first coverage map understated the repair paths.** The new recordings ran 165 functions (3,181 lines) that the C6 recordings had not. Most are Stage 1a salvage and obligation repair, obligation-aware revision, and the target-derived ICA projection.
  - **No deletion claim changed.** None of those functions is proposed for deletion.
  - **Rechecked claims:** P1-01, P2-01, P2-08, P3-02, P3-06, P3-07, P4-02, P4-03, P5-02, P6-04, and P6-06 still hold against the full data. P1-01 holds only at `04bdee66`; see D4.
  - **Partial coverage already shifted the picture,** so treat "never ran in production" as a reason to ask the owner, not as proof.
- Code unexecuted in recordings may still be a needed error path. The recordings cover three targets, one model profile, and the options orch passes.
- Test-side totals mix unit tests, features, and acceptance handlers; option A absorbs part of the slice-linked test cuts, so the option A total is approximate.

## 10. Reports

| Report | Scope | Src cut | Test cut |
| --- | --- | --- | --- |
| `P1-loss-analysis.md` | Stage 1a loss analysis | 1,100–1,400 | 600–900 |
| `P2-system-model-infra.md` | Stage 2, critic, SP1 run, LLM infrastructure | 1,500–1,900 | 2,500–4,000 |
| `P3-obligation-aware.md` | Obligation-aware STPA, threat enumeration | about 585 | about 40 |
| `P4-scenario-prod.md` | Scenario production, Stage 5, condition language | 900–1,300 | 2,500–4,500 |
| `P5-pipeline.md` | Synthesis, projection, obligation planning | 950–1,200 | 500–750 |
| `P6-target-realization.md` | Target realization, discovery, root utilities | 1,000–1,400 | 900–1,500 |
| `P7-models-data.md` | Models, data, CLI, report | about 2,000 | about 2,200 |
| `P8-producer-tests.md` | Acceptance layer and test volume | — | 11.5k (B) or 44k (A) |
| `C1-consumer-authoring.md` | Consumer authoring flow | 560–700 | 150–250 |
| `C2-consumer-checks.md` | Consumer checks, bindings, inputs, packages | 300–500 | about 190 |
| `X1-coverage.md` | Production-coverage map (tables in `/tmp/asago-refactor-review/coverage/`) | — | — |
| `X2-cross-repo.md` | Cross-repo parallels and reachability | P about 1,160, C 460–520 | about 50 |

Per-report totals overlap; section 1 gives the deduplicated totals.
