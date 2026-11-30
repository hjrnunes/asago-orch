# P8: producer acceptance layer and test-suite volume

Slice `P8-producer-tests`. This is a read-only review of the producer `asago-scenario-generator` at HEAD `04bdee66`. I changed no tracked file. I regenerated `build/acceptance/` (gitignored) with `./scripts/acceptance.sh`, and wrote scratch data and coverage files under `/tmp/asago-refactor-review/scratch/P8-producer-tests/`.

Paths are relative to the producer root unless they start with `/`. Numbers are labeled **measured** (counted with `wc`, AST scans, registry resolution, or coverage) or **estimated** (based on a measured base, with the reasoning stated).

## 1. Bottom line

The acceptance layer is the lever. The executed acceptance suite reaches only **13 source statements that the unit suite does not also execute** (measured with line coverage; 57 under the strictest attribution, see P8-01). The layer costs 39.3k lines: 31.9k of Python and 7.4k of Gherkin.

| Option | Test lines cut | Test-side lines after | Test : source ratio |
| --- | --- | --- | --- |
| Today | — | 162.1k | 1.75 : 1 |
| A: retire the acceptance layer (P8-01) and apply the unit-test items (P8-08 to P8-10) | **about 44k** (estimated) | about 118k | about 1.28 : 1 |
| B: keep Gherkin as the SwarmForge specification and apply P8-02 to P8-10 | **about 11.5k** (estimated) | about 150.6k | about 1.63 : 1 |

Today's ratio uses 92,417 lines of `src/**/*.py` (measured) against test-side code of 162,108 lines (measured): `tests/` 122,781, `acceptance/` 31,918 and `features/` 7,409. `tests/` alone is 1.33 : 1. The "after" ratios hold the source size fixed. Source-slice proposals from the other reviewers change the denominator.

The biggest levers:

1. **Retire the acceptance layer (P8-01, about 42k lines).** Line coverage shows the acceptance suite adds almost nothing that the unit suite does not run. The cost is a process decision: `docs/development/swarmforge.md:40-53` makes `features/` the committed specification of the SwarmForge pipeline.
2. **If Gherkin stays, retire the 20 features whose scenario IDs already name unit tests (P8-02, about 5.9k lines).** Lane t-acc-b already applied this principle to six features.

Without any process decision, the safest batch is P8-03 to P8-07 (about 3.9k lines). It is mechanical and low risk. P8-03 also fixes a correctness gap: 10 scenarios pass without asserting anything.

## 2. Status of the 2026-10-07 review, sections 3 and 4

Wave 3 landed most of the mechanical items. Lanes t-acc-a and t-acc-b cut `acceptance/runtime_features/` from 38,547 to 27,876 lines, and `acceptance/*.py` from 6,268 to 4,042 (measured).

### 2.1 Section 3: acceptance layer

| Item | Status | Current measurement |
| --- | --- | --- |
| 3.1 Baseline | Shrunk | `acceptance/*.py` 4,042; `runtime_shared.py` 2,360 → 1,571; `framework_contracts*.py` 1,519 → 0; handlers 1,462 → 1,064 step functions (1,177 `@step` decorators, 1,432 published patterns); scenarios 842 → 728 executed (729 headers in 86 feature files); distinct step texts 2,321 → 1,901; Gherkin 8.5k → 7,409 lines. Suite: 86 generated tests pass in 14.6 s. |
| 3.2 Registration boilerplate | **Landed** (`c0eaac90`, `d886ad16`: `StepTable` and `@step` in definition order) | `"""Handle: ..."""` docstrings 971 → 23. Remaining: three modules still register through tuple tables (285 lines, P8-04). 690 handlers keep a three-line signature (1,310 extra lines, P8-04). |
| 3.3 Near-duplicate handlers | **Partly landed** (`5675e45b`) | Literal-masked duplicates: 154 handlers and 1,012 lines → 69 and 473. Identifier-masked: 277 and 1,964 → 154 and 1,134. The 52 no-op handlers became one `generic_steps.noop` with a 61-pattern table, `acceptance/runtime_features/noop_steps.py` (81 lines). One no-op handler is left: `acceptance/runtime_features/sp1_revision.py:257-261`. See P8-03 and P8-05. |
| 3.4 Features that repeat unit tests | **Landed for the six named** (`29386da7`; ports in `894adfeb`, `3218085a`, `ccbe3e9c`, `dcfd605f`) | All six feature files are gone. 20 more features meet the same bar (P8-02). |
| 3.5 Framework and history features | **Landed** (`87a9ab38`, `b7743c54`) | All eight features retired; `framework_contracts*.py` deleted; `shadow_cleanup.py` 778 → 34. Remaining: the three prompt-fix features `sp1_prompt_bug_fixes` (119 lines), `sp1_prompt_quality_fixes` (150) and `stpa_prompt_quality_audit_corrections` (38, plus 325 lines of handlers only it uses). They overlap `tests/stpa/test_sp1_prompt_bug_fixes.py` (221) and `tests/stpa/test_sp1_prompt_quality.py` (322). |
| 3.6 Inline literals and drifted fixtures | **Landed** (`495adbfe` hub removed, `9d789782` shared `tests/fixtures/sp1`, `4190e91d` one `MockLLMClient`) | `runtime_shared.py` still duplicates unit-test builders (P8-08). |
| 3.7 Mutation stamps, `acceptance/qa/`, pytest-bdd | **Not done** | Stamps remain in 40 feature files: 159 lines, 51 KB; 7 contain `"scenarios":[]` (P8-07). `acceptance/qa/` holds only untracked `__pycache__` folders, so there is nothing to commit; delete them locally. pytest-bdd is not adopted; P8-01 supersedes that idea. |

