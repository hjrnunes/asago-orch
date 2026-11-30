# Test consolidation review (producer and consumer)

Scope: read-only review of the test code in the producer (`asago-scenario-generator` HEAD `36cf8455`) and the consumer (`asago-artifact-generator` HEAD `9baa154`), plus the contract seams they share with orch (HEAD `701ec9d`). The goal is to find tests to consolidate or drop, and code that data can replace. I changed no repository file. Six parallel read-only reviews produced the measurements; section 8 lists the claims I re-checked by hand. All other line counts are estimates, and no tests were run.

## 1. Bottom line

You can remove about 23,000–30,000 lines of test code without losing coverage. About two-thirds of that is in the producer's Gherkin acceptance layer, not in the unit tests.

| Area | Current lines | Estimated cut | Risk |
| --- | --- | --- | --- |
| Producer acceptance layer (`acceptance/`, `features/`) | 53k (44.8k Python, 8.5k Gherkin) | 13–20k | Low, except the feature-retirement decision (medium) |
| Producer `tests/stpa/` | 79k | about 5.2k | Low to medium |
| Producer top-level `tests/`, `tests/target_discovery/`, `tests/helpers/` | 41k | about 3k | Low to medium |
| Consumer `tests/` | 18.5k | about 1.1k | Low to medium |
| Cross-repo contract seams (producer, consumer, orch) | — | about 650, plus about 150 lines of `config/projects.yaml` | Low to medium |

For scale: the producer has about 175k lines of test-side code against 91k lines of source. The consumer has 18.5k test lines against 17.7k lines of source.

The review also found one correctness bug, described in section 2.

## 2. Bug: the consumer's handoff ownership check has drifted

The producer's ownership check rejects these fields and patterns; the consumer's copy does not:

- the keys `oracle_kind`, `oracle_observes` and `oracle_basis`;
- the `role_serialization` and `turn_array` prose patterns.

The producer also matches prose patterns against key names, while the consumer checks only string values.

| Repo | Location |
| --- | --- |
| Producer | `src/asago_scenario_generator/stpa/scenario_prod/handoff.py:101-160`, `:453-473` |
| Consumer | `src/asago_artifact_generator/input_adapter.py:637-704`, called at line 322 |

No test catches the drift. The only ownership cases are in `handoff-v1/invalid/` (4 files), and the consumer rejects v1 handoffs before it runs the ownership check. The consumer has no `artifact_design_field` or `prose_hiding` test.

**Fix:** in the producer, port the four v1 ownership cases into `handoff-v3/invalid/` with codes in `expected-violations.json`. Mirror them to the consumer. The consumer's existing loop at `tests/test_handoff_v3.py:67-73` then covers them with no new test code. Fix the consumer to match.

## 3. Producer acceptance layer

### 3.1 Baseline

- `acceptance/*.py` is 6,268 lines. `runtime_shared.py` makes up 2,360 of them and is mostly fixture builders plus a re-export hub. The `framework_contracts*.py` files add 1,519. The execution engine itself is about 2.4k lines.
- `acceptance/runtime_features/` is 38,547 lines: 1,462 handlers for 2,321 distinct step texts across 842 scenarios. That is about 46 lines of Python per scenario.
- The layer is still maintained: 178 commits touched `acceptance/` or `features/` between 2026-08-18 and 2026-10-07. Most recent commits are `refactor(acceptance)`; only 5 of the 24 commits to `features/` since 2026-09-15 are `feat`. CI runs `./scripts/acceptance.sh`.

### 3.2 Registration boilerplate (about 6.5k lines, low risk)

- The `register()` functions span 7,215 lines and hold 1,192 `api.register(pattern, handler, source_order=N)` blocks of about 5 lines each (for example `acceptance/runtime_features/sp1.py:5146-6497`).
- 971 handler docstrings have the form `"""Handle: <step text>"""` and only repeat the pattern.
- Multi-line handler signatures `(world: World, text: str, examples: dict) -> tuple[bool, str]` add about 3,300 lines.

