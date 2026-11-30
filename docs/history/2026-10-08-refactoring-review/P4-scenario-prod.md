# P4 review: producer scenario production, Stage 5, and the condition language

Reviewed checkout: `asago-scenario-generator` at `04bdee66` (main checkout). In-flight branches checked: `w3/int-32`, `w3/p-order`, `w3/tree-exp`, `w3/ab-b`, `w2/x-cond-c` (none merged into HEAD).
Scope: `stpa/scenario_prod/**` (Stage 5 package, condition modules, handoff, validators, eval metrics, coverage, presentation, run), `scripts/gen_handoff_kit.py`, and their tests. All paths below are relative to `src/asago_scenario_generator/stpa/scenario_prod/` unless they start with `tests/`, `features/`, `acceptance/`, `scripts/`, or `data/`.

## 1. Bottom line

The slice can shed roughly 900 to 1,300 source lines and 2,500 to 4,500 test, feature, script, and acceptance lines. About half of that is replay-safe; the rest changes published output files that no downstream reader consumes.

- **Condition logic is less fragmented than it looks.** `condition_check.py` (Stage 5 strict check) and `tool_call_binding.py` (handoff "arm 1" lax binding) carry two evaluators on purpose; `tool_call_binding.py` documents that its semantics differ. Do not merge them (section 5). The real fragmentation is smaller: one fact-ref walker duplicated in `stage5/validate.py`, the condition universe built three times per Stage 5 request, and failure codes spelled twice (string constants in `condition_check.py`/`stage5/condition_claims.py` and members of `stage5/issues.IssueCode`).
- **Validators overlap through re-running, not through competing rules.** `stage5/compile.py` re-runs the condition check and observation assessment that `stage5/validate.py` already passed; Stage 7 (`run.py`) re-runs `validate_bdi_grounding` and `validate_vulnerability_completeness` that Stage 5 already ran. Several Stage 7 checks hold by construction (P4-06).
- **`eval_metrics.py` and `coverage.py` are in the production path but have no reader.** `run.py:346-355` writes `eval-scorecard.yaml` and `coverage-gaps.json` on every run. No producer report, pipeline, CLI, consumer, or orch code reads either file. All 639 recorded scorecards hold `stage_local_errors: []` and `traceability_errors: []`. Removing them is an output change, not a replay-safe refactor (P4-07). The envelope `system_context`/`consumer_hints` enrichment has the same profile (P4-08).
- **The producer emits only handoff v4.** The V1, V2, and V3 models in `handoff.py` survive only as base classes of V4 and for `scripts/gen_handoff_kit.py` and kit tests. The frozen kits under `data/contracts/scenario-handoff/handoff-v1..v3` are pinned by `CONTRACT.lock` and can be checked against their own `schema.json` instead of live models (P4-01). The consumer still reads v3 and v4; that reader is out of slice.
- **Stage 5 carries dead compatibility layers.** 18,734 recorded Stage 5 provider calls across 189 orch runs contain zero legacy temporal field names and zero `mechanism` keys. The legacy normalizers, the stimulus/adversary compatibility drafts, the outcome-scoped temporal branch, and the unsafe-outcome condition path are unreachable from production (P4-02).
- **One probable bug: the prompt asks for `mechanism`, the response schema has no such field.** Every factor therefore compiles with `mechanism=none`, and `_validate_factor_mechanisms` plus its feedback text never fire on a real response (P4-03). Fixing either side changes behavior.
- **Stage 5 layering has one leftover abstraction worth collapsing now** (`_Stage5Plan` in `stage5/generate.py`, P4-04) and one worth deferring (`BDIGenerationResult` intermediate layer, P4-10, high test churn).

Evidence base: AST outlines and caller surveys across producer `src`, `tests`, `features`, `acceptance`, `scripts`; consumer `asago-artifact-generator` and `asago-orch` `src`; live schema introspection with the producer `.venv`; offline scans of 189 recorded `provider-calls.jsonl` files and 639 `eval-scorecard.yaml` files under `asago-orch/runs/*/stages/generate/output/`. The producer production-coverage map (`/tmp/asago-refactor-review/coverage/`) is still pending for the producer (its README says the C6 producer recordings no longer replay at HEAD), so dead-path claims rest on recordings and caller surveys, not line coverage.