### 2.2 Section 4: unit tests

| Item | Status | Current measurement |
| --- | --- | --- |
| 4.1 Shared builders and fakes | **Partly landed** (`58ab6ecc`, `23d0acc2`, `2fe51bb1`, `778bbe2a`) | Builders moved into 37 `tests/helpers/*.py` modules (4,510 lines). Most are "one helper per origin" and have one or two consumers, so copies were moved but not merged. Definitions now (copies, was): `_make_cs` 8 (10), `_make_control_structure` 9 (8–9), `_make_loss_analysis` 9 (8–9), `_make_scenario_spec` 7 (6), `_valid_coordination_analysis_dict` 3 (3), `_setup_mock_client` 4 (4), `_make_resp` 8 (5), `_risk_cards` 0 (4, landed), `_make_capability_profile` 2 (3). Inline `calls.jsonl` parsing 36 → 9. `def complete(self` in tests: 50 occurrences. Imports from test modules: 11, none from `test_obligation_aware_stpa`. `tests/conftest.py` still holds one fixture; the `resolver` fixture is still defined 3 times. See P8-08. |
| 4.2 Attack-pattern catalog files | **Landed** (`53291e1c`) | The five files (3,047 lines) became `tests/test_attack_pattern_catalog_invariants.py` (690) plus 692 lines of YAML in `tests/fixtures/attack_pattern_expectations/`. `reviewed_linkage_decisions.py` is now YAML. |
| 4.3 Import-rule tests | **Landed** (`9fbc7e24`) | `tests/stpa/test_architecture.py` 1,368 → 615; the five top-level `*_architecture.py` files are gone; `tests/test_import_rules.py` is 754. import-linter is not adopted. One leftover: `tests/helpers/architecture.py` (27 lines) has no importer (P8-06). |
| 4.4 hardening/property/mutation/batchN files | **Landed** (`8912858b`, `cf600cfb`, `978b20d2`, `a6e29d30`, `65ec2649`, `4d4dfbaa`, `c56b92ce`) | All listed files are merged. Cosmetic leftovers in `tests/stpa/`: 151 single-test classes and 462 banner-comment lines (P8-10). |
| 4.5 Parametrize candidates | **Mostly landed** (`ea83644a`, `e697ae79`, `7e8fb153`, `58b9858e`, `89e91ba6`, `d5dea431`, `49a4fc8e`, `c847f760`) | A literal-masked AST scan of all test functions finds only 32 redundant tests (354 lines), so the parametrize seam is nearly exhausted. `tests/stpa/test_loss_analysis_gates.py` (2,974 lines, 87 tests, one `parametrize`) is the largest unconverted file. |
| 4.6 Removed-feature tests | **Landed** (`300d7179`) | `tests/test_removed_surfaces.py` (195). |

## 3. Summary of new findings