**Proposal:** replace each block with a `@step(r"...")` decorator, or a per-module `STEPS = [(pattern, handler), ...]` table. Let definition order replace the hand-numbered `source_order` (`acceptance/registry.py:122-148`). Drop the echo docstrings. Afterwards, check that `find_pattern_conflicts` and first-match ordering behave the same.

### 3.3 Near-duplicate handlers (about 2–3k lines, low risk)

Grouping handlers by AST shape with literals masked gives 67 groups with 154 redundant handlers (1,012 lines). Masking identifiers too gives 108 groups with 277 redundant handlers (1,964 lines).

| Group | Examples |
| --- | --- |
| No-op steps (52 handlers that only `return True, ""`) | `models.py:128` `_h_enrichment_system_context_model_defined`, `sp3_prompt_remediation.py:100` `_h_mcp_modules` |
| "X validates" (13) | `_h_manifest_validated`, `_h_envelope_validated`, `_h_validate_cs` |
| "Validation fails or raises" (11) | spread across several modules |
| "LLM raises in stage X" (5) | `_h_gd_llm_exception_*`, `_h_crf_llm_*` |
| Pairs differing by one literal | `_h_sp2_ica_enum_consideration`/`_simple`, `_h_mp_load_profile`/`_custom`, `_h_topk_kwargs_has_*`, `_h_stage6_gherkin_{spec,raw}_field_type` |
| Template "contains" checks | 23 pattern variants serve 155 feature steps |

**Proposal:** one generic step per group, parametrized by a world key where the groups differ in which attribute they read. One step, `the {template} template contains "{text}"`, covers all template checks. Either collect no-op steps in one `NOOP_STEPS` list or delete them from the features, because they assert nothing.

### 3.4 Scenarios that repeat unit tests (4–8k lines, needs a decision)

| Feature | Scenarios | Unit-test mirror | Overlap |
| --- | --- | --- | --- |
| `sp1_revision_strip_empty` | 6 | `tests/stpa/test_revision_strip_empty.py:89-211` (`test_strip_01..06`) | 6/6, same IDs |
| `model_profiles` | 16 | `tests/stpa/test_model_profiles.py` (`test_mp01..mp16`) | about 13/16 |
| `loss_analysis_gates` | 10 | `tests/stpa/test_loss_analysis_gates.py` | 10/10; unit tests are stricter |
| `llm_helper_failure_defenses` | 12 | `tests/stpa/test_sp1_llm_helpers_hardening.py:356-582` | at least 7 by name |
| `sp1_id_renumbering` | 14 | three unit files with 29 tests | high |
| `sp1_revision_cmid_dedup` | 14 | `test_critic_revision_property.py`, `test_revision_delta.py`, `test_merge_fallback_sanitize.py` | about 50% |

Unit tests named after scenario IDs show the mirroring was deliberate. Retiring a feature and its handlers where a unit test already names the scenario saves about 3.3k handler lines and 700 feature lines for these six features alone.

This is a process decision, not a code cleanup: the features act as the SwarmForge pipeline's specification.

### 3.5 Features that test the framework or record history (about 3.5–4.5k lines, low risk)

| Feature | What it covers |
| --- | --- |
| `class-b-decisions` (11 scenarios) | History of which of two shadowed handlers was kept |
| `duplicate-assertion` | Already enforced at import by `registry.py` `track_registration` |
| `no-shadowing-invariant` | Already enforced by `find_pattern_conflicts` |
| `registration-priority` | Same registry behavior |
| `acceptance_framework_refactor` | Backed by `framework_contracts*.py` |
| `acceptance_hygiene_gate`, `acceptance_pipeline_preservation`, `clean_checkout_unit_independence` | Repository hygiene rather than product behavior |

Supporting code: `runtime_features/shadow_cleanup.py` (778 lines), `framework_contracts*.py` (1,519), the three hygiene and preservation modules (651), and the `_sc_*` helpers at `runtime_shared.py:2092-2150`. Eight files under `tests/stpa/` (1,847 lines: `test_acceptance_*.py`, `test_named_fixture_handlers.py`, `check_acceptance_guards_adversarial.py`) already test the same seams.