## 2. Summary table

| ID | Finding | Src LOC | Test LOC | Replay | Risk | Lane |
| --- | --- | --- | --- | --- | --- | --- |
| P4-01 | Flatten the handoff V1→V4 model chain into one V4 model; validate frozen kits by schema | -250 to -350 | -600 to -1,000 (incl. `scripts/gen_handoff_kit.py`) | Safe if V4 schema and digest bytes unchanged | Medium | A |
| P4-02 | Delete Stage 5 dead compatibility paths (legacy temporal names, stimulus/adversary drafts, outcome scope, unsafe-outcome condition, unused schema params) | -200 to -260 | -150 to -250 | Safe (recordings) | Low | B |
| P4-03 | Resolve the `mechanism` prompt/schema mismatch (decide, then delete the dead side) | -60 to -90 if removed | -50 to -100 | Behavior-changing (prompt text or schema) | Medium | D |
| P4-04 | Collapse `_Stage5Plan` and its closures; share the JSON fence decoder | -40 to -60 | small | Safe | Low | B |
| P4-05 | Build the condition universe once per request; stop recompiling what validate already checked; delete the duplicate fact-ref walker | -60 to -100 | small | Safe | Low-Medium | B |
| P4-06 | Drop Stage 7 re-validation that Stage 5 already guarantees | -60 to -120 | -100 to -200 | Safe if `validation_errors` stay empty | Medium | C |
| P4-07 | Remove `eval-scorecard.yaml` and `coverage-gaps.json` (or move to a script) | about -500 (`eval_metrics.py` 390, `coverage.py` 107, run wiring) | about -1,170 tests/features + acceptance steps | Output change (re-record) | Medium | D |
| P4-08 | Remove envelope `system_context` / `consumer_hints` enrichment | about -400 (`enrichment.py` 274, `assembly.py`, models) | about -1,730 tests/features + about 130 acceptance lines | Output change if envelopes are persisted | Medium | D |
| P4-09 | Fold single-use modules and helpers; one failure-code vocabulary; trim `__all__` | -60 to -100 | small | Safe | Low | B |
| P4-10 | Collapse the `BDIGenerationResult` intermediate layer (later) | -100 to -150 | 30+ test edits across 10+ files | Safe | Medium-High | E |

"Replay" means: a replay of a recorded run produces byte-identical provider requests and outputs after the change.

## 3. Findings

### P4-01 Flatten the handoff model chain to one V4 model

Evidence:
- `handoff.py` (1,102 lines) defines V1 → V2 → V3 (`ScenarioHandoff`) → V4 by inheritance (models at lines 182-483). The builder (`build_scenario_handoff`, lines 942-1010) emits only V4. `data/contracts/scenario-handoff/handoff-v4/schema.json` is titled `ScenarioHandoff` and carries every field.
- Outside `handoff.py`, the V1/V2/V3 models, `handoff_payload_digest`, `handoff_schema_violations`, and `finalize_handoff` are used only by `scripts/gen_handoff_kit.py` (1,266 lines) and tests: `tests/stpa/test_scenario_handoff_contract_kit.py` (454), `..._v4.py` (293), `..._v4_kit.py` (282), `tests/stpa/test_contract_locks.py` (77). `run.py:87` and `run.py:791` use `ScenarioHandoff` only as a type annotation; `run.py` also calls `handoff_ownership_violations`.
- The v1-v3 kits are frozen and pinned by `data/contracts/scenario-handoff/CONTRACT.lock` (file digests plus digest domains `scenario-handoff-v1..v4`).
- Smaller dead pieces in the same file: the `loss_analysis` parameter is unused in `_documented_operations` and `_assumptions_and_unknowns`; `render_handoff_feature` is a one-line wrapper; `_semantic_failure_criterion` keeps a pre-cutover fallback; `_governing_rules` and `_lineage` handle `scenario_context=None`, which `run.py` never passes.

