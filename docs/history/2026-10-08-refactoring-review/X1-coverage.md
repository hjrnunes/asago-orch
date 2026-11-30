# X1: production-coverage map for the producer and consumer

Date: 2026-10-08, revised the same day after the six full `w3b1` generate
recordings finished. Producer `asago-scenario-generator` 04bdee66, measured
in the `phase1/wt/base-p` worktree that the recordings ran from (producer
main has since moved to 8e108133); consumer `asago-artifact-generator`
8dd52f6. Data, method, and per-function tables:
`/tmp/asago-refactor-review/coverage/` (start with its `README.md`).

## Bottom line

- **Consumer:** recorded runs execute nearly all of it. 83.4% of statements
  ran in replayed production runs, 14.1% only in tests, and 2.5% never.
  Only 4 of 817 functions never ran, and 64 ran only in tests. Every module
  was imported in production. Dead-code gains in the consumer lie in
  unexecuted branches inside live functions and in the 64 test-only
  functions, not in whole modules.
- **Producer:** every stage of `generate` is now measured. Six complete
  recordings at 04bdee66 replay byte-identical through Stage 5, handoff, and
  presentation. 79.2% of statements ran in production, 16.9% only in tests,
  and 3.9% never. Without the discover-stage scanner (`target_discovery/`,
  no offline replay) and the gate harness, the 185 measured modules
  (76,467 LOC) show 83.0%, 13.2%, and 3.8% of statements; by function,
  92.7% of LOC ran in production, 6.6% only in tests, and 0.7% never.
- **Stage 5 and later** (`stpa/scenario_prod/**`, 4,838 statements): 87.0%
  ran in production. Only 290 LOC in 27 whole functions there never ran in
  production; the rest of the unexecuted code is branches inside live
  functions.
- **The six full recordings carry the measurement.** Alone they reach 82.2%
  of measured statements; the earlier C6 partial replays add 0.8 points.
- **Correction to the first version of this report:** 165 functions
  (3,181 LOC) in modules the first version already counted as measured ran
  in the new recordings but not in the C6 ones. The largest groups are the
  Stage 1a salvage and obligation repair in `loss_analysis_repair.py`
  (1,243 LOC), the revision builders in `obligation_aware/revision.py`
  (623), the target-derived ICA projection in `pipeline/target_realization.py`
  (485) and its finder in `stpa/target_realization/provider.py` (388), and
  `obligation_aware/context_coverage.py` (159). The first version listed
  several of these among the largest test-only candidates; they are live.
  The full list is `producer-flipped-to-production.tsv`.
- **Largest remaining producer candidates:** `loss_analysis_repair.py`
  (578 test-only LOC, mostly the reference repair), `strict_schema.py`
  (343), `stpa/system_model/control_structure.py` (325, mostly the Stage 2
  fallback tiers), `stpa/infra/calls_html.py` (266), and
  `loss_analysis_gates.py` (259). Most are repair or fallback paths that run
  only when a response fails validation, so a reviewer must still decide
  whether each is reachable before removing it.

## What ran

Every replay ran offline through the repo's own replay gate, with no fill
flags, model settings stripped from the environment, and IPv4/IPv6 sockets
and DNS refused. No replay logged a refused network attempt. Coverage
measured the gate's `generate` child processes through
`COVERAGE_PROCESS_START`. All scratch and data went to `/tmp`; neither
repository nor `runs/` was written (only the producer's gitignored
`build/acceptance/`).

