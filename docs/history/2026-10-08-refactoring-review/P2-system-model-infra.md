# P2 review: producer system model (Stage 2, critic, SP1 run) and LLM infrastructure

Reviewed checkout: `asago-scenario-generator` at `04bdee66` (main checkout). In-flight branch checked: `w2/p-gen`.
Scope: `stpa/system_model/{control_structure,critic,run,target_evidence,semantic_review,profile,heuristics,__init__,_constants}.py`, `stpa/models/control_structure.py`, `stpa/infra/*`, and their tests. All paths below are relative to `src/asago_scenario_generator/` unless they start with `tests/`, `features/`, or `acceptance/`.

## 1. Bottom line

The slice can shed roughly 1,500 to 1,900 source lines and 2,500 to 4,000 test, feature, and acceptance lines without changing what a successful production run produces.

- The LLM call path is already uniform. Every producer stage that calls a model goes through `infra/llm_helpers.call_with_policy` (26 `CorrectionPolicy(...)` configurations across 15 modules). No stage calls `LLMClient.complete` directly. The direct `decode_content` and `parse_llm_result` calls that remain sit inside `result_parser` hooks of `call_with_policy`, not in separate loops. The only stage with its own outer correction loop is `stpa/target_realization/provider.py` (out of slice).
- The largest reduction comes from one root cause in Stage 2 and the critic. Domain ID-format validators reject malformed IDs before ID normalization can repair them. Three call sites therefore bypass pydantic (`allow_unvalidated=True` or a stage-local parser) and re-implement shape checks by hand: about 1,000 lines in total (P2-06).
- `calls_html.py` is developer tooling with no production reader. It carries about 1,700 lines of tests, features, and acceptance steps (P2-01).
- `prompt_preflight.py` is production code (budget preflight for every configured call and the full contract audit for the obligation provider). Keep it; only its compatibility aliases go (P2-14).
- `call_log` (`calls.jsonl`) and `provider_record` (`provider-calls.jsonl`) are two levels, not two formats for one concept: stage-level sanitized evidence versus transport-level replay records. Keep both; share their duplicated helpers (P2-04).
- The critic and Stage 2 Call 3 semantic review are distinct mechanisms, not duplicates (section 5).
- `w2/p-gen` is stale and unmerged (168 commits behind, last commit 2026-10-07). It adds `system_model/constraint_judgment.py`, which already uses `call_with_policy`, and it edits `system_model/run.py` (`run_sp1`, `SP1RunResult`, `_write_manifest`). Findings that touch `run.py` wait for that branch to land or be abandoned.

Evidence base: offline scans of recorded orch runs under `asago-orch/runs/*/stages/generate/output/`: 722 `calls.jsonl` files and 55,584 `provider-calls.jsonl` records. The producer production coverage directory (`/tmp/asago-refactor-review/coverage/data/producer-prod/`) is empty, so dead-path claims rest on recorded runs and caller surveys, not line coverage.

## 2. Summary table

| ID | Finding | Src LOC | Test LOC | Replay | Risk | Lane |
| --- | --- | --- | --- | --- | --- | --- |
| P2-01 | Remove `calls_html.py` (or move it to `scripts/`) | -383 | about -1,700 | Safe | Low | A |
| P2-02 | Remove the `allow_unvalidated` TypeError compatibility fallback | about -35 | about -30 | Safe | Low | A |
| P2-03 | Remove the `beta.chat.completions.parse` branch | about -20 | about -40 | Safe | Low | A |
| P2-04 | Share plain-value, redaction, pin, fence, and choice helpers across infra | -60 to -80 | small | Safe if bytes identical | Low | A |
| P2-05 | Trim the `infra/__init__` and `system_model/__init__` re-export hubs | about -140 | import edits | Safe | Low | A / C |
| P2-06 | Defer ID-format validation through a validation context; delete hand-rolled Stage 2 and revision validators | -600 to -800 | -300 to -500 | Changes correction text | Medium | B |
| P2-07 | Pick one authority for Call 3 review invariants (dynamic schema or hand validation) | -80 to -120 | small | Investigate | Medium | B |
| P2-08 | Delete Stage 2 fallback assembly tiers | about -280 | about -1,760 | Behavior-changing on failure path only | Medium | D |
| P2-09 | Remove test-only parameters (`normalize_ids=False`, `loss_analysis is None` Call 3 branch) | about -80 | edits | Safe | Low | B |
| P2-10 | Remove Stage 2b compatibility aliases `feedback_channels` and `action_temporality` | about -25 | small | Safe for recorded runs | Low | B |
| P2-11 | Stop round-tripping SP1 manifest keys through YAML before `scenario_prod` overwrites `run-manifest.yaml` | about -60 | edits | Safe if final manifest identical | Medium | C |
| P2-12 | Collapse trivial critic and heuristics wrappers | about -40 | small | Safe | Low | B |
| P2-13 | Merge `result_parser` and `result_parser_with_cleanup` | about -20 | small | Safe | Low | A |
| P2-14 | Remove compatibility aliases and test-only helpers in infra | about -40 | small | Safe | Low | A |
| P2-15 | Decide whether the solution-neutrality keyword scan stays | about -40 | about -60 | Diagnostics only | Low | D |

