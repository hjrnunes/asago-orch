# P1 review: producer Stage 1a loss analysis

Reviewed checkout: `asago-scenario-generator` at `04bdee66` (main checkout). In-flight branches checked: `w2/p-item4-c-orig`, `w2/p-gen`.
Scope: `stpa/system_model/{loss_analysis,loss_analysis_repair,loss_analysis_gates,risk_coverage_review,stated_rule_coverage,id_normalization,risk_actionability,rule_span_repair,reply_constraint_placement}.py`, `stpa/models/loss_analysis.py`, the Stage 1a prompts, and their tests. All paths below are relative to `src/asago_scenario_generator/` unless they start with `tests/` or `acceptance/`.

## 1. Bottom line

The slice can shed roughly 1,100 to 1,400 source and template lines and about 600 to 900 test lines. Most of the reduction leaves every recorded run byte-identical.

- The biggest single lever is the duplicate-reference repair (decision 47b, commit `32b7f1f2`, 2026-10-04). It has never fired: none of the 212 recorded `provider-calls.jsonl` files contain a reference-repair request, and none of the 280 `loss-analysis-repair.yaml` files record a duplicate-ID reference repair. The path costs about 500 source and template lines and about 420 test lines (P1-01).
- The second lever is structural. The targeted-repair engine works on canonical IDs, but providers now answer in local handles. `loss_analysis.py` therefore translates the provider wire into canonical form, repairs it, and then rebuilds a throwaway handle payload to re-validate the provider boundary. Running the repair engine on the provider wire removes about 250 lines (P1-02). This change is high risk because the repair engine is heavily used (826 `repair` and 235 `salvage` records).
- Risk accounting is implemented three times: the provider validator in `loss_analysis.py`, the disposition repair selector in `loss_analysis_repair.py`, and the gate in `loss_analysis_gates.py`. On the derived path the gate never fails: 798 of 798 recorded `loss-analysis-gates.yaml` files show `risk_accounting.passed: true`. The gate only matters for pinned graphs (P1-03).
- The same `rule_span` containment test appears in six places, and two near-identical quote normalizers live in two modules (P1-04, P1-05).
- `_merge_drafts` canonicalizes local IDs that only offline test callers supply; production drafts are already canonical when they reach the merge (P1-06).
- Shared infrastructure is used correctly: every Stage 1a model call goes through `infra/llm_helpers.call_with_policy`. The only infra duplication is two slice-local JSON decoders that disagree with each other (P1-10).
- `w2/p-item4-c-orig` is stale and safe to delete: `git cherry HEAD w2/p-item4-c-orig` marks both of its commits as already applied (they landed as `71ceaa85`). `w2/p-gen` is unmerged (4 commits, last 2026-10-07 08:16) and adds `system_model/constraint_judgment.py` (+411) plus +71 lines in `system_model/run.py`. Neither branch touches `loss_analysis_repair.py` or `loss_analysis.py`. Lanes that edit `run.py` Stage 1a sequencing must wait for `w2/p-gen` to land or be abandoned.

Evidence base: offline scans of `asago-orch/runs/` (803 run directories, 212 `provider-calls.jsonl` files, 280 `loss-analysis-repair.yaml` files, 798 `loss-analysis-gates.yaml` files). The producer coverage directory `/tmp/asago-refactor-review/coverage` does not exist, so claims that a path is unreached rest on recorded runs, caller searches, and `git log -S`, not on line coverage. The scratch scripts are `/tmp/asago-refactor-review/scratch/P1-loss-analysis/{tally.py,gates.py}`.

Recorded Stage 1a call counts by step: `risk_actionability` 623, `hazard_graph_revision` 410, `risk_coverage_review` 401, `risk_derivation` 208, `gap_analysis` 207, `stated_rule_extraction` 207, `stated_rule_mapping` 206, `stated_rule_mapping_after_revision` 108, `risk_derivation_repair` 84 (51 risk-accounting, 33 obligation-entry), `risk_actionability_retry` 63, `gap_analysis_repair` 8 (all obligation-entry). Reference repair: 0.