**Proposal:**

1. Retire `class-b-decisions` together with the `shadow_cleanup` handlers.
2. Fold `duplicate-assertion`, `no-shadowing-invariant` and `registration-priority` into `tests/stpa/test_acceptance_framework_seams.py`.
3. Turn the hygiene and CI-preservation features into a `scripts/quality.sh` or CI check.

Three more features are named after one-off fixes and assert only prompt substrings: `sp1_prompt_bug_fixes`, `sp1_prompt_quality_fixes` and `stpa_prompt_quality_audit_corrections`. Merge them into one prompt-contract table (section 6.2), or drop them as change detectors.

### 3.6 Inline literals and drifted fixtures (about 1–1.5k lines, low risk)

- 103 literals of 15 or more lines total 3,023 lines.
- `runtime_shared.py:2153-2360` is a 208-line `__all__` re-export hub. Delete it and import directly.
- `runtime_shared.py:760-1145` (`_sp1_valid_la_dict`, `_req_set`, `_resp_set`, `_critic_findings`) and `_SP1MockLLM` at `runtime_shared.py:484` duplicate `tests/stpa/sp1_helpers.py:299` (`MockLLMClient`) and `:538-796`. The copies have drifted: one loss-analysis dict has two losses and the other has three.

**Proposal:** move the canonical payloads into YAML under `tests/fixtures/sp1/`, load them from both layers, and share one mock client. Check the scenarios that depend on the extra loss records.

### 3.7 Other observations

- 55 features carry an embedded mutation-stamp header from `gherkin_mutation_runner.py`; 12 have `"scenarios":[]`. Move the stamps to sidecar files (`differential-mutation.sh --manifest-file` already supports this) or drop them.
- `acceptance/qa/` contains only `__pycache__` folders; its suites were deleted in `a867a8bd`.
- Replacing the engine with pytest-bdd would remove about 2.4k engine lines, 1.5k lines of `framework_contracts*`, 1.8k lines of framework tests, and the external Acceptance-Pipeline-Specification and babashka dependency in CI. It would cost a rewrite of the step-binding layer. Treat this as a separate, high-risk decision; most of the layer's size is in the handlers, not the engine.

## 4. Producer unit tests

Paths in this section are relative to the producer's `tests/` directory.

### 4.1 Shared builders and fakes (about 2.5k lines, low to medium risk)

Shared builders already exist in `stpa/helpers.py` (`make_minimal_loss_analysis`, `make_minimal_control_structure`, `make_scenario_spec`) and `stpa/sp1_helpers.py:636-770`, but most files define their own.

| Builder | Copies | Examples |
| --- | --- | --- |
| `_make_cs` | 10 | `stpa/test_sp3_coverage.py:51`, `stpa/test_sp3_eval_metrics.py:50`, `stpa/test_sp3_validators.py:50`, `stpa/test_revision_delta.py:50` |
| `_make_control_structure` | 8–9 | `stpa/test_scenario_spec.py:33`, `stpa/test_critic_id_sanitization.py:212`, `stpa/test_envelope_enrichment.py:55` |
| `_make_loss_analysis` | 8–9 | across `stpa/` |
| `_make_scenario_spec` | 6 | across `stpa/` |
| `_valid_coordination_analysis_dict` | 3 (231 lines) | `stpa/test_sp1_connection_set_merge.py:159`, `stpa/test_sp1_control_structure.py:205`, `stpa/test_sp1_merge_fallback.py:192` |
| `_setup_mock_client` | 4 | two identical copies at `stpa/test_sp1_connection_set_merge.py:235`, `stpa/test_sp1_control_structure.py:363` |
| `_make_resp` | 5 signatures | `stpa/test_revision_strip_empty.py:28`, `stpa/test_orphan_pm_repair.py:93`, `stpa/test_control_structure.py:72` |
| `_risk_cards` | 4 | two byte-identical copies at `stpa/test_duplicate_loss_hazard_references.py:57`, `stpa/test_evidence_stage_boundaries.py:35` |
| `_make_capability_profile` | 3 | `stpa/test_envelope_enrichment.py:96`, `stpa/test_envelope_enrichment_property.py:101`, `stpa/test_sp1_batch2_property.py:190` |
| LLM client fakes (`def complete(self`) | 25 | 13 in top-level files, 12 in `stpa/` |
| Interpreter fakes | 2 near-identical | `target_discovery/test_discovery.py:64`, `target_discovery/test_per_tool_verification.py:57` |