"Replay" means: does a replay of a recorded run produce byte-identical provider requests and outputs after the change.

## 3. Findings

### P2-01 Remove `calls_html.py` from the package

Evidence:
- `stpa/infra/calls_html.py` (383 lines) renders `calls.jsonl` to HTML. Its only importers are `stpa/infra/__init__.py` and tests/acceptance. It has an `argparse` `_main()` under `__main__`, no `pyproject.toml` entry point, and no documentation reference.
- No orch code reads `calls.html`. Orch writes its own `calls.jsonl` (`asago-orch/src/asago_orch/qualification/model_runtime.py:401`) and never reads the producer's HTML.
- Test footprint: `tests/stpa/test_calls_html.py` (441), `tests/stpa/test_calls_html_property.py` (245), `tests/helpers/calls_html.py` (13), `features/calls_html_rendering.feature` (97), HTML scenarios FullContent-06..15 in `features/sp1_calls_html_full_content.feature` (about 85 of 121), acceptance steps in `acceptance/runtime_features/sp1_revision.py` (about lines 888-1170), `render_calls_html` use in `tests/stpa/test_model_profiles_property.py` (about lines 260-410), and `_sum_metric` in `tests/stpa/test_r7_call_evidence.py:422`.

Proposal: delete the module and its tests, or move it to `scripts/render_calls_html.py` with one smoke test if someone still uses it. Keep FullContent-01, 04, and 05, which test `call_log`, not HTML.

Tests: keep `call_log` full-content scenarios; drop HTML ones. Risk: low; owner confirms nobody opens `calls.html`. Dependencies: P2-05 (re-export removal).

### P2-02 Remove the `allow_unvalidated` compatibility fallback

Evidence: `infra/llm_helpers.py` `_call_client_with_compatibility_fallback`, `_is_unsupported_unvalidated_error`, and the `compatibility_fallback` control retry a call without `allow_unvalidated` when a client raises `TypeError`. The real `LLMClient.complete` (`infra/llm.py`) accepts `allow_unvalidated`. Only test fakes lack it. The 722 recorded `calls.jsonl` files contain zero `compatibility_fallback` entries. Tests: `tests/stpa/test_r7_call_evidence.py` (4 references).

Proposal: delete the fallback; give test fakes the keyword. Replay-safe. Risk: low.

### P2-03 Remove the `beta.chat.completions.parse` branch

Evidence: `infra/llm.py` `_request_completion` takes the `beta.chat.completions.parse` branch only for a non-pydantic `response_format`. Every production caller passes a pydantic model. All 55,584 recorded provider calls use `chat.completions.create`. Tests: `tests/stpa/test_infra_llm.py` (4 references).

Proposal: delete the branch and reject non-pydantic formats with a `TypeError`. Replay-safe. Risk: low.

### P2-04 Share duplicated infra helpers

Evidence:
- Four "plain/JSON-able value" converters: `infra/llm.py` `_plain_value`/`_plain_object`, the nested `plain` in `llm_helpers._provider_response_usage_details`, `call_log._jsonable`, and `provider_record._plain`/`_request_value`.
- Two identical redactors: `llm_helpers.py:118-130` `_safe_error_detail` and `call_log.py:73-79` `_safe_error`.
- Two content pins: `_evidence_pin` and `_content_pin`.
- Two Markdown fence strippers: `system_model/control_structure.py:818-837` (`_decode_control_element_payload`) and `llm_helpers._remove_markdown_fence`.
- Two choice/content extractors: `llm._response_choice`/`_response_content` and `llm_helpers._has_provider_choices`/`_provider_response_content`.

