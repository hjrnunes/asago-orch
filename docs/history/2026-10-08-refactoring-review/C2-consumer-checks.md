# C2 review: consumer checks, bindings, inputs, packages, CLI, scripts

Slice: `asago-artifact-generator` at HEAD `8dd52f6`. Read-only review; this file is the only write.

## Bottom line

The slice holds about 300 to 500 removable source lines. They come from four places, none of which changes a recorded prompt:

1. `checks.py` and `bindings.py` each carry their own binding validator. They emit near-identical messages.
2. `binding_repair.py` builds the same source-entry dict and truncation note four times.
3. `input_adapter.py` hand-validates handoff fields that the vendored v4 schema already checks.
4. Two features run only in tests: `owner_scope` and `collect_plan_findings`.

You can remove the test-only features (C2-01, C2-02, C2-06) with zero replay risk; start there. You can drop neither the v3 input nor the v3 package writing yet. The latest orch runs still author v3 handoffs, and every replay baseline is v3.

Evidence base: full reads of the modules named below, `git grep` across consumer `src/`, `tests/`, and `scripts/`, the orch `config/projects.yaml` author argv, 579 saved orch author `stage.json` files, and the X1 production-coverage map (`/tmp/asago-refactor-review/coverage/consumer-functions.tsv`, replay of 3 author stages and 106 items).

## Summary table

| ID | Finding | Files | Src LOC | Test LOC | Basis | Risk | Replay-safe |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C2-01 | `owner_scope` prompt/correction feature never set in production | input_adapter, prompt_context, correction | ~60 | -187 (delete file) | estimated | low | yes |
| C2-02 | `collect_plan_findings` (v1) test-only; drags `report_root_presence`, `_plan_root_presence_findings`, `_SHARED_PLAN_ROOT_FIELDS` | checks.py:933-959,1052-1073; authoring/__init__.py | ~45 | rewrite ~2 test files to v2 | measured | low | yes |
| C2-03 | Two binding validators (checks findings vs bindings raise) | checks.py:1483-1906; bindings.py:111-227,819-879 | 80-120 | small | estimated | medium | yes if text kept |
| C2-04 | binding_repair source-entry/truncation/field-description duplication | binding_repair.py:35-179,263-535,691-826,915-996 | 120-180 | 0 | estimated | low | yes (sort_keys) |
| C2-05 | Hand-rolled handoff field validators duplicate vendored schema | input_adapter.py:410-424,482-689,734-782 | 100-140 | -60 (`_WORDING` map) | estimated | medium | yes for accepted items |
| C2-06 | Test-only input_adapter API (`snapshot_input`, `kind`/`input_kind`, `digest`) | input_adapter.py:145-149,175-179,208-235,261-275,316-317 | ~50 | test edits | measured | low | yes |
| C2-07 | Closed-object field check repeated ~19 times | checks.py (16 sites), example_capture.py:135, condition_eval.py:64,93,96 | 100-150 | 0 | estimated | low | yes if text/order kept |
| C2-08 | `_validate_setup_recipe` wrapped per step; detail text always says `setup_recipe[0]` | checks.py:1429-1447,2315-2375 | ~20 | 0 | measured | low (bug fix) | yes (never runs in recordings) |
| C2-09 | Shared IO helpers: schema loaders, document parsers, atomic writes | input_adapter, target_inputs, package_io, cli, failure_evidence | 25-40 | 0 | estimated | low | yes |
| C2-10 | CLI options orch never passes | cli.py | 20-60 | -253 possible | measured (0/579 runs) | owner decision | yes |
| C2-11 | Secret key list duplicated | failure_evidence.py:14-21, metadata_policy.py:7-18 | ~8 | 0 | measured | low | yes |
| C2-12 | Fact-by-ref lookup and dataclass boilerplate in bindings | bindings.py, checks, binding_repair, inventory | 30-50 | 0 | estimated | low | yes |
| C2-13 | profiles.py optional readers repeat one raise block four times | profiles.py:164-242 | ~40 | 0 | measured | low | yes |
| C2-14 | Stale and minor items (help text, unused vulture hits, retired-detector shim) | cli.py:52; package_assembly.py:39; policy.py:327-328; checks.py:56,1712-1721 | ~15 | 0 | measured | low | yes |

The estimated total is 600 to 900 source lines at the outer bound. A realistic first pass, C2-01, 02, 04, 06, 07, 08, 11, and 13, removes 400 to 550 lines.

## Findings

### C2-01 Remove the test-only `owner_scope` feature