Further problems:

- Inline `calls.jsonl` parsing appears 36 times, 14 of them in `stpa/test_loss_analysis_gates.py`. `sp1_helpers.read_calls_jsonl` already does this.
- `test_projected_candidates.py:140-272` copies `helpers/projection_factory.py:30-175` with two small differences.
- Test modules double as helper libraries. There are 11 imports from `test_obligation_aware_stpa`, plus imports from `test_ica_hazard_verification`, `test_governance_*`, `test_target_realization` and others.
- `tests/conftest.py` holds one fixture. A module-scoped `resolver` fixture is declared in five catalog files and again as `bundled_resolver` in `test_taxonomy_pins.py:109`.

**Proposal:** keyword-driven builders in `tests/helpers/` (for example `make_cs(n_pm=1, feedback=...)`), one `ScriptedClient(responses)` that records prompts, and session-scoped catalog fixtures in `conftest.py`. Move fixed payloads such as `stpa/test_normal_authoring_wire.py:144-356` and `ITERATION20_RISK_IDS` (`stpa/test_loss_analysis_gates.py:70`) into YAML. Migrate builders one at a time, because some tests assert the exact IDs that a builder variant produces.

### 4.2 Attack-pattern catalog files (about 1,500 lines, medium risk)

Five files total 3,047 lines:

- `test_agentic_only_canonical_wave.py` (518)
- `test_atlas_derived_patterns.py` (895)
- `test_comms_human_supply_canonical.py` (445)
- `test_halluc_intent_canonical_chains.py` (765)
- `test_memory_tool_canonical_wave.py` (424)

Each file runs the same nine checks against its own YAML catalog: exact ID set, legacy keys removed, resolver validation, single ordered chain, attacker-controlled first step, terminal last step, produced-before-consumed references, provenance tiers, taxonomy pins, and digest recomputation. The digest checks add nothing, because `validate_attack_pattern` already raises on a mismatch (`src/asago_scenario_generator/models/attack_pattern_chain.py:740`). Large parts of the files are literal expectations, for example `test_atlas_derived_patterns.py:61-565`.

**Proposal:** write one `test_attack_pattern_catalog_invariants.py` (about 150 lines) parametrized over `data/taxonomies/attack-patterns/*.yaml`, with expectations in `tests/fixtures/attack_pattern_expectations/<catalog>.yaml`. Keep record-specific semantic tests such as `test_t907_*` and `TestAPTT1502Directionality`, about 30% of the content.

Also convert `fixtures/reviewed_linkage_decisions.py` (331 lines of dicts and constants, one consumer) to YAML. Fold the exact observation-kind counts pinned in `test_attack_pattern_linkage.py:203-220` into the same expectation files.

### 4.3 Import-rule tests (about 700 lines, low to medium risk)

- `stpa/test_architecture.py` (1,368 lines) has three near-identical import extractors (`:81`, `:375`, `:963`), three hand-listed `TestXNoImportCycles` classes (`:176`, `:436`, `:1056`), and about 20 tests of the shape "module M must not import set S".
- Five top-level `test_*_architecture.py` files (517 lines) copy the `_FORBIDDEN_IO_NEAR_PREFIXES` tuple four times.

**Proposal:** one `_internal_imports(path, prefix)` helper, `pkgutil.walk_packages` instead of hand-listed modules, and a rule table `(module, forbidden | allowed, reason)` driving one parametrized test. Alternatively, configure import-linter in `pyproject.toml`, which has no contracts today. Keep the bespoke AST tests: repair-pass ordering (`:538`), critic stitching (`:693`), `StageError` location (`:879`) and the `SafeLlmCall` exception tests.