Proposal: create one `infra/_plain.py` (converter, redactor, pin) and reuse `llm.py`'s choice extraction and `llm_helpers._remove_markdown_fence` everywhere. Keep `call_log` and `provider_record` as separate files and formats.

Tests: add a byte-identity test that re-serializes recorded `calls.jsonl` and `provider-calls.jsonl` fixtures, because `replay_gate.py` compares `calls.jsonl`. Replay-safe if that test passes. Risk: low.

### P2-05 Trim the package re-export hubs

Evidence: no source module imports from the `stpa.infra` package root; tests import submodules through it. `system_model/__init__.py` re-exports dozens of names, but tests use only `PROMPTS_DIR`, submodule names, `run_sp1`, `RequirementSet`, `Requirement`, `ResponsibilitySet`, `CriticFindings`, `CriticGap`, and `apply_control_structure_semantic_review`.

Proposal: reduce both `__init__.py` files to the names in use (about 140 lines removed) and point tests at submodules. Replay-safe. Risk: low. Dependencies: `system_model/__init__.py` edits wait for `w2/p-gen` only if that branch adds exports (it does not today).

### P2-06 Defer ID-format validation instead of hand-validating Stage 2 and revision payloads

Evidence (root cause): every control-structure ID field validates its format immediately (`stpa/models/control_structure.py:28-60` and the `validate_*_id_format` validators at 158-388). Stage 2 repairs malformed IDs only after decoding (`system_model/id_normalization.py`, 798 lines). To keep malformed IDs alive until normalization, three call sites bypass pydantic and re-check shape by hand:
- Call 2a: `allow_unvalidated=True` plus `_validate_responsibility_payload` and `_validate_responsibility_entry` (`system_model/control_structure.py:743-817`, called at 2386-2387).
- Call 2b: a stage-local parser `parse_control_element_set_response` and its helpers (`system_model/control_structure.py:818-1366`, about 550 lines). It re-implements required fields, unknown-field rejection, enum parsing, and ID lists. It also performs reference checks that must stay (`_check_control_element_refs`, `_check_action_process_model_refs`, `_check_every_responsibility_is_served`).
- Revision: `allow_unvalidated=True` plus `_validate_revision_delta_carrier` and 20 `_validate_revision_*` helpers (`system_model/critic.py:180-528`, about 350 lines), invoked at `system_model/critic.py:870-873`. The comment at 870-871 states the reason.
- `infra/unvalidated_decode.py` (190 lines) exists to build models with `model_construct` for this path.

Proposal: make `_validate_id_format` skip the format check when the pydantic validation context carries a flag (for example `context={"defer_id_format": True}`; pydantic 2.13.4 is locked). Validate the Call 2a, Call 2b, and revision payloads with `model_validate(..., context=...)` and `extra="forbid"` wire models, then normalize IDs, then run full validation as today. Delete the hand validators and keep the reference checks. If Call 2a and the revision no longer need `allow_unvalidated`, `unvalidated_decode.py` and the `allow_unvalidated` plumbing in `llm_helpers` become removable as a follow-on.

Tests: `tests/stpa/test_sp1_upstream_corrections.py`, `tests/stpa/test_sp1_stage2_prompt_contract.py`, `tests/stpa/test_sp1_critic.py`, and `tests/stpa/test_sp1_stage2_property.py` assert hand-validator messages; rewrite them against pydantic error output.

Replay: behavior-changing on the correction path. Validation error text feeds the correction prompt, so a replay of a run that needed a validation correction sends a different second request. Recorded first-attempt successes replay unchanged. Risk: medium; prompt guide says correction feedback must name what failed exactly, so review the new pydantic messages in a rendered correction request.

### P2-07 Pick one authority for Call 3 review invariants

Evidence: Call 3 builds a per-run provider schema (`system_model/control_structure.py:449-539`, `_coordination_provider_schema`) that constrains record IDs and dispositions. It then re-checks the same invariants by hand (`_validate_call3_review_collections` and related helpers, 284-406) and through `_validate_semantic_review_response` (2617).

Proposal: confirm whether the configured providers enforce the dynamic schema strictly. If they do, keep the hand checks only for invariants the schema cannot express (cross-record ownership, `_coordination_ownership_errors` at 2644). If they do not, drop the dynamic enums and keep the hand checks. I did not verify provider strictness offline, so this finding needs a short investigation before work starts.