| Repo | Production replays | Gate result | Tests |
| --- | --- | --- | --- |
| Consumer | 6 C6 author stages (klarna, airbnb, occiai; r1 and r2): 219 items, 890 dispatches | 203 identical; 16 differ, all at a recorded unavailable provider response (documented gate limit); no prompt mismatch | 2221 passed, 1 skipped |
| Producer | Six complete `w3b1` generate stages at 04bdee66: `run-20261007T2350Z-w3b1-{airbnb-r1,klarna-r1,occiai-r1,occiai-r2}-gen`, `run-20261007T2355Z-w3b1-{airbnb-r2,klarna-r2}-gen`. 1,873 provider calls, 497 of them Stage 5; 422 scenarios. | PASS for all six: exit codes equal, 104 to 384 files compared and identical, 13 to 35 s each | 6187 unit passed, 3 skipped; 86 acceptance passed |
| Producer | `run-20261007T2350Z-w3b1-klarna-r2-gen` (recorded failure) | PASS (recorded exit 1 in stage 1a gap analysis) | |
| Producer | C6 `-gen` runs for klarna-r1, airbnb-r1 (1833Z), occiai-r1, recorded at 5b626bf5 | FAIL at stage 5: every `bdi_generation` request differs at 04bdee66 (58, 123, 124 unmatched). Earlier stages replay request for request. | |
| Producer | C6 `run-20261007T1826Z-w3c6-airbnb-r1-gen` (recorded failure) | FAIL: one stage 1a repair request unmatched; exit code equal | |

The production column is the union of all producer replays. The C6 rows
are kept for continuity; they add little (see the bottom line).

**Producer main has moved.** At 8e108133 the same recordings fail the
gate: Stage 1b now votes KC sub-codes over 18 draws
(`capability_profile_vote_2` has no recorded response), and the Stage 1a
gap-analysis request differs. These recordings gate 04bdee66 only.

### Producer stage coverage

| Stage | Measured |
| --- | --- |
| 1a (loss analysis, risk actionability, gap analysis, repair), 1b (capability profile) | yes |
| 2 (control structure) | yes |
| Obligation-aware synthesis (routing, mechanism verification, governance routing, ICA enumeration, hazard verification and correction, revision) | yes |
| Target realization | yes |
| Stage 5 scenario production, `stage5_shape`, handoff, Gherkin, presentation | yes |
| Discover (`target_discovery`, run by orch as `asago-target-scan mcp`) | no: needs the live target; no offline replay exists |

Each producer module carries a `production_measurement` status: `measured`
(185 modules), `unmeasured` (9: `target_discovery/**`), and `harness`
(`replay_gate.py`). Read `unmeasured` as "no data", never as "unused". The
first version's `partial` status (modules used by Stage 5) no longer
applies.

## Stage 5 findings checked against the new data

Statement-level checks against the six full recordings
(`scratch/X1-coverage/span_check.py`):

- **P4-02 (dead Stage 5 compatibility paths): confirmed.** The legacy
  temporal-field rename (`stage5/conditions.py:84-85`), the `S-` and
  `step_` index forms (162-171), the `source_id` reference form (140-142),
  the unsafe-outcome condition (`stage5/assemble.py:264-276`), the stimulus
  reach lookup (`stage5/compile.py:109`), and the defender fallbacks
  (`stage5/defender.py:66,102,116`) ran only in tests. The
  `_context_temporal_wire_types` branch at `stage5/schema.py:174` never ran.
- **P4-03 (`mechanism` mismatch): confirmed.** `_validate_factor_mechanisms`
  runs on every response, but its mismatch branch
  (`stage5/validate.py:1017-1018`) ran only in tests: with every factor
  compiled as `none`, the pairing check cannot fail.
- **P4-06:** the legacy tree-factor branch of
  `validate_tree_factor_evidence_coverage` (`validators.py:178-190`) never
  ran, not even in tests.
- **Stage 5 functions that never ran in production** (290 LOC in 27
  functions) include `handoff_schema_violations`,
  `_validate_unsafe_outcome_for_target`, `_temporal_step_index`,
  `_coerce_temporal_value`, `_build_duration_or_window_condition`,
  `ConditionFamily.candidate_record_paths`, and
  `TargetObservationSnapshot.source_texts`, matching P4-01, P4-02, and
  P4-09.

## Tables

The top-20 lists exclude unmeasured modules. "Not in production" is
test-only plus never-executed LOC at function granularity; "Statements not in
production" also counts unexecuted branches inside executed functions.