### 4.4 Files split by "hardening", "property", "mutation" and "batchN" (about 1.5k lines, low risk)

| Family | Files | Proposal |
| --- | --- | --- |
| ID normalizer (`normalize_control_structure_payload`) | `stpa/test_sp1_id_renumbering.py`, `_hardening.py`, `_property.py`, `stpa/test_sp1_normalization_repairs.py`, `_property.py` (2,041 lines; five payload builders) | One example file, one property file, payloads in a shared JSON fixture (about 400 saved) |
| LLM helpers | `stpa/test_sp1_llm_helpers.py`, `_hardening.py`, `stpa/test_unvalidated_decode_property.py` | Share the test models and fake clients; retry gating is tested twice (about 250 saved) |
| Envelope enrichment | `stpa/test_envelope_enrichment.py`, `_property.py` | Remove duplicated backward-compatibility, unknown-zone, importability and determinism tests (about 150 saved) |
| Top-k extra body | `stpa/test_top_k_extra_body_property.py` (7 single-test classes), `stpa/test_llm_top_k_extra_body.py` | One property that checks the full kwargs shape (part of about 350 saved) |
| Mutation-kill tests | `stpa/test_sp1_mutation.py`, `_mutation_hardening.py` | Truth tables for `_needs_rag_probe`, `_needs_tool_probe` and `classify_entry_point`; drop `TestSP1RunResultDefault`, which checks a dataclass default (about 300 saved) |
| Calls HTML | `stpa/test_calls_html.py`, `stpa/test_calls_html_full_content.py` | Merge; two `_render` helpers (about 30 saved) |

Across `stpa/` there are also 103 test classes that hold a single test and 268 separator-banner lines. Files named after when they were written (`test_sp1_bugfix_property.py`, `test_sp1_batch3_property.py`) should move into the files for the units they cover.

### 4.5 Parametrize candidates (about 1.5k lines, low risk)

| Location | Shape |
| --- | --- |
| `stpa/test_revision_delta.py:1129-1515` (`TestCmDedup01`–`14`) | About 45 one-assertion tests that rebuild the same delta; collapse to about 5 scenario tests (about 260 saved). Keep the Airbnb and nested PM-collision regressions. |
| `stpa/test_revision_delta.py:767-980`, `:1516-1700` | Input/output pairs for `TestNextNumFrom`, `TestExtractNum`, `TestNextFreeCmId`, `TestIsResponsibilityEmpty` |
| `stpa/test_property.py:643-827` | 20 Hypothesis ID-format tests that differ only in model, field and strategy; also overlaps `stpa/test_loss_analysis.py:99-124` |
| `stpa/test_discriminating_condition.py` (`:567`, `:591`, `:706`, `:1564`, `:2119`, `:2282`) | Six "corrects then omits" tests |
| `stpa/test_stage1a_targeted_repair.py:699-900`, `:905-1150`, `:1410-1520` | Repair-rejection, channel-meaning and container-error tables; good YAML vector candidates |
| `stpa/test_loss_analysis_gates.py:210`, `:2286`, `:2347-2390`; `stpa/test_loss_analysis.py:126-193` | Subject-phrase, `applies_when` and provenance tables |
| `stpa/test_stated_rule_coverage.py:1376-1480` | Singular/plural and rejected-term cases; fold into the existing parametrize at `:1552` |
| `test_projected_candidates.py:1803-2950` | 108 tests with 2 parametrize uses; `test_references_for_kind_*`, `test_link_role_requirement_*`, `test_verify_*` families |
| `test_kcx_subcodes.py:268-315` | 10 one-line membership tests; one set-equality assertion replaces them |

### 4.6 Tests for removed features (about 60 lines, low risk)

`test_system_resource_map_compatibility.py`, `test_obligation_planner_compatibility.py` and `test_t7_final_lineage_wave.py` only assert that removed things stay absent. Merge them into one parametrized "removed surfaces" test. Keep `test_klarna_v22_ica_replay.py`, which replays fixtures still in use.