Replay: the dynamic schema is part of the request, so removing it changes the request bytes. Risk: medium.

### P2-08 Delete the Stage 2 fallback assembly tiers

Evidence: `_nullify_invalid_refs_in_resp`, `_drop_invalid_feedback_updates`, `_sanitize_for_fallback`, `_strip_all_refs_in_resp`, `_strip_all_element_refs`, `_fallback_control_structure`, `_assemble_with_fallback`, and `_add_coordination_links_with_fallback` (`system_model/control_structure.py:1512-1797` plus `_add_coordination_links_with_fallback` at 1798, about 280 lines of fallback logic) degrade an invalid assembled structure by stripping references. The 722 recorded `calls.jsonl` files contain zero `assemble_control_structure` or `add_coordination_links` failure entries, so no recorded run reached a fallback tier. Tests: `tests/stpa/test_sp1_merge_fallback.py` (619), `tests/stpa/test_merge_fallback_sanitize.py` (480), `tests/stpa/test_merge_fallback_property.py` (662), `features/sp1_merge_fallback_sanitize.feature`.

Proposal: replace the tiers with a `StageError` that names the failing references, consistent with "keep missing facts explicit". Owner decision: a stripped structure silently loses references, which conflicts with the producer guide; a hard failure stops the run.

Replay: safe for every recorded run; behavior-changing for a future run whose assembly fails. Risk: medium.

### P2-09 Remove test-only parameters

Evidence:
- `normalize_ids` on `_enrich_responsibilities` (`system_model/control_structure.py:1404-1450`) defaults to `False`; production and acceptance pass `True` (`acceptance/runtime_features/sp1.py:2743,2782,2814,3781`); unit tests rely on the `False` default.
- `_call_3_coordination` handles `loss_analysis is None` (about 2476-2541, and `allow_unvalidated=loss_analysis is None` at 2515). The only production caller, `run_sp1` through `pipeline/synthesis_defaults.py:205`, always supplies a loss analysis by the time Call 3 runs.

Proposal: always normalize and require `loss_analysis`; update tests to pass the production arguments. Replay-safe. Risk: low.

### P2-10 Remove Stage 2b compatibility aliases

Evidence: the Call 2b parser accepts a top-level `feedback_channels` alias for `feedback` and an `action_temporality` alias for `temporality`. In 197 recorded Call 2b responses across 189 runs, every response used `feedback` and none used either alias.

Proposal: drop both aliases (fold into P2-06 if that lands first). Replay-safe for recorded runs; an unrecorded response using an alias would now get a correction request. Risk: low.

### P2-11 Stop round-tripping SP1 manifest keys through YAML

Evidence: `run_sp1` writes a full `STPARunManifest` to `run-manifest.yaml` (`system_model/run.py:983-1081`). In a product run, `scenario_prod` later overwrites the same file (`stpa/scenario_prod/run.py:1674-1726`). Before it does, `_preserved_stage_keys` (`stpa/scenario_prod/run.py:1578-1611`) re-reads the SP1 YAML to rescue four keys that `count_calls_by_stage` cannot rebuild. `replay_gate.py:85,101` reads the final `run-manifest.yaml`.

Proposal: return the SP1 stage summary and pinned input hash on `SP1RunResult` and let `scenario_prod` merge them in memory. Keep SP1's own manifest write only for runs that stop after SP1. Replay-safe if a test asserts the final manifest is identical. Risk: medium; it crosses into `scenario_prod` (out of slice) and collides with `w2/p-gen`, which edits `_write_manifest` and `SP1RunResult`.

### P2-12 Collapse trivial critic and heuristics wrappers

Evidence: `heuristics.run_heuristics` (`system_model/heuristics.py:28-44`) only calls `check_structural_heuristics`. `critic.has_unjustified_gaps` (612) and `critic.count_findings` (628) wrap one expression each. `critic.sanitize_critic_ids` (695) rebuilds models field by field where `model_copy(update=...)` suffices.

Proposal: inline the wrappers and use `model_copy`. Replay-safe. Risk: low.

### P2-13 Merge `result_parser` and `result_parser_with_cleanup`

Evidence: `CorrectionPolicy`/`call_with_policy` in `infra/llm_helpers.py` accept two near-identical parser hooks.