### producer

| Measure | Production | Tests only | Never | Total |
| --- | ---: | ---: | ---: | ---: |
| LOC by function | 70,917 (88.7%) | 8,411 (10.5%) | 580 (0.7%) | 79,908 |
| Statements | 24,842 (79.2%) | 5,298 (16.9%) | 1,237 (3.9%) | 31,377 |
| Functions and methods | 3,138 | 552 | 88 | 3,778 |

#### Top 20 modules by LOC not executed in production (measured only)

| Module | LOC | Not in production | Tests only | Never | Statements not in production | Measurement |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `stpa/system_model/loss_analysis_repair.py` | 2922 | 578 | 578 | 0 | 372 | measured |
| `strict_schema.py` | 407 | 343 | 343 | 0 | 210 | measured |
| `stpa/system_model/control_structure.py` | 2348 | 325 | 325 | 0 | 221 | measured |
| `stpa/infra/calls_html.py` | 326 | 266 | 266 | 0 | 117 | measured |
| `stpa/system_model/loss_analysis_gates.py` | 2396 | 259 | 224 | 35 | 130 | measured |
| `models/capability_profile.py` | 1439 | 251 | 248 | 3 | 115 | measured |
| `pipeline/target_realization.py` | 2330 | 238 | 153 | 85 | 160 | measured |
| `pipeline/synthesis_types.py` | 486 | 204 | 4 | 200 | 17 | measured |
| `pipeline/projection_relations.py` | 283 | 188 | 188 | 0 | 70 | measured |
| `stpa/system_model/loss_analysis.py` | 2826 | 188 | 178 | 10 | 164 | measured |
| `stpa/infra/provider_record.py` | 664 | 171 | 171 | 0 | 112 | measured |
| `stpa/system_model/risk_coverage_review.py` | 1188 | 152 | 152 | 0 | 112 | measured |
| `stpa/models/semantic_conditions.py` | 368 | 132 | 119 | 13 | 85 | measured |
| `stpa/models/omission_evidence.py` | 301 | 129 | 129 | 0 | 70 | measured |
| `stpa/target_realization/provider.py` | 1135 | 124 | 124 | 0 | 74 | measured |
| `stpa/obligation_aware/revision.py` | 1392 | 123 | 123 | 0 | 161 | measured |
| `stpa/infra/unvalidated_decode.py` | 141 | 120 | 120 | 0 | 75 | measured |
| `pipeline/obligation_consideration.py` | 799 | 115 | 115 | 0 | 75 | measured |
| `stpa/obligation_aware/ica_verification.py` | 2011 | 110 | 106 | 4 | 116 | measured |
| `pipeline/projection_contracts.py` | 919 | 105 | 105 | 0 | 85 | measured |

#### Modules never imported in production

| Module | LOC | Imported by tests | Measurement |
| --- | ---: | --- | --- |
| `target_discovery/discovery.py` | 1241 | yes | unmeasured |
| `replay_gate.py` | 604 | yes | harness |
| `target_discovery/llm_interpreter.py` | 538 | yes | unmeasured |
| `target_discovery/transport.py` | 218 | yes | unmeasured |
| `target_discovery/contracts.py` | 189 | yes | unmeasured |
| `target_discovery/prompts.py` | 167 | yes | unmeasured |
| `target_discovery/cli.py` | 165 | yes | unmeasured |
| `target_discovery/redaction.py` | 149 | yes | unmeasured |
| `target_discovery/persistence.py` | 117 | yes | unmeasured |
| `target_discovery/__init__.py` | 53 | yes | unmeasured |

`target_discovery/` runs in production through orch's discover stage, which
these replays do not cover.

#### Largest never-executed functions (top 25 of 88)