Proposal:
1. Keep one V4 model (rename to `ScenarioHandoff`) with identical field order, aliases, and JSON schema output; assert `model_json_schema()` equals the frozen `handoff-v4/schema.json`.
2. Validate the v1-v3 kit fixtures against their frozen `schema.json` with `jsonschema` and against `canonical-digests.json` (digests are data, so a generic framed-digest helper keyed by domain suffices).
3. Reduce `scripts/gen_handoff_kit.py` to regenerating v4 only; v1-v3 are frozen and never regenerate.
4. Remove the unused parameters, wrapper, and context-None fallbacks.

Tests: keep the v4 kit test and the lock test; replace the v1-v3 model round-trip tests with schema checks. Risk: medium (schema byte drift). Gate: v4 schema and canonical digests byte-identical; `uv run asago-orch doctor` passes with no contract mirror change. Out of slice: consumer `input_adapter.py` and `package_io.py` keep reading v3 and v4.

### P4-02 Delete Stage 5 dead compatibility paths

Evidence (all reachable only from tests):
- `stage5/conditions.py:38-86` `_normalize_legacy_temporal_fields` rewrites `reference_ref`, `reference_step_id`, `until_step_id`, `reference_step_handle`. 18,734 recorded Stage 5 calls contain none of these names; 311 carry a non-null `temporal_condition`, all in the current shape. The response schema (`stage5/schema.py`) does not declare the legacy names, so a schema-constrained model has no reason to send them. Callers: `stage5/generate.py:439` `_parse_context_bdi_result`. Test: `tests/stpa/test_sp3_bdi_generation.py` (about 560-610).
- `stage5/conditions.py`: the step-index, `S-` prefix (line 164), and `source_id` (lines 139-140) reference branches resolve forms the schema enum does not allow; `binding_scope == "outcome"` (line 208) never runs because the only caller passes `factor-N`.
- `stage5/wire.py:216` `StimulusCategory`, `:232` `_ContextStimulusDraft`, `:327` `_ContextAdversaryDraft`; `stage5/validate.py:92` `_ADVERSARY_REACH_BY_STIMULUS`; `stage5/compile.py:95-109` the `stimulus` parameter of `_materialize_adversary`. Production always passes `stimulus=None`. Test: `tests/stpa/test_adversary_record.py` (`TestAdversaryMaterialization`, about 225-270).
- `stage5/wire.py:67` `CausalFactorDeclaration.timing`; `:107-125` `UnsafeOutcomeDeclaration.condition`, `semantic_binding_required`, `hazard_refs`, `constraint_refs`; the optional `BDIGenerationResult` fields "for historical direct callers".
- `stage5/assemble.py:250` `_validated_unsafe_condition` and `_validate_unsafe_outcome_for_target` (about 45 lines): `stage5/compile.py:167` always sets `condition=None`. `stage5/assemble.py:279` `_validate_context_factor_sources` holds by construction. The context-None branches in `assemble.py` serve tests only.
- `stage5/schema.py:117-124` `_context_temporal_wire_types` parameters `ordering_reference_handles` and `model_prefix` are never passed by the only caller (the branch at 173-181 is dead).
- `stage5/validate.py:805` `_validate_context_condition_reference_closure` handles an outcome condition that is always `None`.
- `stage5/defender.py:28-30,65-71,101-102,110-116`: the "direct historical callers" fallback when `constraints` is empty; `_responsibility_desire_constraints` is an identity function.
- `stage5/issues.py`: `IssueCode.incomplete_evidence_status_branch` is never raised; only `feedback.py:67` names it.

Proposal: delete these paths and the tests that exercise only them. Risk: low. Replay-safe: the recorded responses never reach these branches, and no prompt bytes change (check that `schema.py` still renders identical schemas).

### P4-03 Resolve the `mechanism` prompt/schema mismatch