| ID | Title | Files | Est. LOC cut | Risk |
| --- | --- | --- | --- | --- |
| P8-01 | Retire the acceptance layer; the unit suite already executes all but 13–57 of its statements | `acceptance/`, `features/`, `tests/stpa/test_acceptance_*.py` and handler tests, `scripts/acceptance.sh`, `scripts/verify_acceptance_fresh.sh`, `scripts/check_acceptance_hygiene.py`, CI `acceptance` job | about 42.2k (measured 42.3k removed, about 150 added) | High: process decision; assertion-level equivalence is not proven |
| P8-02 | (If Gherkin stays) retire 20 features whose scenario IDs name unit tests | 20 features, their handlers, part of `runtime_shared.py` | about 5.9k (1,822 measured Gherkin, 3,799 measured handlers, about 300 estimated helpers) | Medium: per-scenario check needed for the 2–3 unmirrored scenarios |
| P8-03 | Delete no-op steps; 10 scenarios assert nothing | `noop_steps.py`, 50 feature files | about 185 (measured) | Low: removes vacuous checks; no coverage change |
| P8-04 | One-line handler signatures; convert the last three tuple-registration tables | `acceptance/runtime_features/*.py` | about 1,400 (1,310 measured, about 100 estimated) | Low: formatting only |
| P8-05 | Merge the remaining near-duplicate handlers | `sp3.py`, `synthesis_prompt_contracts.py`, `sp1.py`, `sp1_revision.py`, `models.py`, others | about 600 (estimated from 473 and 1,134 measured) | Low |
| P8-06 | Slim the acceptance infrastructure: one mutation adapter, no generated-tree metadata validators, no compatibility shims, no tests of test handlers, no dead scripts | `runner_adapter.py`, `runner_protocol.py`, `snapshot.py`, `generate_entrypoints.py`, `acceptance_runtime.py`, `registry.py`, `tests/stpa/test_acceptance_*`, `tests/stpa/test_sp3_072o_handlers.py`, `tests/stpa/check_acceptance_guards_adversarial.py`, `tests/helpers/architecture.py` | about 1,530 (about 1,110 measured, about 420 estimated) | Low to medium: the mutation adapter choice affects the SwarmForge hardener |
| P8-07 | Move or drop the mutation-stamp headers in 40 features | `features/*.feature` | 159 (measured) | Low |
| P8-08 | Merge the duplicated builders that t-unit-p4 only relocated | `tests/helpers/*.py`, 149 inline builders in test files, `acceptance/runtime_shared.py` | about 1,200 (estimated; 864 lines are exact-shape duplicates, measured) | Medium: some tests assert builder-specific IDs |
| P8-09 | Merge the two Stage 2 Call 3 test files and their drifted helpers | `tests/stpa/test_sp1_connection_set_merge.py`, `tests/stpa/test_sp1_control_structure.py`, two helpers | about 200 (estimated) | Low |
| P8-10 | Unwrap single-test classes and drop banner comments in `tests/stpa/` | 151 classes, 462 banner lines | about 700 (estimated) | Low: cosmetic |

Overlaps: P8-01 subsumes P8-02 to P8-07. P8-02 overlaps P8-04 and P8-05 by about 400 lines; the option B total in section 1 subtracts that overlap.

## 4. Findings

### P8-01: Retire the acceptance layer (high yield, high risk)

**Evidence (measured):**

- I ran the generated acceptance suite (`build/acceptance/generated`, 86 tests) and the unit suite (`tests/`, 6,187 passed, 3 skipped) under coverage of `src/asago_scenario_generator`.
- The unit suite executes 30,019 of 31,377 statements (95.7%). The acceptance suite executes 21,633 (68.9%).
- Only **13 statements** run under acceptance and not under the unit suite:
  - `stpa/system_model/critic.py:249-250,264,1043,1059`
  - `pipeline/synthesis_consideration.py:76-78`
  - `stpa/system_model/loss_analysis.py:266,269`
  - `pipeline/obligation_planner.py:589`
  - `stpa/models/control_structure.py:612`
  - `stpa/scenario_prod/stage5/assemble.py:276`

  These are error and fallback branches: an unknown nested field, a carried-forward PM value, a failed local revision, a duplicate request-local handle, an empty catalog, an effect-kind normalization and a missing unsafe outcome.
- **Strict attribution.** Some unit tests import `acceptance_runtime` or call handlers directly, which could inflate unit coverage. A per-test-context run that removes every acceptance-framework unit test raises the count to 57 statements. The 57 is an upper bound, because import-time lines carry no test context.
- **Mirroring.** 264 of 729 scenario headers carry an ID that a unit test names in its name or docstring (`/tmp/asago-refactor-review/scratch/P8-producer-tests/mirrors.txt`).

**What retirement removes:**

| Part | Lines |
| --- | --- |
| `acceptance/`, except `fixture_adapters.py` (167 lines; `tests/stpa/sp1_helpers.py` and `tests/stpa/test_stage1a_truncation_recovery.py` import it, so move it to `tests/helpers/`) | 31,751 |
| `features/` | 7,409 |
| Unit tests of the acceptance machinery: `tests/stpa/test_acceptance_*.py` (9 files), `test_named_fixture_handlers.py`, `test_sp1_shared_fixtures.py`, `test_sp3_072o_handlers.py`, `check_acceptance_guards_adversarial.py` | 2,918 |
| Scripts: `scripts/acceptance.sh` (25), `scripts/verify_acceptance_fresh.sh` (99), `scripts/check_acceptance_hygiene.py` (126) | 250 |
| CI configuration | The `acceptance` job at `.github/workflows/ci.yml:29-47`, the babashka setup and the pinned Acceptance-Pipeline-Specification checkout |

Add about 150 lines of unit tests that pin the 13 statements (or all 57). The net is about 42.2k lines.

**Proposal:** treat retirement as a decision, not a cleanup.