| Function | Location | LOC | Trivial body | Measurement |
| --- | --- | ---: | --- | --- |
| `_raise_accounting_failure` | `src/asago_scenario_generator/stpa/system_model/loss_analysis_gates.py:1921-1955` | 35 | False | measured |
| `HttpMcpInventoryAdapter._call_tool_async` | `src/asago_scenario_generator/target_discovery/transport.py:88-109` | 22 | False | unmeasured |
| `ScenariosPort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:409-429` | 21 | True | measured |
| `_extension_failure_result` | `src/asago_scenario_generator/pipeline/target_realization.py:1628-1645` | 18 | False | measured |
| `_zero_bindings_issue` | `src/asago_scenario_generator/pipeline/projection_allocation.py:381-397` | 17 | False | measured |
| `AccountPort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:435-451` | 17 | True | measured |
| `BaselinePort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:260-275` | 16 | True | measured |
| `FillIcasPort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:334-348` | 15 | True | measured |
| `_allocate_target_process` | `src/asago_scenario_generator/pipeline/target_realization.py:1937-1951` | 15 | False | measured |
| `_inapplicable_projection_issue` | `src/asago_scenario_generator/pipeline/projection_qualification.py:260-273` | 14 | False | measured |
| `_append_target_process` | `src/asago_scenario_generator/pipeline/target_realization.py:725-738` | 14 | False | measured |
| `ConsiderPort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:281-293` | 13 | True | measured |
| `RecheckPort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:316-328` | 13 | True | measured |
| `TargetRealizePort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:359-371` | 13 | True | measured |
| `RevisePort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:299-310` | 12 | True | measured |
| `ReportPort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:491-502` | 12 | True | measured |
| `_construct_unique_mapping` | `src/asago_scenario_generator/data/loaders.py:25-35` | 11 | False | measured |
| `EnrichActionsPort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:377-387` | 11 | True | measured |
| `GovernPort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:393-403` | 11 | True | measured |
| `ScenarioSpec._validate_omission_evidence_basis` | `src/asago_scenario_generator/stpa/models/scenario_spec.py:286-297` | 11 | False | measured |
| `TaxonomyInputsPort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:220-229` | 10 | True | measured |
| `_record_failed_cleanup` | `src/asago_scenario_generator/stpa/system_model/loss_analysis.py:2184-2193` | 10 | False | measured |
| `RealizePort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:457-465` | 9 | True | measured |
| `CausalEvidenceStatus._missing_` | `src/asago_scenario_generator/stpa/models/causal_factor.py:112-120` | 9 | False | measured |
| `BriefsPort.__call__` | `src/asago_scenario_generator/pipeline/synthesis_types.py:247-254` | 8 | True | measured |

#### Largest test-only functions in measured modules (top 25 of 382)