Repair records by kind (280 files, all schema v2): `repair` 826, `salvage` 235, `cleanup` 40, `truncated_disposition_recovery` 18, `rule_span_repaired` 13, `unsupported` 10.

## 2. Summary table

| ID | Finding | Src LOC | Test LOC | Replay | Risk | Lane |
| --- | --- | --- | --- | --- | --- | --- |
| P1-01 | Remove the never-fired duplicate-reference repair call; let the existing correction retry handle repeated IDs | about -420 src, -84 templates | about -420 | Safe for all recordings; changes the unobserved failure path | Medium | B |
| P1-02 | Run the targeted-repair engine on the provider wire; delete the handle-to-canonical round trip | about -250 | -100 to -200 (rewrites) | Must be proven by replaying the 92 recorded repair calls | High | D |
| P1-03 | Keep one risk-accounting function and call it from the validator, the repair selector, and the gate | about -100 | about -80 | Safe if messages stay identical | Medium | C |
| P1-04 | Use one `rule_span` containment predicate | about -20 | 0 | Safe | Low | A |
| P1-05 | Share one quote normalizer between `stated_rule_coverage` and `rule_span_repair` | about -40 | small | Changes edge cases unless parameterized | Low | A |
| P1-06 | Delete direct-caller ID canonicalization in `_merge_drafts` | about -155 | edits to 2 test files | Safe | Low | A |
| P1-07 | Delete the tautological revision-preservation check | about -45 | small | Safe (verify first) | Low | A |
| P1-08 | Collapse the "targeted repair unsupported" `StageError` builders | about -60 | 0 | Safe if messages stay identical | Low | B |
| P1-09 | Let `gate_pinned_loss_analysis` reuse `_raise_accounting_failure` | about -30 | 0 | Safe | Low | C |
| P1-10 | Decode repair input with one decoder (`infra/llm_helpers`) | about -25 | small | Changes edge cases (fenced JSON) | Low | B |
| P1-11 | Verify, then drop, the legacy `losses` key and `id` aliases on Stage 1a models | about -30 | about -40 | Safe for recordings; verify saved graphs | Low | A |

"Replay" means: a replay of a recorded run produces byte-identical provider requests and outputs after the change.

## 3. Findings

### P1-01 Duplicate-reference repair never fires

Evidence:

- `git log -S select_duplicate_reference_repairs` shows the path arrived in `32b7f1f2` (2026-10-04, decision 47b) with about 655 repair lines, two templates, and a 379-line test file that has since grown to 643 lines.
- The recorded repair calls split into risk-accounting and obligation-entry repairs only (`tally.py`): 51 + 33 for `risk_derivation_repair`, 8 for `gap_analysis_repair`. None uses `stage1a_reference_repair_system.j2`. All 212 recordings postdate the introduction (all are 2026-10).
- No `loss-analysis-repair.yaml` records a duplicate-ID reference repair; only legacy acceptance IR files mention it.

Code that goes with it:

- `stpa/system_model/loss_analysis_repair.py:232-260` (`RepairHazardReferences`, `RepairConstraintReferences`, `ReferenceRepairResponse`).
- `stpa/system_model/loss_analysis_repair.py:1352-1458` (`_REFERENCE_LIST_FIELDS`, `SelectedReferenceList`, `ReferenceRepairPlan`, `select_duplicate_reference_repairs`).
- `stpa/system_model/loss_analysis_repair.py:2631-2743` (`reference_repair_proposals`, `_index_returned_reference_lists`, `_check_reference_list`, `_check_added_references`, `merge_reference_repair`).
- `stpa/system_model/loss_analysis_repair.py:3043-3060` (`_reference_request`) and `:3229-3267` (`_selected_reference_views`).
- `stpa/system_model/loss_analysis.py:1969-2088` (duplicate branch of `_check_repair_graph`, `_duplicate_reference_plan`, `_passes_without_repeats`, `_reference_meanings`).
- `stpa/system_model/prompts/stage1a_reference_repair_system.j2` (46) and `stage1a_reference_repair_user.j2` (38).
- `tests/stpa/test_duplicate_loss_hazard_references.py:1-545` (`TestStage1aDuplicateRepair`, `TestStage1aDuplicateRepairLimits`, `TestReferenceRepairMerge`, `test_a_list_the_plan_selects_twice_is_recorded_once`). Keep `TestGraphRevisionDuplicates` (line 546 onward); it covers the revision path.