Proposal: keep one hook that may return a cleanup record. Replay-safe. Risk: low.

### P2-14 Remove infra compatibility aliases and test-only helpers

Evidence: `PromptAudit.prompt_digest` and `provider_call_allowed` aliases in `infra/prompt_preflight.py` are test-only. `ProviderCallSession.replaying` (`infra/provider_record.py`) is test-only. `profile.load_capability_profile` (`system_model/profile.py:158-169`) and its use of `yaml_io.read_yaml` are test and acceptance only.

Proposal: delete them and move the loader to `tests/helpers/` if acceptance still needs it. Replay-safe. Risk: low.

### P2-15 Decide whether the solution-neutrality keyword scan stays

Evidence: `check_solution_neutrality` (`system_model/heuristics.py:67-105`) substring-matches six words ("API", "prompt", and others) in descriptions. Its warnings flow only into diagnostics (`system_model/run.py:886`, `pipeline/synthesis_baseline.py:41`). Substring matching flags words such as "rapid" for "API".

Proposal: owner decision. Either delete the scan or keep it as is; do not replace it with another keyword list. Diagnostics-only change. Risk: low.

## 4. Lanes

| Lane | Findings | Files | Collisions |
| --- | --- | --- | --- |
| A, infra cleanup | P2-01, P2-02, P2-03, P2-04, P2-05 (infra part), P2-13, P2-14 | `stpa/infra/*` and their tests | None with `w2/p-gen` |
| B, Stage 2 and critic | P2-06, P2-07, P2-09, P2-10, P2-12 | `system_model/control_structure.py`, `critic.py`, `heuristics.py`, `models/control_structure.py` | None with `w2/p-gen`; P2-06 first, then P2-10 folds in |
| C, SP1 run and manifest | P2-11, P2-05 (`system_model/__init__` part) | `system_model/run.py`, `stpa/scenario_prod/run.py` | `w2/p-gen` edits `run.py`; wait for it |
| D, owner decisions | P2-01 (delete or move), P2-08, P2-15 | as listed | none |

Run lanes A and B in parallel. P2-06 and P2-08 both touch `control_structure.py`; sequence them inside lane B.

## 5. Checked and rejected

- Stages wrapping their own decode, validate, and correct loops: rejected. All 15 calling modules use `call_with_policy`. The six direct `decode_content`/`parse_llm_result` uses in slice-adjacent modules (`system_model/control_structure.py:566,2538`, `loss_analysis.py:1568,2049,2296`, `risk_coverage_review.py:1110`) run inside parser hooks or post-process an already-validated result.
- Merging `call_log` and `provider_record`: rejected. `calls.jsonl` is stage-level, sanitized, rewritten on publish, and read by `manifest_helpers.count_calls_by_stage` and the replay gate. `provider-calls.jsonl` is the transport-level replay record. Only their helpers duplicate (P2-04).
- Treating `prompt_preflight.py` as tooling: rejected. `llm_helpers._preflight_configured_prompt` runs the budget audit on every configured call, and `stpa/obligation_aware/provider.py:269-298` runs the full contract audit.
- Merging the critic with Call 3 semantic review: rejected. The critic finds structural completeness gaps and drives a `RevisionDelta` revision call. Semantic review decides per record whether to preserve, revise, or mark unresolved, with source evidence. They read different inputs and change different things.
- `infra/model_profiles.py` façade: kept. It is small and is the single entry used by `stpa/pipeline/llm_config.py`.
- `run_sp1(max_workers=...)`: kept. It is recorded only, but the manifest reports it and removal saves a few lines.

## 6. Out of slice

- `stpa/obligation_aware/prompts.py:115` defines a second `audit_prompt_contract`, which `stpa/obligation_aware/provider.py` runs before the infra audit. That is a duplicate prompt-contract audit (obligation slice).
- `stpa/target_realization/provider.py:496` builds its own correction prompt and `:951` its own `compact_validation_error` around `call_with_policy`, an outer custom correction loop (target-realization slice).
- `stpa/scenario_prod/run.py:1578-1726` manifest overwrite is shared with P2-11 (scenario-production slice).
- `w2/p-gen` `constraint_judgment.py` already follows the uniform pattern (`call_with_policy` with `CorrectionPolicy(json_retries=1)`); no infra change needed for it.