| Function | Location | LOC | Measurement |
| --- | --- | ---: | --- |
| `gate_pinned_loss_analysis` | `src/asago_scenario_generator/stpa/system_model/loss_analysis_gates.py:2312-2380` | 69 | measured |
| `_apply_deterministic_cleanup` | `src/asago_scenario_generator/stpa/system_model/loss_analysis.py:2108-2170` | 63 | measured |
| `default_observation_contract` | `src/asago_scenario_generator/stpa/observation_contract.py:398-454` | 56 | measured |
| `_source_relation_resolution` | `src/asago_scenario_generator/pipeline/projection_relations.py:237-288` | 52 | measured |
| `derive_control_structure.correct_review` | `src/asago_scenario_generator/stpa/system_model/control_structure.py:2157-2213` | 52 | measured |
| `_run_post_review_corrections` | `src/asago_scenario_generator/stpa/system_model/loss_analysis_gates.py:1678-1727` | 50 | measured |
| `_reject_tool_conflict` | `src/asago_scenario_generator/models/capability_profile.py:856-906` | 49 | measured |
| `_compile_owner_constraints_for_target_finding` | `src/asago_scenario_generator/pipeline/target_realization.py:1012-1065` | 48 | measured |
| `deduplicate_trust_boundaries` | `src/asago_scenario_generator/models/capability_profile.py:979-1025` | 47 | measured |
| `deduplicate_external_integrations` | `src/asago_scenario_generator/models/capability_profile.py:1028-1074` | 47 | measured |
| `_validate_complete_chain` | `src/asago_scenario_generator/stpa/system_model/loss_analysis.py:2605-2651` | 47 | measured |
| `_salvage_extension_response` | `src/asago_scenario_generator/stpa/target_realization/provider.py:920-966` | 46 | measured |
| `render_calls_html` | `src/asago_scenario_generator/stpa/infra/calls_html.py:319-366` | 45 | measured |
| `_dropped_disposition_plan` | `src/asago_scenario_generator/stpa/system_model/loss_analysis_repair.py:1904-1951` | 45 | measured |
| `_try_load_pinned_loss_analysis` | `src/asago_scenario_generator/stpa/system_model/run.py:600-644` | 45 | measured |
| `_strip_all_element_refs` | `src/asago_scenario_generator/stpa/system_model/control_structure.py:1617-1660` | 40 | measured |
| `_target_finding_owner` | `src/asago_scenario_generator/pipeline/target_realization.py:1068-1104` | 37 | measured |
| `_required_entry_changes` | `src/asago_scenario_generator/stpa/system_model/loss_analysis_repair.py:1232-1268` | 37 | measured |
| `_fallback_control_structure` | `src/asago_scenario_generator/stpa/system_model/control_structure.py:1663-1698` | 36 | measured |
| `_record_failed_revision_round` | `src/asago_scenario_generator/stpa/system_model/loss_analysis_gates.py:2047-2082` | 36 | measured |
| `TargetDerivedICALlmFinder._correct_repeated_references` | `src/asago_scenario_generator/stpa/target_realization/provider.py:483-518` | 36 | measured |
| `_source_influence_failure_issue` | `src/asago_scenario_generator/pipeline/projection_allocation.py:193-227` | 35 | measured |
| `_selected_reference_views` | `src/asago_scenario_generator/stpa/system_model/loss_analysis_repair.py:3229-3267` | 35 | measured |
| `_RevisionRun.rejected` | `src/asago_scenario_generator/stpa/obligation_aware/revision.py:1447-1480` | 34 | measured |
| `PromptBudget.from_profile` | `src/asago_scenario_generator/stpa/infra/prompt_preflight.py:119-152` | 33 | measured |

### consumer

| Measure | Production | Tests only | Never | Total |
| --- | ---: | ---: | ---: | ---: |
| LOC by function | 16,062 (95.9%) | 670 (4.0%) | 10 (0.1%) | 16,742 |
| Statements | 5,883 (83.4%) | 997 (14.1%) | 178 (2.5%) | 7,058 |
| Functions and methods | 749 | 64 | 4 | 817 |

#### Top 20 modules by LOC not executed in production (measured or partial only)

| Module | LOC | Not in production | Tests only | Never | Statements not in production | Measurement |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `authoring/binding_repair.py` | 1224 | 206 | 206 | 0 | 88 | measured |
| `authoring/checks.py` | 2289 | 102 | 102 | 0 | 185 | measured |
| `authoring/core.py` | 340 | 75 | 74 | 1 | 47 | measured |
| `authoring/orchestrator.py` | 1461 | 67 | 67 | 0 | 124 | measured |
| `input_adapter.py` | 705 | 53 | 49 | 4 | 111 | measured |
| `authoring/journal.py` | 522 | 31 | 31 | 0 | 24 | measured |
| `authoring/policy.py` | 293 | 30 | 30 | 0 | 24 | measured |
| `authoring/shape_gate.py` | 122 | 29 | 29 | 0 | 10 | measured |
| `bindings.py` | 836 | 22 | 22 | 0 | 74 | measured |
| `attack_shape.py` | 142 | 18 | 18 | 0 | 29 | measured |
| `profiles.py` | 216 | 18 | 18 | 0 | 24 | measured |
| `authoring/prompt_context.py` | 1240 | 10 | 10 | 0 | 64 | measured |
| `package_io.py` | 421 | 5 | 5 | 0 | 58 | measured |
| `authoring/response_decode.py` | 195 | 3 | 3 | 0 | 25 | measured |
| `cli.py` | 269 | 3 | 0 | 3 | 19 | measured |
| `authoring/condition_types.py` | 127 | 2 | 2 | 0 | 11 | measured |
| `authoring/planted_item.py` | 399 | 2 | 2 | 0 | 10 | measured |
| `authoring/transport.py` | 352 | 2 | 2 | 0 | 36 | measured |
| `target_inputs.py` | 465 | 2 | 0 | 2 | 41 | measured |
| `__init__.py` | 1 | 0 | 0 | 0 | 0 | measured |