Evidence:
- `prompts/stage5_context_system.j2` (about lines 53-70) and `stage5/prompt_view.py` (`compatible_mechanisms`, via `stage5/sources.py:45` `_compatible_mechanisms`) instruct the model to choose a factor `mechanism`.
- The Stage 5 response schema has no `mechanism` field (checked by introspection with the producer `.venv`). `stage5/compile.py` reads `getattr(draft, "mechanism", none)`, so every factor compiles with `none`.
- None of the 18,734 recorded Stage 5 calls contains `mechanism` in the response.
- Therefore `stage5/validate.py:1002` `_validate_factor_mechanisms`, the `mechanism_source_mismatch` issue code, and its feedback text never fire on a real response.

Proposal: decide which side is intended. If the mechanism matters, add it to the schema (behavior change: new recordings). If not, delete the prompt text, `compatible_mechanisms`, `_validate_factor_mechanisms`, and the issue code (prompt change: new recordings). I consider this a bug either way, because the prompt spends tokens asking for a value the parser discards.

Collisions: `w3/int-32` and `w3/p-order` rewrite `stage5_context_system.j2` (-311 lines) and `prompt_view.py`; `w3/ab-b` edits `feedback.py`. Land after those branches.

### P4-04 Collapse `_Stage5Plan`; share the JSON fence decoder

Evidence: `stage5/generate.py:95` `_Stage5Plan` and its closures model a choice between two plan kinds; only the semantics plan exists. `_decode_provider_json_text` (line 461) is re-implemented inline in `_draft_without_condition` (line 516).

Proposal: inline the single plan as plain locals and one function; call `_decode_provider_json_text` from both places. Replay-safe. Risk: low.

### P4-05 Build the condition universe once; stop recompiling validated work

Evidence:
- `build_condition_universe` runs three times per Stage 5 request with identical arguments: `stage5/generate.py:222`, `stage5/prompt_view.py:90`, `stage5/validate.py:210`.
- `stage5/compile.py:89` reruns `check_discriminating_condition` and `compile.py:203` reruns `assess_observation_criteria`, both already run and passed in `stage5/validate.py:590` and `:272`. `normalize_semantic_proposition` also runs in both layers (`validate.py:874` and compile).
- `stage5/validate.py:725-757` `_target_observation_fact_refs` and `_collect_json_fact_refs` re-walk observation JSON to build the same key set as `condition_check.target_observation_fact_values` (`condition_check.py` around 272).
- Four modules walk `execution_target_profile.resources` (`condition_check.py:159`, `stage5/validate.py:717`, `stage5/prompt_view.py:214`, `stage5/shape_step.py:185`). `run.py:197` `_observed_operation_names` duplicates `stage5/shape_step.py:191` `observed_operation_names`.

Proposal: build the universe once in `generate.py` and pass it to `prompt_view` and `validate`; have validate return the `ConditionOutcome` and assessment it computed so compile consumes them; replace the walker with `target_observation_fact_values(...).keys()`; delete `run._observed_operation_names` in favor of the shape-step function. Replay-safe if prompt bytes are unchanged. Risk: low-medium (validate/compile ordering of error messages must stay identical; the comment at `validate.py:203-204` fixes the order).

Collisions: `prompt_view.py` with `w3/int-32` and `w3/p-order`.

### P4-06 Drop Stage 7 re-validation that Stage 5 guarantees

Evidence:
- `run.py` `_validate_spec_stage7` re-runs `validate_bdi_grounding` and `validate_vulnerability_completeness`; `_validate_stage5_spec` already ran both on the same spec.
- `_contextual_stage5_errors` and `_intention_reference_errors` check invariants that Stage 5 compile constructs.
- `presentation.py:56` `validate_scenario_summary` re-renders the summary and compares it with the rendering it just produced; at HEAD the comparison is tautological.
- `validators.py` keeps a legacy tree-factor coverage branch for trees without declared factors.
- All 639 recorded scorecards report empty `stage_local_errors` and `traceability_errors`.

Proposal: keep Stage 7 traceability checks that cross scenarios; remove the per-spec repeats and the tautological summary check. Risk: medium (the checks are cheap insurance; remove only with a test that Stage 5 enforces the same invariant).