Proposal: when a draft repeats an ID inside `related_losses` or `related_hazards`, raise the ordinary validation error and let the existing `call_with_policy` correction retry resend the whole response. Do not dedupe in code: `_reference_meanings` exists because a repeated ID can stand for a different intended reference, and that choice belongs to the model. This change reverses part of decision 47b, so it needs an owner ruling before a lane starts.

### P1-02 The repair engine translates the provider wire twice

The repair engine predates local handles. To feed it, `loss_analysis.py` converts the provider response into canonical IDs and afterwards converts the repaired draft back into handles to re-validate it:

- Wire to canonical: `_prepare_current_provider_repair_input` (`stpa/system_model/loss_analysis.py:819`), `_handle_id_map` (877), `_decode_repair_content` (886), `_is_current_local_wire` (902), `_validate_provider_structure` (917), `_adapt_handle_rows` (949), `_adapt_disposition_loss_ids` (976).
- Canonical back to handles for boundary validation: `_Stage1aGapRepairDraft` and `_Stage1aRiskRepairDraft` (323-342), `_validate_repair_draft_provider_boundary` (447), `_local_handles` (515), `_mapped_references` (524), `_local_wire_losses` (528), `_repair_graph_draft` (2091), and `revalidate_provider_object` in `loss_analysis_repair.py`.

Proposal: let the repair engine select, request, and merge rows in handle space, then compile once through the ordinary compiler (`loss_analysis.py:589`). The adapter layer (about 250 lines) disappears. The risk is high: repair and salvage run in roughly a third of recorded runs (826 `repair`, 235 `salvage` records). Gate the lane on an offline replay of all 92 recorded repair calls that compares `loss-analysis-repair.yaml` and the final `loss-analysis.yaml` byte-for-byte.

### P1-03 Risk accounting is validated three times

- Provider validator: `_validate_risk_accounting`, `_disposition_entry_problems`, `_disposition_count_problems` (`stpa/system_model/loss_analysis.py:2501-2602`) plus `_disposition_loss_contradictions` (2472).
- Repair selection: `select_disposition_repairs` and its tally helpers (`stpa/system_model/loss_analysis_repair.py:1461-1528`) recompute missing, duplicate, and contradictory dispositions.
- Gate: `check_risk_accounting`, `_refs_with_disposition`, `_accounting_contradictions` (`stpa/system_model/loss_analysis_gates.py:340-409`).

The gate is weaker than the validator: a card cited by a loss but lacking a disposition passes the gate (`loss_analysis_gates.py:378-381`) but fails the validator (`loss_analysis.py:2592-2596`). A derived graph has always passed the validator before it reaches the gate, so the gate cannot fail on the derived path; the recordings confirm 798 of 798 passes. The gate still matters for pinned graphs (`stpa/system_model/run.py:625`) and as a re-check after graph revision.

Proposal: move one pure `risk_accounting_problems(losses, dispositions, supplied_ids)` into `stpa/models/loss_analysis.py`, return structured problems, and let each caller format its own message. Keep the gate call for pinned graphs and after revision. Decide explicitly whether the gate should adopt the stricter validator rule; that decision changes pinned-graph behavior, so keep it out of the replay-safe lane.

### P1-04 One `rule_span` containment predicate, six copies