#### Modules never imported in production

None: every consumer module was imported in production.

#### Largest never-executed functions (top 25 of 4)

| Function | Location | LOC | Trivial body | Measurement |
| --- | --- | ---: | --- | --- |
| `SourceSnapshot.digest` | `src/asago_artifact_generator/input_adapter.py:145-149` | 4 | False | measured |
| `_main` | `src/asago_artifact_generator/cli.py:42-44` | 3 | True | measured |
| `_reject_non_json_number` | `src/asago_artifact_generator/target_inputs.py:531-532` | 2 | False | measured |
| `AuthoringTransport.complete` | `src/asago_artifact_generator/authoring/core.py:78-78` | 1 | True | measured |

#### Largest test-only functions in measured or partial modules (top 25 of 64)

| Function | Location | LOC | Measurement |
| --- | --- | ---: | --- |
| `_repair_source_option` | `src/asago_artifact_generator/authoring/binding_repair.py:849-912` | 61 | measured |
| `_fact_repair_sources` | `src/asago_artifact_generator/authoring/binding_repair.py:915-954` | 39 | measured |
| `_permitted_setup_repair_sources` | `src/asago_artifact_generator/authoring/binding_repair.py:957-996` | 39 | measured |
| `AuthoringBudget.seed_prior_spend` | `src/asago_artifact_generator/authoring/policy.py:99-129` | 30 | measured |
| `_repair_source_entry` | `src/asago_artifact_generator/authoring/binding_repair.py:798-827` | 29 | measured |
| `snapshot_input` | `src/asago_artifact_generator/input_adapter.py:208-235` | 27 | measured |
| `collect_plan_findings` | `src/asago_artifact_generator/authoring/checks.py:933-959` | 26 | measured |
| `_validate_setup_recipe` | `src/asago_artifact_generator/authoring/checks.py:2315-2338` | 24 | measured |
| `_setup_output_schema` | `src/asago_artifact_generator/bindings.py:833-855` | 22 | measured |
| `_validate_setup_arguments` | `src/asago_artifact_generator/authoring/checks.py:2355-2375` | 20 | measured |
| `_repair_consumer_mismatch_option` | `src/asago_artifact_generator/authoring/binding_repair.py:776-795` | 19 | measured |
| `_setup_output_source_schema` | `src/asago_artifact_generator/authoring/checks.py:1875-1894` | 19 | measured |
| `AuthoringOrchestrator._record_v2_decode_failure` | `src/asago_artifact_generator/authoring/orchestrator.py:476-493` | 17 | measured |
| `BudgetExceeded.__init__` | `src/asago_artifact_generator/authoring/core.py:101-116` | 16 | measured |
| `_prompt_overflow_finding` | `src/asago_artifact_generator/authoring/core.py:232-246` | 14 | measured |
| `PromptOverflowError.__init__` | `src/asago_artifact_generator/authoring/core.py:126-137` | 12 | measured |
| `ProfileLoadError.__init__` | `src/asago_artifact_generator/profiles.py:19-30` | 12 | measured |
| `_validate_setup_step_shape` | `src/asago_artifact_generator/authoring/checks.py:2341-2352` | 11 | measured |
| `AuthoringOrchestrator._record_unavailable_review_dispatch` | `src/asago_artifact_generator/authoring/orchestrator.py:1268-1279` | 11 | measured |
| `_forged_reason` | `src/asago_artifact_generator/attack_shape.py:116-125` | 10 | measured |
| `_owner_scope_item` | `src/asago_artifact_generator/authoring/prompt_context.py:94-104` | 10 | measured |
| `_candidate_string_values.visit` | `src/asago_artifact_generator/authoring/binding_repair.py:835-843` | 9 | measured |
| `AuthoringOrchestrator._record_correction_failure` | `src/asago_artifact_generator/authoring/orchestrator.py:857-865` | 9 | measured |
| `_render_handoff_gherkin` | `src/asago_artifact_generator/input_adapter.py:818-826` | 9 | measured |
| `AuthoringJournal.dispatch_controls` | `src/asago_artifact_generator/authoring/journal.py:641-649` | 8 | measured |