Collisions: `w3/tree-exp` adds `tree_rendering.py`, threads a `TreeRenderer` through `run.py`, and makes the summary comparison meaningful (`MODEL_RENDERED_TREE`). Re-evaluate `validate_scenario_summary` after that branch lands or is abandoned.

### P4-07 Remove `eval-scorecard.yaml` and `coverage-gaps.json`

Evidence:
- `run.py:81-82` imports `eval_metrics` and `coverage`; `run.py:346-355` computes and writes both on every run; `run.py:1717` records `eval_scorecard_path` in the manifest.
- Readers: none in producer `pipeline/`, `report/`, or `cli`; none in the consumer; none in orch beyond the manifest path field.
- `eval_metrics.metric_structural_consideration` and `metric_na_quality` (lines 48-73) only copy fields from `enriched_threat_set.coverage_analysis`. They share names, but not signatures, with `threat_enum/coverage.py:152,175`, which do the computing.
- Tests: `tests/stpa/test_sp3_eval_metrics.py` (590), `features/sp3_eval_metrics.feature` (138), `tests/stpa/test_sp3_coverage.py` (351), `features/sp3_coverage_gaps.feature` (88), acceptance steps in `acceptance/runtime_features/sp3.py` (29 references).

Proposal: confirm with the owner that nobody reads the files by hand. Then remove both modules and the manifest field, or move them to a `scripts/` report that reads a run directory. Output change: replay records must be re-made or the gate must list the removed files. Risk: medium (owner decision, not code risk).

### P4-08 Remove envelope enrichment (`system_context`, `consumer_hints`)

Evidence: `assembly.py:67-77` calls `enrichment.compute_system_context` and `compute_consumer_hints` (`enrichment.py`, 274 lines, with keyword heuristics `_garak_testability` and `_midojo_testability`). The only `src` readers of the two fields are `stpa/models/scenario_envelope.py:105-106` (declaration) and `run.py` docstrings. The consumer and orch never mention them. The handoff (the published contract) does not carry them. Tests: `tests/stpa/test_envelope_enrichment.py` (842), `..._property.py` (610), `features/envelope_8b06_consumer_hints.feature` (157), `features/envelope_umcf_system_context.feature` (118), about 130 lines in `acceptance/runtime_features/models.py`.

Proposal: same decision as P4-07. If removed, `assemble_envelope` drops two parameters. The envelopes feed the `stpa-scenario-collection` digest in `pipeline/synthesis_manifest.py:411`, so the manifest digest changes: re-record. Risk: medium.

### P4-09 Fold single-use modules; one failure-code vocabulary

Evidence and proposals:
- `outcome_grounding.py` (30 lines, stale docstring) has one function used only by `stage5/conditions.py`: move it there.
- Failure codes exist twice: string constants such as `condition_check.py:66` `OPERAND_MISMATCH` and `stage5/condition_claims.py:33-34` `POLARITY_INVERTED`, `NO_CALL`, plus matching `IssueCode` members in `stage5/issues.py`. Define the constants as `IssueCode` members (a `str` enum compares equal to the string) and import them.
- Exported-but-internal helpers: `route_reason`, `normalize_argument_value_paths`, `resolve_fact`, `condition_fact_listing`, `record_field_label`, `normalize_gain_text` (`stage5/validate.py:106`); `scope_temporal_placeholder` is single-use. Trim `__all__` and inline single-use helpers.
- Test-only public members: `condition_family.candidate_record_paths` (line 122), `target_observations.source_texts` (line 154), `deduplication.duplicate_of`, `observation_contract.unsupported_criteria`. Delete them or move them to test helpers.
- `stage5/prompt_view.py` repeats `yaml.dump` options inline in `_temporal_reference_choices_yaml`, `_observation_contract_prompt_values`, and the top of the build function although `_yaml_dump` exists. Use `_yaml_dump` (only if output bytes are identical).
- `run_sp3` (`run.py:206-381`) takes 18 parameters and threads most of them unchanged into `_run_stages_5_and_6` (`run.py:320-341`). A frozen inputs dataclass would remove about 40 lines of pass-through. This touches `run.py`; see collisions.