- `InputView.owner_scope` (`input_adapter.py:167`) defaults to `None`. No loader, CLI option, or orch argv sets it: `git grep -n owner_scope -- src` shows only the field, its readers in `authoring/prompt_context.py:56-122,975-978`, and `authoring/correction.py:27,46,74,84,118-121,253` (27 references in 3 files).
- Coverage map: the prompt section builders are absent from production rows. The feature arrived in `a605c37` with `tests/test_owner_scope_block.py` (187 lines) as its only driver.
- Replay: every recorded prompt was rendered with `owner_scope=None`, so the section is absent from all goldens. Removing it leaves every prompt unchanged.
- Note: the prompt_context and correction parts sit in slice C1 or C3. Coordinate with that lane.
- Effort: ~60 source lines and one test file.

### C2-02 Delete `collect_plan_findings` (v1)

- `checks.py:933-959` is used only by `tests/test_authoring_checks.py` and `tests/test_authoring_plan_validation.py`. It is exported from `authoring/__init__.py:13,134`. Production calls only `collect_plan_findings_v2`. The coverage map marks it `tests-only`.
- After deletion, the `report_root_presence` parameter, `_plan_root_presence_findings` (1072-1073), and `_SHARED_PLAN_ROOT_FIELDS` (1052-1062) lose their only caller.
- Port the v1 tests to v2 or drop the duplicate cases.
- Search: `git grep -n "collect_plan_findings\b" -- src tests scripts`.

### C2-03 Unify the two binding validators

- `checks.py` `_collect_binding_nested_findings`, `_binding_field_findings`, `_binding_closed_value_findings`, `_binding_source_ref_findings`, `_binding_source_schema`, `_setup_output_source_schema`, and `_supplied_input_source_schema` (1483-1906) re-implement `bindings.py` `RuntimeBinding.from_dict`, `_require_closed_fields`, `_source_schema`, `_setup_output_schema`, and `_supplied_fact_schema` (111-198, 819-879). The two copies emit near-identical messages.
- `checks.py:1475-1479` calls `validate_bindings([raw])` only when the nested findings are empty. Inside that call, the per-binding duplicate check never fires because the list has one element. The raise path adds only `_require_record_key_selector` (`bindings.py:200-227`).
- Other users of `validate_bindings`: `prompt_context.py:399,487`, `tests/test_binding_declarations.py`, `tests/test_target_inputs.py`, and `tests/test_authoring_rendered_contracts.py`.
- Proposal: keep one finding-collecting validator in `bindings.py`. Derive the raising wrapper as "raise on first finding". `checks.py` then calls the collector.
- Risk: finding detail text feeds correction prompts. Keep each message byte-identical, or accept a replay re-record for the correction turns that quote it.

### C2-04 Consolidate `binding_repair.py` builders

- The field-description dicts are layered V9, then base, then V26 (35-179). Only the V26 dict is read (1371). Flatten them into one literal (~30 lines).
- The source-entry dict and truncation note are built four times: `_repair_selector_option` 307-342, `_named_record_source_fields` 433-446, `_supplied_fact_selector_source` 691-704, and `_repair_source_entry` 813-826. The note text appears at 359-363, 442-446, 700-704, and 822-826; `_repair_truncation_note` (278-282) exists but runs only in tests.
- The code/path extraction is repeated at 301-302, 716-717, and 782-783, although `_finding_field` (1137) exists.
- `_documented_fact_sources` and `_documented_setup_sources` (511-535) duplicate the filters in `_fact_repair_sources` and `_permitted_setup_repair_sources` (915-996). The latter two run only in tests.
- `_documented_binding_selectors` walks the schema a second time through `count_paths` (263-274).
- Replay: the correction renderer serializes with `json.dumps(sort_keys=True)` (`correction.py:540`), so dict construction order does not matter. Only the final values must match.

### C2-05 Let the vendored schema validate handoff fields

- `input_adapter.py:341` already applies the vendored handoff-v4 schema through `first_schema_error`. The hand-rolled validators re-check type, enum, and required fields: `_validate_handoff_gherkin`, observation, criterion, assessment, safe outcome, and deduplication (about 410-424, 482-689, and 734-782, roughly 180 lines).
- Keep only the cross-field rules that the schema cannot state:
  - observable implies claim_level;
  - analytical-only omissions;
  - `duplicate_of` pairing;
  - safe-outcome claim/evidence pairing;
  - status/reason.
- Extend the per-field `_validate_schema_fields` pattern (691-708) to all properties, emitting the producer's `schema_violation:<field>` codes. `tests/test_handoff_schema_cases.py` can then assert producer codes directly and drop its `_WORDING` map.
- Orch does not parse these messages (`git grep` in orch `src/` finds nothing). Error text changes only for rejected handoffs, so accepted-item replays stay identical.

### C2-06 Remove the test-only input_adapter API