1. Port the branches listed above into unit tests first.
2. Delete the layer.
3. Update `CLAUDE.md` (the "Acceptance behavior" row), `docs/development/swarmforge.md:40-69` and the hardener prompts that call `gherkin-mutator`.
4. If the SwarmForge specifier role still wants examples, keep them as issue text or as docstrings on unit tests; the scenario-ID docstrings already serve that role.

**Risk: high.**

- Line coverage is not assertion coverage. A handler can assert an outcome that no unit test asserts. I did not run mutation testing to compare assertion strength. A cheap next check is `scripts/differential-mutation.sh` on two or three modules, run once with the acceptance suite and once without it.
- The layer is the SwarmForge specification format, and the Gherkin mutation workflow depends on it.

**Coverage impact:** line coverage drops by at most 13–57 statements until the ports land, and by zero after.

### P8-02: Retire 20 features whose scenario IDs name unit tests (if Gherkin stays)

**Evidence (measured):** In each of these features, at least 80% of the scenario IDs appear in a unit test's name or docstring. "Handler lines" counts lines of handlers that only these features use, and splits shared handlers by usage.

| Feature | Scenarios mirrored | Unit mirror | Feature lines | Handler lines |
| --- | --- | --- | --- | --- |
| `stpa_infrastructure` | 24/24 | `tests/stpa/test_infra_llm.py`, `test_infra_manifest.py`, others | 151 | 481 |
| `sp1_critic_id_sanitization` | 9/9 | `tests/stpa/test_critic_id_sanitization.py` | 95 | 362 |
| `sp1_id_namespace_validation` | 7/8 | `tests/stpa/test_sp1_id_namespace.py` | 99 | 335 |
| `sp1_orphan_pm_repair` | 10/10 | `tests/stpa/test_orphan_pm_repair.py` | 83 | 304 |
| `sp2_slot_creation` | 11/11 | `tests/stpa/test_sp2_slot_creation.py` | 113 | 257 |
| `sp1_control_structure_derivation` | 15/16 | `tests/stpa/test_sp1_control_structure.py` | 159 | 256 |
| `sp1_merge_fallback_sanitize` | 9/10 | `tests/stpa/test_merge_fallback_sanitize.py` | 144 | 212 |
| `stpa_execution_projection_production_wiring` | 3/3 | `tests/stpa/test_stpa_production_wiring.py:139,199,237` | 39 | 212 |
| `sp1_kc_subcode_display` | 6/6 | `tests/stpa/test_sp1_kc_display.py` | 49 | 172 |
| `sp1_graceful_degradation_stage_error` | 8/8 | `tests/stpa/test_sp1_graceful_degradation.py` | 110 | 171 |
| `sp1_run_orchestration` | 14/15 | `tests/stpa/test_sp1_run.py` | 159 | 155 |
| `sp1_revision_delta` | 14/14 | `tests/stpa/test_revision_delta.py` | 141 | 146 |
| `stage6_jpkw_gherkin_structured_output` | 4/4 | `tests/stpa/test_stage6_output_quality.py` | 54 | 144 |
| `sp1_completeness_critic` | 12/12 | `tests/stpa/test_sp1_critic.py` | 101 | 140 |
| `sp1_solution_neutrality` | 6/6 | `tests/stpa/test_sp1_heuristics.py` | 71 | 113 |
| `sp1_graceful_degradation_recoverable` | 7/7 | `tests/stpa/test_sp1_graceful_degradation.py` | 84 | 77 |
| `sp1_minitems_constraints` | 4/4 | `tests/stpa/test_sp1_minitems_constraints.py` | 52 | 74 |
| `parallel_sp1_compatibility` | 4/4 | `tests/stpa/test_parallel_llm.py` | 47 | 73 |
| `parallel_max_workers_config` | 3/3 | `tests/stpa/test_parallel_llm.py` | 32 | 67 |
| `sp2_na_quality` | 3/3 | `tests/stpa/test_sp2_na_quality.py` | 39 | 48 |
| **Total** | | | **1,822** | **3,799** |

I hand-checked four pairs and found the same fixture and the same assertion in each:

- `SP1-PMFB-04`: `features/sp1_orphan_pm_repair.feature:22-25` and `tests/stpa/test_orphan_pm_repair.py:142-153`.
- `SP1-CRITIC-03`: `features/sp1_completeness_critic.feature` and `tests/stpa/test_sp1_critic.py:161-171`.
- `SP1-RUN-03`: `features/sp1_run_orchestration.feature` and `tests/stpa/test_sp1_run.py:433-443`.
- `InfraLLM-01..07`: `tests/stpa/test_infra_llm.py:1,35,63`.