Replay-safe. Risk: low.

### P4-10 Collapse the `BDIGenerationResult` layer (defer)

Evidence: the Stage 5 data path is wire draft → validate → compile → `BDIGenerationResult` → `assemble_scenario_spec` → `ScenarioSpec`. `BDIGenerationResult` is a near copy of the spec inputs. Source references: 5 files. Test references: 10 files, 32 references to the type; `generate_bdi_for_context` appears in 19 test files (83 references), `assemble_scenario_spec` in 11.

Proposal: after P4-02 and P4-05, let compile return the `ScenarioSpec` directly. Risk: medium-high because of test churn; value is clarity more than LOC.

## 4. Suggested lanes and collisions

| Lane | Findings | Files | Collides with |
| --- | --- | --- | --- |
| A | P4-01 | `handoff.py`, `scripts/gen_handoff_kit.py`, kit tests | `run.py` annotation only; no branch collision. Coordinate with the contract mirror (orch `doctor`). |
| B | P4-02, P4-04, P4-05, P4-09 | `stage5/*`, `condition_*`, `outcome_grounding.py` | `w3/int-32`, `w3/p-order` (`prompt_view.py`, `scenario_spec.py`, Stage 5 prompts); `w3/ab-b` (`feedback.py`); `w2/x-cond-c` (prompts, one test). Land the `prompt_view.py` parts after those branches. |
| C | P4-06 | `run.py`, `presentation.py`, `validators.py` | `w3/tree-exp` (`run.py`, `presentation.py`). Wait for that branch. |
| D | P4-03, P4-07, P4-08 | prompts, `eval_metrics.py`, `coverage.py`, `enrichment.py`, `assembly.py`, `run.py` | Same as B and C; needs owner decisions and new recordings. |
| E | P4-10 | Stage 5 compile/assemble and many tests | After B. |

Order: B (replay-safe deletions) → A → C after `w3/tree-exp` → D after owner decisions → E.

## 5. Checked and rejected

- **Merging `condition_check.py` and `tool_call_binding.py` evaluators.** `tool_call_binding.py` (`compare`, `_equal`, `_number`) implements lax "arm 1" semantics on raw mappings and documents that it intentionally differs from the Stage 5 check (`_same`, `_compare`). Its `Mapping` input is needed by `tests/contract` kit checks and `scripts/gen_handoff_kit.py`. Merging would change one side's verdicts.
- **Splitting `condition_check.py` (1,115 lines).** The module is cohesive: one universe type, one checker, one findings function. Size alone does not justify a split.
- **Removing `prompt_view.py` `execution_design` flags here.** `w3/int-32` and `w3/p-order` already remove them, together with the always-null `execution_contract` field in `scenario_spec.py`.
- **Merging `stage5/conditions.py` (temporal conditions) with discriminating-condition modules.** The name overlaps, but the subjects differ: factor timing versus executable verdict conditions. Renaming `stage5/conditions.py` to `temporal.py` would help readers; it is optional.
- **Unifying `call_log` style evidence with Stage 5 feedback.** Out of slice and covered by P2.

## 6. Out of slice

- Consumer `input_adapter.py` and `package_io.py` still accept handoff v3; whether the consumer can drop v3 belongs to the consumer review.
- Orch `artifact_package_runtime.py` references older handoff versions.
- `threat_enum/coverage.py` owns the real `metric_structural_consideration` and `metric_na_quality`; `stpa/infra/manifest.py:62` owns `eval_scorecard_path`.
- `stpa/models/scenario_spec.py` `execution_contract` (removed on `w3/int-32`) and `stpa/models/scenario_envelope.py` enrichment fields (P4-08) live in the models package.
- `stpa/_model_data.py` vulture hits (`_raw_model_mapping_dispatch`, `_raw_model_list`) are `singledispatch` registrations, not dead code.