## 5. Consumer unit tests

Paths in this section are relative to the consumer's `tests/` directory.

### 5.1 Transport fakes inside the orchestration file (about 280 lines, low risk)

- `test_authoring_orchestration.py:921-1352` (about 430 lines) tests `PrivateModelAuthoringTransport`, not the orchestrator.
- That range defines `class FakeOpenAI` 9 times and `class FakeCompletions` 7 times; `test_dispatch_provenance.py` adds two more pairs.
- The same three transport arguments appear 22 times, and `openai.OpenAI` is monkeypatched 21 times.
- `test_openai_profile.py:29-58` already has reusable fakes.

**Proposal:** a `fake_openai(monkeypatch, responses)` fixture and a `_transport(**kw)` factory in `support.py`. Move lines 921-1352 into the transport test file. Merge the three service-tier tests at `test_openai_profile.py:251-320` into one table.

### 5.2 Binding repair and declarations (about 350 lines, low risk)

- `test_binding_repair_options.py` makes 23 calls of the shape `_render_correction_packet(*_context(cand, inv, rc, [Finding(...)]))`. A helper `_option_for(candidate, inventory, path, detail)` saves about 150 lines.
- Tests at `502-527`, `530-552`, `555-577` are 85–93% similar; so are `241-270`, `580-607` and `961-991`.
- In `test_binding_declarations.py`, tests at `302-327`, `341-377`, `380-414`, `421-442` and `456-481` all exercise companion-record fallback. They fit one table of (inventory change, selector, expected path or finding code).

### 5.3 Prompt digests and version pins (about 250 lines, medium risk)

- The same three SHA-256 values are pinned in `test_owner_scope_block.py:44-52` and `test_plan_contract_hazards.py:41-45`.
- Prompt versions are pinned again in `test_detection_wording.py:65-74`, `test_plan_contract_hazards.py:301-312` and `test_owner_scope_block.py:38-42`.
- 114 asserts across 22 files check that a phrase is or is not in `packet.user`.

**Proposal:** write each stage's rendered text to `tests/golden/prompts/<world>/<stage>.txt` with a `manifest.json` that maps stage to version. One test requires the version to change whenever the golden text changes. This replaces both digest tables and all version pins, and a failure shows a readable diff instead of a hash. Move fixed-phrase checks into a per-stage phrase table; `_REMOVED_MECHANISM` in `test_detection_wording.py` already follows that pattern.

### 5.4 Shared fixtures live in test modules (about 100 lines, plus about 350 moved to data)

- 35 modules import `_view`, `_inventory`, `_plan`, `_runtime_contract`, `_metadata` or `_framed` from other test modules, mainly `test_versioned_prompt_roles` (an EHR-summary example) and `test_versioned_authoring_wire` (a refund example).
- There are 8 `_inventory`, 6 `_view`, 6 `_plan` and 4 `_runtime_contract` definitions.
- `test_authoring_orchestration.py:65-136` re-declares the refund example with two small differences.
- The prompt-roles example loads `refund-bound.json` but declares a `summarize_for_ehr` inventory, so its view and inventory describe different scenarios.

**Proposal:** store each example as `tests/fixtures/worlds/{refund,ehr}.json`, with a `world(name, **overrides)` loader in `support.py` that returns deep copies.

### 5.5 Smaller items (about 230 lines, low risk)

- `_review` and `_finding` are defined in `test_stage_local_orchestration.py:29-50`, `test_review_scope.py:30-50` and `test_orchestrator_stage_edges.py:50`. Fake CLI transports repeat in `test_profile_bridge.py:186-204`, `:256-272` and `test_cross_run_budget_guard.py`. `_section` has 5 copies and `_codes` has 3.
- Near-duplicate pairs (77–92% similar): `test_versioned_authoring_wire.py:618-678` and `:526-550`, `test_context_guard_calibration.py:145-189`, `test_cross_run_budget_guard.py:69-132`, `test_authoring_journal.py:191-229`, `test_mechanical_check_summary.py:59-85`, `test_handoff_v3.py:121-132` and `:189-199`, `test_package_io.py:51-95`, `test_authoring_orchestration.py:780-826`.
- `test_authoring_orchestration.py` mixes five concerns: prompt rendering, plan and binding validation, orchestration, transport, and failure evidence. Its rendering and failure-evidence sections likely overlap `test_versioned_*` and `test_failure_evidence.py`. Split by concern, then delete overlapping cases after comparing their asserts. I did not count this saving.