Partly mirrored features can lose their mirrored scenarios individually: `sp3_eval_metrics` 12/17, `sp2_catalog_enrichment` 11/15, `sp1_structural_heuristics` 7/9, `sp1_revision` 5/8, `envelope_8b06_consumer_hints` 8/17, `sp3_validators` 8/15. A further candidate without IDs is `taxonomy_obligation_planner` (180 Gherkin lines, 788 handler lines, plus `acceptance/runtime_obligation_fixture.py`, 217 lines). Its 16 scenario titles match test names in `tests/test_obligation_planner.py` and `tests/test_obligation_planner_contract.py`, for example "rejects a stale qualification facts digest" and `test_qualification_fact_set_uses_framed_digest_and_rejects_mismatch` at `:505`. That match is by title only, so verify each scenario before retiring it.

**Proposal:** follow the t-acc-b pattern. Port any unmirrored scenario (for example, the 16th scenario of `sp1_control_structure_derivation`), then delete the feature and the handlers only it uses. Then delete the `runtime_shared.py` builders that lose their last caller.

**Risk: medium.** Coverage loss: none for the mirrored scenarios (see P8-01).

### P8-03: Delete no-op steps; 10 scenarios assert nothing (correctness)

**Evidence (measured):**

- `acceptance/runtime_features/noop_steps.py:1-81` maps 61 patterns to `generic_steps.noop` (`acceptance/generic_steps.py:14-16`, which returns `True, ""`).
- 101 Gherkin step lines in 50 feature files resolve to that no-op. 24 of them are `Then` assertions, for example "Then no LLM calls are made" and "Then the pipeline does not raise an exception".
- In **10 scenarios every `Then` step is a no-op**, so each scenario passes no matter what the code does:

  | Feature | Vacuous scenarios |
  | --- | --- |
  | `parallel_sp1_compatibility` | `ParallelSP1-05` (`features/parallel_sp1_compatibility.feature:40-47`) |
  | `sp1_revision` | `SP1-REV-03` |
  | `sp1_run_orchestration` | `SP1-RUN-14` |
  | `sp2_catalog_enrichment` | `SP2-CAT-12` |
  | `sp2_slot_creation` | `SP2-SLOT-08` (`features/sp2_slot_creation.feature:90-93`) |
  | `sp3_coverage_gaps` | `SP3-COV-10` |
  | `sp3_eval_metrics` | `SP3-EVAL-15` |
  | `sp3_run_orchestration` | `SP3-RUN-02`, `SP3-RUN-11`, `SP3-RUN-18` |

- One more no-op handler remains outside the table: `_h_gd_pipeline_no_crash` at `acceptance/runtime_features/sp1_revision.py:257-261`.
- Dead registrations are nearly gone: 3 handlers and 5 patterns match no step (`acceptance_refresh_coordination._h_ar_sp1_assembly_error`, `_h_ar_model_field`, `stpa_adversary_record._h_materialized_adversary`, and 2 no-op patterns). Remove them in the same change.

**Proposal:**

1. Delete the 10 vacuous scenarios. Where the claim matters ("no LLM calls"), the unit mirror already pins it; `tests/stpa/test_sp2_slot_creation.py:323` covers `SP2-SLOT-08`.
2. Delete the no-op `Given` and `And` lines from the remaining scenarios.
3. Delete `noop_steps.py`, `generic_steps.noop` and the dead handlers.

**Saving:** about 185 lines (measured: 101 Gherkin + 81 + 5), plus the vacuous scenario bodies.

**Risk: low.** No coverage drops, because these steps assert nothing.

### P8-04: One-line handler signatures and the last tuple-registration tables

**Evidence (measured):** 690 handlers use the three-line form below, which costs 1,310 extra lines:

```text
def _h_x(
    world: World, text: str, examples: dict
) -> tuple[bool, str]:
```

An example is at `acceptance/runtime_features/sp1.py:134-136`. Shortened to `def _h_x(world, text, examples):`, none of the 690 exceeds Ruff's default 88-character limit (measured). Newer modules already use the short untyped form, for example `acceptance/runtime_features/stpa_target_observations.py`. No type checker runs over `acceptance/` (`scripts/quality.sh` runs Ruff only).

Three modules still register through tuple tables instead of `@step`:

- `acceptance/runtime_features/taxonomy_obligation_planner.py:1346-1540`
- `acceptance/runtime_features/prompt_contract_recovery.py:296-328`
- `acceptance/runtime_features/stpa_semantic_review.py:574-630`

Together they total 285 lines.

**Proposal:** drop the annotations, or annotate the decorator instead, and convert the three tables to `@step`. Also drop the 23 remaining `"""Handle: ..."""` docstrings.

**Saving:** about 1,400 lines.

**Risk: low.** This is formatting only; check that `find_pattern_conflicts` and registration order stay identical.

### P8-05: Merge the remaining near-duplicate handlers