- `snapshot_input` (208-235) and `load_input(snapshot_dir=)` run only in tests; `cli.py` calls `load_input(source)`.
- The `kind` and `input_kind` parameters, `_requested_kind` (261-275), and `_coerce_kind` (316-317) run only in tests.
- `SourceSnapshot.digest` (145-149) has no caller. `SourceSnapshot.length` and `snapshot_path` have test callers only (vulture baseline).

### C2-07 Add one closed-object field helper

- About 19 sites repeat `for name in sorted(set(x) - allowed): findings.append(... f"unexpected <noun> field: {name}" ...)` with a matching "missing" loop:
  - `checks.py:102,131,135,172,203,241,826,871,1110,1249,1301,1372,1559,1567,2003,2011`;
  - `example_capture.py:135`;
  - `condition_eval.py:64,93,96`.
- Add `_unexpected_fields(obj, allowed, noun, path)` and `_missing_fields(...)` that return findings with the current text and sorted order.
- Search: `rg -n "sorted\(set\(.*\) - " src`.

### C2-08 Fix the per-step setup recipe wrapper

- `_collect_setup_findings` (`checks.py:1429-1447`) calls `_validate_setup_recipe([step], ...)` once per step. Inside, `enumerate` therefore always yields 0, so detail text says `setup_recipe[0].arguments` for every step. Only the outer `Finding.path` carries the correct index.
- Fold `_validate_setup_recipe`, `_validate_setup_step_shape`, and `_validate_setup_arguments` (2315-2375) into one finding-returning function that takes the index.
- Coverage: these functions are `tests-only` because no recorded item has a setup recipe, so the change is replay-neutral.

### C2-09 Share IO helpers through `contract_kit`

- JSON schema loaders: `package_io._manifest_schema` (377-382), `input_adapter._handoff_schema`, and `target_inputs` (449-462).
- YAML/JSON document parsers: `input_adapter._parse_document`/`_read_source` (307-326), `target_inputs` (509-528), and `cli._load_mapping` (279-290). `scripts/measure_call1_budget.py` has another `_load_mapping`.
- Atomic writes: `snapshot_input`, `package_io.write_package`, and `failure_evidence.write_failure_evidence`.
- Saving: 25 to 40 lines.

### C2-10 Trim CLI options orch never passes (owner decision)

- Orch `config/projects.yaml:224-256` passes the item, `--output-dir`, `--task-id`, `--target-profile`, `--target-observations`, `--runtime-contract`, `--profile`, and `--profiles-file`. Through `profile_flags`, it also passes `--review-model-profile`, which repeats the default.
- No saved author `stage.json` (0 of 579) passes any of these options:
  - `--plan-max-corrections` and `--artifact-max-corrections`;
  - `--review-plan`/`--no-review-plan` and `--review-artifact`/`--no-review-artifact`;
  - `--prior-author-correction-spend` (alias `--prior-author-spend`) and `--prior-review-spend`.
- `README.md:147-158` documents the correction and review flags. `tests/test_cross_run_budget_guard.py` (253 lines) drives the prior-spend flags.
- Recommendation: keep the documented manual-run flags. Ask the owner whether the cross-run spend guard is still planned for orch. If it is not, remove the two spend flags and their test.

### C2-11 Deduplicate the secret key list

- `failure_evidence.py:14-21` copies `metadata_policy._SECRET_KEY_MARKERS` (7-18). The symilar baseline flags this pair.
- Import the tuple, or call `secret_metadata_paths`, if the two policies must stay identical. If they differ on purpose, name the difference.

### C2-12 Remove bindings boilerplate

- Several functions repeat the fact-by-ref lookup:
  - `bindings._fact_provenance`, `_facts_by_ref`, and `_supplied_facts_by_ref`;
  - `checks._first_fact_named`;
  - `inventory._first_fact_named` (48) and `_inventory_fact_map` (61);
  - the fact lookups in binding_repair.

  One indexed accessor covers them all.
- `bindings._schema_at_selector` and `checks._selector_root` duplicate the root check.
- `RuntimeBinding.to_dict` is hand-rolled; `dataclasses.asdict` covers it when the field order matches. `normalize_binding_declarations` rebuilds `RuntimeBinding` field by field instead of calling `dataclasses.replace`. The key tuple can use `astuple`.

### C2-13 Collapse the profiles.py optional readers

- `_optional_nonblank_string`, `_optional_boolean`, `_optional_positive_integer`, and `_optional_positive_number` (164-242) differ only in the predicate. Each repeats the same `ProfileFieldError` raise.
- One `_optional(entry, name, valid, default, ...)` with four predicates saves about 40 lines and keeps messages identical.
- `ProfileLoadError.path`, `.profile_name`, and `.field` have one test reader (`tests/test_profile_bridge.py:96,308`). Keep them; they are cheap.

### C2-14 Minor items