`span_quotes_rule` (`stpa/system_model/rule_span_repair.py:95-97`) is documented as "the same verbatim test as `SecurityConstraint`", yet the test is re-typed at:

- `stpa/models/loss_analysis.py:333-335` (`_validate_obligation_spans`).
- `stpa/system_model/loss_analysis_repair.py:725-730` (`_rule_span_defect`, adds a non-blank check).
- `stpa/system_model/loss_analysis_repair.py:2350-2355` (adds a non-blank check).
- `stpa/system_model/loss_analysis_gates.py:863`.
- `stpa/system_model/semantic_review.py:424-428` (out of slice, same rule).

Proposal: define the predicate once in `stpa/models/loss_analysis.py` (models must not import `system_model`), re-export it from `rule_span_repair`, and keep the non-blank checks at their two callers. Replay-safe.

### P1-05 Two copies of the quote normalizer

`stpa/system_model/stated_rule_coverage.py:76-97,358-377` and `stpa/system_model/rule_span_repair.py:44-64,234-251` both define `_TYPOGRAPHIC` and an index-preserving `_normalize`. They differ in two ways: the stated-rule copy also ignores `*` and `` ` `` markup, and the rule-span copy maps eight more typographic code points. Proposal: put one `normalize_with_index(text, *, ignore_markup)` with the union table in a small shared module. Using the union table changes matching for the eight extra code points in stated-rule coverage, so mark that part behavior-changing or keep two tables behind one function.

### P1-06 `_merge_drafts` canonicalizes IDs that production never sends

`_merge_drafts` (`stpa/system_model/loss_analysis.py:2926`) first calls `_canonicalize_domain_graph` (2991), which, with `_canonical_id_map` (2966), `_canonical_ids_in` (3046), and `_renumbered_draft` (3058), allocates canonical IDs for "direct-caller local IDs (for example an offline fixture)" (docstring, 2932-2935). The only production caller (1340) passes drafts that `_run_stage1a_call` has already compiled to canonical IDs (allocation at 589). The test callers are `tests/stpa/test_stage1a_graph_delta.py:474,554` and `tests/stpa/test_sp1_loss_analysis_property.py:201,255,305,345`. Proposal: delete the four helpers (about 155 lines), assert canonical input in `_merge_drafts`, and give those tests canonical IDs. Replay-safe.

### P1-07 The revision-preservation check re-proves its own construction

`_verify_revision_preserves_prior` (`stpa/system_model/loss_analysis_gates.py:647-692`, called at 2505) checks that a revised draft keeps every prior loss byte-identical and every prior hazard and constraint ID. `_revision_patch_to_draft` (914) builds that draft by copying prior records ("Existing records omitted from the patch are copied byte-for-byte"), and the patch schema has no delete operation. No recorded gate artifact mentions a preservation failure. Before deleting, confirm that `_assemble_revision_hazards` cannot drop a hazard, then replace the check with one assertion or a property test. About 45 lines.

### P1-08 Repeated "targeted repair unsupported" message builders

`stpa/system_model/loss_analysis.py:1863-2020` and `2128-2162` contain seven near-identical `raise StageError(stage=STAGE, step=..., message=f"... first attempt failed: {error_msg}. {call.validation_feedback}")` blocks. One `_unsupported_repair_error(call, reason, error_msg)` helper removes about 60 lines. Keep the exact message text so `stage.json` errors stay byte-identical.

### P1-09 Pinned gating duplicates the accounting failure path

`gate_pinned_loss_analysis` (`stpa/system_model/loss_analysis_gates.py:2312-2380`) rebuilds the accounting failure artifact and error that `_raise_accounting_failure` (1921-1955) already builds. Calling the shared helper removes about 30 lines. Replay-safe.

### P1-10 Two decoders for the same response body

`_decode_repair_content` (`stpa/system_model/loss_analysis.py:886-899`) decodes with strict `json.loads`, while `_salvage_first_response` (`stpa/system_model/loss_analysis_repair.py:1744-1763`) decodes the same `first_result.content` with the lenient `infra/llm_helpers._decode_json_text`. A fenced or lightly malformed body is therefore "not current local wire" to one function and salvageable to the other. Proposal: decode once with `infra/llm_helpers.decode_content` and pass the dictionary to both. Recordings show 3 `unsupported` records caused by JSON decode failures; replaying those three decides whether the change is replay-safe.

### P1-11 Legacy input shapes on Stage 1a models

`LossAnalysisDraft.split_generic_losses_by_explicit_provenance` (`stpa/models/loss_analysis.py:386-406`) accepts a generic `losses` list, and `Loss`, `Hazard`, and `SecurityConstraint` accept `id` through `AliasChoices` (199, 217, 245). The provider wire models use handles and named collections, and no fixture in `src/`, `tests/`, `acceptance/`, or `features/` uses a bare `id: L…`/`H…`/`SC…`. Only `tests/stpa/test_loss_analysis.py:226,237` and `tests/stpa/test_stage1a_graph_delta.py:185` exercise the `losses` key. Before removing, load every saved `loss-analysis*.yaml` under `asago-orch/runs/` and `data/` with the aliases disabled. If all load, remove the hooks (about 30 lines) and those tests.

## 4. Suggested lanes

| Lane | Findings | Order and conditions |
| --- | --- | --- |
| A: replay-safe deletions | P1-04, P1-05 (two tables), P1-06, P1-07, P1-11 | Any time; no overlap with in-flight branches. |
| B: repair-path cleanup | P1-01, P1-08, P1-10 | P1-01 needs an owner ruling that reverses decision 47b. Land before lane D. |
| C: accounting consolidation | P1-03, P1-09 | After lane A. Does not edit `run.py`. |
| D: repair engine on provider wire | P1-02 | Last; gate on the 92-call replay. |

## 5. Checked and rejected

- Salvage, disposition repair, obligation-entry repair, truncated-disposition recovery, and `rule_span` repair: all fire in recordings (235, 429 missing plus 146 duplicate dispositions, 33 + 8 calls, 18, 13). Keep them.
- Regex hazard diagnostics (`_COMPONENT_FAILURE_RE` and neighbors, `stpa/system_model/loss_analysis.py:1020-1188`): keyword-based, but advisory except `hazard_not_system_state`. Replacing them would add keyword judgment, not remove it; no change proposed.
- Subject-phrase extraction (`extract_subject_phrases`, `stpa/system_model/loss_analysis_gates.py:128-262`): advisory, but its output is persisted in `loss-analysis-gates.yaml` (`advisory_checks`, `hazard_graph_density.subject_checks`). Removing it changes a reviewer-facing artifact; out of scope for a refactor.
- Vulture hits in the slice: `_record_omitted_channels` (`loss_analysis_repair.py:194`) is a pydantic wrap validator whose result is read at 2315 and 2372; the `validate_*` methods and `model_config` hits are pydantic hooks; the `risk_coverage_review.py` and `stated_rule_coverage.py` "unused variables" are artifact fields. All false positives.
- `id_normalization.py`: serves the Stage 2 control structure and the critic only; no overlap with Stage 1a.
- `risk_actionability.py`, `risk_coverage_review.py`, `reply_constraint_placement.py`: each uses `call_with_policy` (or makes no call) and has no duplicate of Stage 1a validation. No finding.
- Prompt-level prevention of the repaired failure modes: missing and duplicate dispositions (575 records) and `rule_span` drift recur under the current prompts and guided schemas, so the repairs are not redundant with prompt or schema guarantees.

## 6. Out-of-slice observations

- `stpa/system_model/semantic_review.py:424-428` re-implements the `rule_span` predicate (fold into P1-04).
- `stpa/scenario_prod/stage5/validate.py:108` has its own whitespace and case normalizer; check it against P1-05 when the shared helper exists.
- `w2/p-item4-c-orig` can be deleted: its two commits are patch-equivalent to `71ceaa85` on `main`.