**Evidence (measured):** I masked literals and grouped handler bodies by AST shape. The scan found 43 groups with 69 redundant handlers (473 lines). Masking identifiers too finds 75 groups with 154 redundant handlers (1,134 lines). The largest groups:

| Group | Handlers |
| --- | --- |
| "Artifact file exists" | `sp3.py:1755,1785,1797,1827` |
| Outcome flags | Six in `synthesis_prompt_contracts.py:1767-1813` |
| Sanitize and repair ordering | Four in `sp1_revision.py:3694,3703,4048,4057` |
| "LLM returns valid responses" variants | Five in `sp1.py:1367,1833,1841,1849,1857` |
| "Call-log success is false" | Three in `sp1_revision.py:265,487,569` |
| "Validation succeeds" | `foundation.py:333`, `sp3.py:711`, `stage2.py:398` |
| Optional enrichment fields | `models.py:184,199` |
| Attack-tree tools | `models.py:616,628` |

**Proposal:** apply the `generic_steps` factories (`world_present`, `llm_raises`) or add one parametrized handler per group.

**Saving:** about 600 lines (estimated: all of the 473, plus about a quarter of the identifier-masked remainder). Run this after P8-02 so that no effort goes into handlers that are about to be retired.

**Risk: low.**

### P8-06: Slim the acceptance infrastructure

**Which tools CI or `scripts/acceptance.sh` uses (measured from imports):**

| Module | Lines | Used by | Classification |
| --- | --- | --- | --- |
| `refresh_snapshot.py` | 159 | `scripts/acceptance.sh:23`, `scripts/verify_acceptance_fresh.sh` | CI path |
| `generate_entrypoints.py` | 135 | `refresh_snapshot.py:13` | CI path |
| `snapshot.py` | 408 | `refresh_snapshot.py`, `generate_entrypoints.py`; most validators only by tests | CI path, partly test-only |
| `acceptance_runtime.py`, `lifecycle.py`, `registry.py`, `runtime_world.py`, `runtime_manifest.py` | 286, 82, 295, 128, 93 | Generated tests | CI path (the engine) |
| `gherkin_mutation_runner.py` | 191 | Only `docs/development/swarmforge.md:111-114`; no test, script or CI reference | SwarmForge hardener tooling |
| `runner_adapter.py` + `runner_protocol.py` | 41 + 193 | Only `tests/stpa/test_acceptance_runner_adapter.py` (130) and `test_acceptance_framework_seams.py` | SwarmForge tooling; a **second adapter for the same `gherkin-mutator` protocol** |

**Problems and proposals:**

1. **Two mutation-runner adapters (measured: 364 lines removable).** `runner_protocol.run_mutation_job` (`acceptance/runner_protocol.py:122-151`) runs `acceptance_runtime.py <mutated IR>` directly, so it never touches the shared IR. `gherkin_mutation_runner.py:55-89` builds a scratch mirror of the whole repository only because it runs the generated test, and the generated test hard-codes its IR path. The scratch mirror does have one real use: `_derive_feature_tag` (`acceptance/acceptance_runtime.py:128-142`) derives the handler scope from the IR file name, which a mutated IR in a temporary directory loses. Keep one adapter. Either keep `gherkin_mutation_runner.py` and delete `runner_adapter.py`, `runner_protocol.py` and their test, or keep the direct-IR adapter and pass the feature tag explicitly. Both options are 150–200 lines smaller than today.
2. **Generated-tree validators and metadata that nothing reads (estimated: about 270 lines).** `snapshot.validate_snapshot` and its helpers (`acceptance/snapshot.py:149-239`, `:257-408`) are called only from `tests/stpa/test_acceptance_snapshot.py:312-333`. So is the metadata JSON that `generate_entrypoints.py:108-122` writes to `build/acceptance/generated/metadata/`. The build tree is disposable and regenerated on every run (`refresh_snapshot.py:130-135` already removes orphans). Keep `validate_committed_snapshot` and `find_step_data_tables` (`snapshot.py:119-147`, `:241-255`), which guard committed files. Move them into `scripts/check_acceptance_hygiene.py`.
3. **Compatibility shims (estimated: about 150 lines with their tests).**
   - `acceptance_runtime._set_feature`, `_track_registration`, `_register`, `_register_first` and `_publish` (`acceptance/acceptance_runtime.py:36-75`), and the delegating `_h_rev_revision_run` and `_h_sp1_rev_run` (`:249-257`). Only `tests/stpa/test_acceptance_runtime_registry.py` and `check_acceptance_guards_adversarial.py` use them; `critic_revision_fix.py:840` mentions `_register_first` only in a docstring.
   - `RegistrationAPI.install_handlers` (`acceptance/registry.py:153-160`), a documented no-op.
   - `refresh_snapshot._project_root` (`acceptance/refresh_snapshot.py:23-25`), a "compatibility wrapper".