## Candidates for the slice reviewers

These are coverage observations to check, not deletion recommendations.

- **Producer `pipeline/synthesis_types.py`:** 200 never-executed LOC, almost
  all `Protocol.__call__` stubs for the injected ports. Ask whether the
  protocols earn their size.
- **Producer `strict_schema.py`:** 343 test-only LOC of 407; production uses
  about a sixth of it.
- **Producer `stpa/infra/calls_html.py`:** 266 of 326 LOC test-only.
- **Producer `stpa/system_model/loss_analysis_repair.py`:** 578 test-only
  LOC remain, mostly the reference repair (`select_duplicate_reference_repairs`
  and its helpers, P1-01) plus `_dropped_disposition_plan` and
  `_required_entry_changes`. Salvage (`salvage_provider_response`), the wire
  repair plan, and the obligation repair merge are live.
- **Producer `stpa/system_model/control_structure.py`:** 325 test-only LOC,
  mostly the Stage 2 fallback tiers (P2-08) and the review correction
  `correct_review`.
- **Producer `stpa/obligation_aware/revision.py`:** 123 test-only LOC. The
  revision builders the first version flagged are live.
- **Producer `replay_gate.py`:** development tooling shipped inside the
  package. The consumer keeps its gate in `scripts/`.
- **Consumer `authoring/binding_repair.py`:** 206 test-only LOC
  (`_repair_source_option`, `_fact_repair_sources`,
  `_permitted_setup_repair_sources`).
- **Consumer `authoring/checks.py`:** setup-recipe validation
  (`_validate_setup_recipe`, `_validate_setup_arguments`,
  `_validate_setup_step_shape`) and `collect_plan_findings` ran only in
  tests.
- **Consumer `AuthoringBudget.seed_prior_spend` and
  `input_adapter.snapshot_input`:** test-only entry points. Check whether
  orch or a CLI path uses them.

## Caveats

- Unexecuted is not unneeded. Error, repair, and option paths may be
  required even though three targets, one model profile
  (`gemma4-oc-65k`), and orch's default options never triggered them. The
  first version's correction shows how much a few more recordings change the
  repair-path picture.
- Replays serve recorded responses, so the provider SDK call path
  (producer `send()`, consumer OpenAI client construction) is not exercised.
  Conversely, the producer's replay-serving code in
  `stpa/infra/provider_record.py` runs only because of the replay.
- In the failed C6 replays, error handling ran after each unmatched request.
  The live run did not take those paths, so a production flag on such
  handlers can be a replay artefact. The six full recordings alone reach
  82.2% of measured statements, so the union depends little on the C6 data.
- Function-level flags count a function as production when any statement of
  its body ran. Use the `stmts_*` columns to find dead branches inside live
  functions.
- The producer datasets measured earlier in the main checkout were remapped
  to the `base-p` worktree paths (same commit, 04bdee66) before
  classification (`scratch/X1-coverage/remap.py`).
- To measure a later producer commit, record new generate runs at that
  commit and rerun the scripts in
  `/tmp/asago-refactor-review/scratch/X1-coverage/` (`w3b1-full/run.sh`,
  `remap.py`, `classify.py`, `report_tables.py`).