- `cli.py:52`: the source help still says "scenario-handoff-v3"; the input can be v3 or v4.
- `package_assembly.py:39`: vulture reports `decoded_responses` as unused at 100% confidence.
- `policy.py:327-328`: vulture reports two unused variables.
- `checks.py:56,1712-1721`: the `_RETIRED_DETECTOR_PREFIX` compatibility finding. Remove it once no saved run or prompt carries retired detector names; confirm with C1 or the owner.
- `checks.py` `SELECTOR_THROUGH_ARRAY_CODE`: a single-use constant; leave it unless it is exported for tests.
- `MechanicalCheck.functions` and `check_id` are read only by tests (`tests/test_authoring_checks.py:267-299`, `tests/test_binding_declarations.py:997`). `guarantee` feeds review prompts. The vulture hits at `checks.py:2407,2409` are therefore test-only, not dead. Leave them.
- `bindings._setup_output_schema` (833-855) and `checks._setup_output_source_schema` (1875-1894) are both `tests-only` and are duplicates. C2-03 removes one copy.

## Lanes

| Lane | Findings | Order | Gate |
| --- | --- | --- | --- |
| A: dead test-only features | C2-01, C2-02, C2-06 | first; independent | `uv run pytest -q`, Ruff, replay gate PASS identical |
| B: checks/bindings validator | C2-03, C2-07, C2-08, C2-12 | after A (C2-02 touches checks.py) | replay gate; review diff of correction prompt text |
| C: binding_repair | C2-04 | independent of B unless C2-03 moves `_binding_source_schema` | replay gate |
| D: input_adapter schema-driven | C2-05 | after A (C2-06 touches input_adapter) | `tests/test_handoff_schema_cases.py`, producer expected-violations |
| E: small hygiene | C2-09, C2-11, C2-13, C2-14 | any time | pytest, Ruff |
| F: owner decision | C2-10 | needs answer first | pytest |

## Checked and rejected

- **Drop v3 handoff input and artifact-package-v3 writing.** The producer emits v4 only since `a8792ea1` (2026-10-07 18:47). However, the latest orch runs (for example `run-20261007T2329Z-s76r3-p77-klarna-r1-x`, which reuses a generate stage) still author v3 handoffs. The replay baselines (`runs/replay-baselines`, Phase 0 runs from 2026-10-01) are v3. Orch `artifact_package_runtime.py:19-29` reads both versions. Revisit after the replay corpus is re-recorded on v4.
- **Store the ownership tables (`input_adapter.py:45-104`) as vendored data.** The tables are byte-equal to producer `stpa/scenario_prod/handoff.py:116,159`, verified with a scratch compare. Moving them into the vendored kit needs a producer-side contract change first (mirror rule), so this is out of scope for the consumer alone.
- **Journal `_on_*` handlers, `cli._main`, and `cli.generate` (vulture).** These are dispatch and typer entry points, so the vulture hits are false positives.
- **`scripts/continuations/` and `scripts/fresh_trial/`.** These directories are empty and untracked, so git has nothing to delete. You can remove them locally.
- **`scripts/measure_call1_budget.py` (81 lines).** I first suspected a one-off script, but `README.md:477` documents it as a budget tool. It imports private names (`_context_budget_estimate`, `_CONTEXT_FRAMING_TOKEN_RESERVE`), so it breaks silently on renames. Keep it, or add a smoke test.
- **`replay_gate.py`, `replay-check.sh`, `quality.sh`, `gen_artifact_package_cases.py`.** CI, the docs, or `tests/test_artifact_package_cases.py:75` use each one.
- **package_io v3/v4 branch (`package_schema_version_for`, 56-63).** Both branches are needed while v3 is live.
- **`attack_shape.py` and `metadata_policy.py`.** Both are compact and rule-numbered. `_forged_reason` and `implicit_attack_shape` run only in tests, but they are contract rules and the v3 default. Keep them.
- **planted_item, condition_eval, condition_types, sequential_turns, plan_triggers, oracle_self_test, shape_gate, inventory, package_assembly.** Each private helper has an in-file caller, and each public function has a `src` caller. The `shape_gate` refusals run only in tests because the recordings contain no refused shapes; they are needed error paths. I found no dead code beyond C2-07 (condition_eval) and C2-12 (inventory).

## Out of slice

- `owner_scope` removal in `prompt_context.py` and `correction.py` (C2-01): C1/C3 lane.
- `cli.py:207` hard-codes `review_fill_context=True`. Check whether the parameter in the authoring orchestrator can become a constant (C1).
- The producer's ownership table copy and `_iter_strings` (producer lane).
- Comparing `condition_eval.py` with its producer counterpart, if one exists (producer lane).
- Re-recording the replay corpus on v4, which is a precondition for dropping v3 (orch).