4. **Unit tests of test handlers (measured: 554 lines).**
   - `tests/stpa/test_acceptance_refresh_handlers.py` (398).
   - `tests/stpa/test_sp3_072o_handlers.py` (107). Its docstring says it exists to kill mutation survivors in acceptance handlers, yet `scripts/check_acceptance_hygiene.py:8` forbids mutation runs on `acceptance/`.
   - `tests/stpa/test_named_fixture_handlers.py` (49).

   These test test code and add no product coverage. Delete them.
5. **Dead files (measured: 190 lines).**
   - `tests/stpa/check_acceptance_guards_adversarial.py` (163) is a manual script. No `test_` prefix means pytest never collects it, and no script or CI job runs it.
   - `tests/helpers/architecture.py` (27) has no importer since `9fbc7e24`.

**Saving:** about 1,530 lines in total.

**Risk:** low, except item 1 (medium), because the SwarmForge hardener calls the adapter. Product coverage is unchanged.

### P8-07: Mutation-stamp headers in 40 feature files

**Evidence (measured):** 40 feature files start with a `# mutation-stamp:` line and an embedded JSON manifest (`# acceptance-mutation-manifest-begin`), for example `features/calls_html_rendering.feature:1-3`. Together they hold 159 lines and 51 KB; 7 have `"scenarios":[]`. Both `.factory/droids/hardender.md:24` ("do not write mutation manifests or timestamps into committed feature files") and `scripts/differential-mutation.sh` (`--manifest-file` sidecars) already forbid embedding.

**Proposal:** delete the headers, or move them to sidecars under the mutation workspace.

**Saving:** 159 lines.

**Risk: low.** The headers are comments, so execution is unchanged.

### P8-08: Merge the duplicated builders that t-unit-p4 only relocated

**Evidence (measured):**

- `tests/helpers/` has 37 modules (4,510 lines). Lane `58ab6ecc` created "one helper per origin", so 13 modules serve only one or two test files.
- The modules carry drifted copies of each other. For example, `tests/helpers/sp1_connection_set_merge.py:14-35` and `tests/helpers/sp1_control_structure.py:14-40` both define `_make_loss_analysis` and `_valid_requirement_set_dict`, with different descriptions and hazard counts.
- A literal-masked AST scan of non-test functions across `tests/` and `acceptance/` finds 37 cross-file groups with 53 redundant functions (864 lines). Examples:
  - `_make_loss_analysis` ×5: `tests/helpers/sp3_coverage.py:14`, `tests/helpers/sp3_run.py:20`, `tests/stpa/test_klarna_trace_contract.py:30`, `tests/stpa/test_sp2_slot_filling.py:105`, `tests/stpa/test_sp3_validators.py:44`.
  - `acceptance/runtime_shared.py:1428` `_sp3_semantics_wire` duplicates `tests/helpers/sp3_run.py:71`.
  - `acceptance/runtime_shared.py:138` `_make_minimal_loss_analysis` duplicates `tests/stpa/helpers.py:43`.
  - `acceptance/runtime_shared.py:876` `_gd_read_calls` duplicates `tests/helpers/calls_log.py:9`.
  - `tests/stpa/test_sp1_connection_set_merge.py:156` and `tests/stpa/test_sp1_control_structure.py:247` define the same `_setup_mock_client`.
- 149 builder functions (3,668 lines) remain inline in test files. Names repeat: `_make_resp` ×8, `_make_cs` ×8, `_make_envelope` ×7, `_make_scenario_spec` ×7, `_make_control_structure` ×6.
- Four places define a fake `complete(...)` with the same shape: `tests/helpers/request_dispatch.py:28`, `tests/stpa/test_sp1_prompt_preflight.py:231`, `acceptance/runtime_features/prompt_audit_corrections.py:249`, `acceptance/runtime_features/synthesis_prompt_contracts.py:533`.

**Proposal:**

1. Group helpers by model instead of by origin: one `tests/helpers/stpa_builders.py` with keyword builders (`make_cs`, `make_resp`, `make_loss_analysis`, `make_scenario_spec`, `make_envelope`) and one `ScriptedClient`.
2. Delete the origin modules once their consumers migrate.
3. Point `acceptance/runtime_shared.py` at the same builders (it already imports `tests.stpa.sp1_helpers`), or skip this step if P8-01 lands.

**Saving:** about 1,200 lines (estimated: the 864 exact-shape lines plus about 10% of the 3,668 inline builder lines).

**Risk: medium.** Some tests assert IDs or descriptions that one builder variant produces, so migrate one file at a time.

### P8-09: Two test files for Stage 2 Call 3

**Evidence (measured):**