## 6. Cross-cutting opportunities

### 6.1 Contract data as the shared seam

The tool-call-condition cases already work well: the consumer's `tests/test_condition_eval.py:22-50` runs all 437 evaluate and 128 validate cases. The other contracts are underused.

| Contract | Gap | Proposal | Saving |
| --- | --- | --- | --- |
| artifact-package-v3 (consumer owns, orch mirrors) | Schema only, no cases. Orch's `src/asago_orch/qualification/artifact_package_runtime.py` (505 lines) deliberately re-implements the reader, so orch `tests/qualification/test_artifact_package_runtime.py:146-498` and consumer `test_manifest_usage_counter.py`, `test_authoring_package_usage_normalization.py` hand-write the same policy cases. | Add `valid/`, `invalid/`, `expected-violations.json` and a metadata-policy case file. Both repos' tests run over them. Error strings differ, so the cases need stable codes. | Orch about 200–250, consumer about 100 |
| scenario-handoff v3 (producer owns) | Two invalid cases only. The consumer hand-mutates about 50 rejection cases in `tests/test_input_adapter.py:167-205`, `:280-470`. | Add schema-level cases as `handoff-v3/invalid/*.json`. The consumer must emit the producer's `schema_violation:<field>` codes, or the cases need a mapping. Promote the consumer's hand-kept `tests/fixtures/handoff-v3/refund-bound.json` to a producer valid case. | Consumer about 120–150, producer about 20 |
| target-profile-v1 (producer owns) | The consumer mirrors the cases but never reads them, and builds signed profiles by hand in `tests/test_target_inputs.py:14-87` and `tests/test_profile_bridge.py:27-70`. | Load `valid/minimal.json` and add one test over `expected-violations.json`. `minimal.json` uses `process_refund` where the tests assume `lookup_record`. | Consumer about 70 |
| tool-call-condition-v1 | `test_condition_eval.py:48-127` keeps inputs that crash Garak; the case generator excludes them on purpose (`scripts/gen_tool_call_condition_vectors.py:1086-1107`). | Move only `test_missing_call_fields_do_not_crash` into `evaluate.json`. | Consumer about 15 |

Orch-side items:

- `config/projects.yaml:76-254` lists 36 contract file pairs that repeat each lock's file map. `doctor` checks only listed pairs, so a file added to a lock but not to `projects.yaml` is never compared. Give each contract an authority root and a mirror root and read the file list from the authority lock. This removes about 150 YAML lines and about 20 lines from `tests/test_config.py:590-640`, and closes the gap.
- Orch's `tests/qualification/test_artifact_package_runtime.py:59-83` and `:139-143` hash every mirror file against its authority, which `doctor` already does. They also depend on sibling checkouts, so they are not hermetic. Delete them (about 35 lines).
- The producer has three near-copies of its lock self-test (`tests/stpa/test_scenario_handoff_contract_kit.py:84`, `tests/stpa/test_stpa_producer_seams.py:476-490`, `tests/stpa/test_tool_call_condition_contract.py:62-80`). Keep a gate in the authority repo, but merge the three into one parametrized helper (about 30 lines).

No byte-identical test fixtures exist across the three repos. The only cross-repo matches are the mirrored contract files.

### 6.2 Phrase tables instead of phrase asserts

Both repos pin prompt wording with many `assert "<phrase>" in prompt` lines:

- producer `tests/test_obligation_prompt_correction.py` (45), `tests/test_obligation_aware_stpa.py` (24), `tests/test_ica_hazard_verification.py` (17), `tests/test_synthesis.py` (16);
- producer `tests/stpa/test_sp1_prompt_quality.py` (61 of 67 asserts), `tests/stpa/test_stage1a_prompt_hardening.py:51-259`, `tests/stpa/test_normal_authoring_wire.py:357-695`;
- consumer: 114 asserts across 22 files.

**Proposal:** a YAML table per template listing required, forbidden and ordered phrases, checked by one parametrized test. `tests/stpa/test_sp1_prompt_bug_fixes.py:60-84` already works this way. Keep code asserts only where the wording depends on the input. In the producer, prefer phrase tables to whole-prompt golden files, because templates change often. Some phrases are asserted in both unit tests and `acceptance/runtime_features/synthesis_prompt_contracts.py`; keep each check in one place.

### 6.3 A model-profile contract (do last; high risk)

Three loaders read the producer's `config/model-profiles.yaml`: producer `model_profiles.py` (140 lines), consumer `profiles.py` (253) and orch `qualification/model_profiles.py` (58). The producer's `stpa/infra/llm.py` and the consumer's `authoring/transport.py` both implement service-tier fallback, `sampling_controls: false` and the reasoning completion cap, and both suites test them. A producer-owned `model-profile-v1` contract with two case files (profile entry to loaded fields, and profile plus call to request kwargs) would save about 250 lines across repos and stop the loaders drifting. The loaders differ on purpose (orch defaults `api_key` to `"unused"`; the consumer redacts values), so this carries the most risk.

## 7. Quick fixes

These need no restructuring:

1. Delete the duplicate `_summary_capture` in the consumer's `tests/test_versioned_prompt_roles.py:196-200`; it silently replaces the definition at line 189.
2. Remove the repeated imports in the consumer's `tests/test_plan_contract_hazards.py` at lines 346, 377, 385, 479, 498 and 539.
3. Delete the empty `acceptance/qa/` folders in the producer.
4. Delete orch's mirror-tree hash tests (section 6.1).

## 8. Suggested order

1. Fix the ownership-check drift with v3 invalid cases (section 2).
2. Convert acceptance registration to a decorator or table, merge duplicate handlers, and retire the framework-history features (sections 3.2, 3.3, 3.5).
3. Consolidate builders and fake clients into shared helpers and YAML payloads used by both layers (sections 3.6, 4.1, 5.1, 5.4).
4. Replace the attack-pattern catalog files with one parametrized test plus expectation YAML (section 4.2).
5. Add artifact-package-v3 cases, read contract file lists from the locks, and use the target-profile cases in the consumer (section 6.1).
6. Convert prompt-phrase asserts into phrase tables and consumer digests into golden files (sections 5.3, 6.2).
7. Decide whether Gherkin features that repeat unit tests remain the SwarmForge specification (section 3.4).
8. Optionally, add a model-profile contract (section 6.3).

Steps 2 and 4 are mechanical and should change no assertion, so they are the cheapest place to start.

## 9. Method and verification

Six read-only reviews covered: the first and second halves of the producer's `tests/stpa/`, the producer's top-level tests, the producer's acceptance layer, the consumer's tests, and cross-repo overlap. They used `wc`, `rg`, AST-shape grouping, body-similarity scoring, file hashing and spot reads.

I re-checked these claims by hand:

- the producer's ownership keys and prose patterns are absent from the consumer's `input_adapter.py`;
- `acceptance/runtime_features/` contains 1,192 `api.register(` calls and 971 `"""Handle: ` docstrings;
- `acceptance/qa/` contains no files outside `__pycache__`;
- `_summary_capture` is defined twice in the consumer's `tests/test_versioned_prompt_roles.py` (lines 189 and 196);
- `_make_cs` is defined 10 times under the producer's `tests/`;
- the five attack-pattern catalog files total 3,047 lines.

Other figures are the reviewers' estimates. Savings in sections 3.2–3.4 overlap, because retiring a scenario also removes handlers counted in the boilerplate and duplication figures; the 13–20k range for the acceptance layer already accounts for that. I ran no tests.