- `tests/stpa/test_sp1_connection_set_merge.py` (431 lines; its docstring says it "replaced the old ConnectionSet merge") and `tests/stpa/test_sp1_control_structure.py` (501) both drive the Stage 2 pipeline through Call 3.
- Three test pairs have identical AST shapes:
  - `test_connset_03` (`:234`) and `test_s2_10` (`:427`)
  - `test_connset_06` (`:256`) and `test_s2_11` (`:440`)
  - `test_connset_08` (`:303`) and `test_s2_12` (`:408`)
- Their helper modules are drifted copies (see P8-08).

**Proposal:** keep the `ConnSet` tests that are not duplicated (`:176`, `:202`, `:281`, `:327`, `:352`, `:375`), move them into `test_sp1_control_structure.py`, and merge the two helper modules.

**Saving:** about 200 lines (estimated).

**Risk: low.** Coverage is unchanged, because the pairs are identical.

### P8-10: Single-test classes and banner comments

**Evidence (measured):** `tests/stpa/` has 151 `Test*` classes that hold a single test, and 462 banner lines (`# ----` or `# ====`).

**Proposal:** unwrap the classes into module functions and drop the banners, together with any file you touch for P8-08.

**Saving:** about 700 lines (estimated at about 2 lines per class, plus the banners).

**Risk: low.** This is cosmetic, so do it opportunistically rather than as its own lane.

## 5. Suggested lanes

Each lane can merge on its own and changes no product code. Run lanes L1 to L3 only if you keep the Gherkin layer; L0 replaces them.

| Lane | Contents | Est. LOC | Depends on |
| --- | --- | --- | --- |
| L0 (decision) `t-acc-retire` | P8-01: port the 13–57 statements into unit tests, delete `acceptance/` and `features/`, the acceptance CI job, the scripts and the framework tests; update `CLAUDE.md` and `docs/development/swarmforge.md` | about −42.2k | Owner decision on SwarmForge Gherkin |
| L1 `t-acc-vacuous` | P8-03 and P8-07: delete no-op steps, the 10 vacuous scenarios, the dead handlers and the stamp headers | about −345 | None |
| L2 `t-acc-mirror2` | P8-02: retire the 20 mirrored features, then the per-scenario retirements in partly mirrored features | about −5.9k | None (do before L3) |
| L3 `t-acc-shape` | P8-04 and P8-05: one-line signatures, the last three tables, the near-duplicate merges | about −2.0k | After L2 |
| L4 `t-acc-infra` | P8-06: one mutation adapter, no generated-tree validators or metadata, no shims, no handler tests, dead files | about −1.5k | Agree the adapter choice with the SwarmForge hardener owner |
| L5 `t-unit-builders` | P8-08 and P8-09 (and P8-10 in touched files) | about −2.1k | None; if L0 lands, skip the `runtime_shared.py` part |

## 6. Checked and rejected; out-of-slice observations

### Checked and rejected

- **More parametrization of unit tests.** A literal-masked scan finds only 32 redundant test functions (354 lines). Lanes t-unit-p to t-unit-p4 already took the seam.
- **Moving inline literals to YAML.** There are 457 large literals of 15 or more lines (13,367 lines). Moving them relocates lines rather than removing them; only the duplicates in P8-08 are worth merging.
- **Deleting the private-helper tests in `tests/test_projected_candidates.py`** (3,006 lines, 70 private imports). A run without this file loses 92 statements that no other test executes, mostly error branches in `pipeline/projection_*.py`. The file pins real edge cases. Rewriting it through the public API would not cut lines. If a source slice removes projection code, its tests fall with it.
- **Deleting test files by unique line coverage.** 102 test files (27,161 lines) execute no source line that another test file misses. Most are property, contract or static-rule tests (`test_import_rules.py`, `test_attack_pattern_catalog_invariants.py`, the `*_property.py` files), whose value is in the assertions. Treat that list as a screening aid only (`/tmp/asago-refactor-review/scratch/P8-producer-tests/ctx_analysis.py`).
- **Converting phrase asserts into phrase tables** (607 `assert "<phrase>" in <prompt>` lines across `tests/` and `acceptance/`). This changes readability, not size; each assert becomes one table row.
- **Replacing the engine with pytest-bdd.** Most of the size is in the handlers, not the engine (4,042 lines of engine and builders against 27,876 of handlers), so P8-01 or P8-02 is the better lever.

### Out-of-slice observations

- `docs/development/swarmforge.md:67-69` says that some unit tests execute the generated acceptance entrypoints and fail without `build/acceptance/`. I found no unit test that reads `build/acceptance/`; the runtime tests write synthetic IR into `tmp_path`. The doc looks stale.
- Unit-suite wall time is 118 s with `-n 8` and coverage enabled; the acceptance suite takes 14.6 s.
- Scratch evidence, including the coverage databases `acc.coverage`, `unit.coverage`, `noproj.coverage` and `ctx.coverage`, the mirror table and the handler-usage maps, is in `/tmp/asago-refactor-review/scratch/P8-producer-tests/`.
