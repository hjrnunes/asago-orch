# P6 review: producer target realization, target discovery, capability profile, and root utilities

Reviewed checkout: `asago-scenario-generator` at `04bdee66` (main checkout). In-flight branches checked with `git diff --name-only main...<branch>`: `w2/p-gen`, `w2/p-item4-c-orig`, `w2/p-tax-d2`, `w2/x-cond-c`, `w3/ab-b`, `w3/int-32`, `w3/p-order`, `w3/tree-exp`. None of them touches a file in this slice.
Scope: `models/target_realization.py` (2,425 lines), `pipeline/target_realization.py` (2,681), `pipeline/target_realization_persistence.py`, `stpa/target_realization/**` (`provider.py` 1,268), `target_discovery/**`, `models/capability_profile.py` (1,744), `models/scenario_realization.py`, `pipeline/scenario_realization.py`, and the root utilities `model_profiles.py`, `strict_schema.py`, `request_schema.py`, `manifest.py`, `replay_gate.py`. All paths below are relative to `src/asago_scenario_generator/` unless they start with `tests/`, `docs/`, `data/`, or name another repository.

## 1. Bottom line

The slice can shed roughly 1,000 to 1,400 source lines and 900 to 1,500 test lines. About two thirds of the source cut is replay-safe. The rest either changes `target-realization.yaml` (an output the replay gate compares) or removes a documented option that needs an owner decision.

Answers to the slice questions:

- **Most target-realization models are single-module types.** Of the public classes in `models/target_realization.py`, 11 have no reference outside the module except as nested field types: `SystemicLoss`, `SystemicHazard`, `SystemicSecurityConstraint`, `SystemicLossAnalysisSnapshot`, `SystemicResponsibilityConstraint`, `SystemicProcessModelPart`, `SystemicFeedbackChannel`, `SystemicCoordinationMechanism`, `SystemicCoordinationLink`, `TargetDerivedControlActionProposal`, `TargetDerivedControlledProcessProposal`. `TargetRealizationProvenance`, `canonical_baseline`, and `TargetRealizationSummary` have no source user outside the module (tests only). Almost all other names are used by one or two modules, mainly `pipeline/target_realization.py` and `stpa/target_realization/provider.py`.
- **Every `Systemic*` model is a snapshot copy.** Lines 195-576 mirror `stpa/models` `Loss`, `Hazard`, `SecurityConstraint`, `ResponsibilityConstraint`, `ProcessModelPart`, `FeedbackChannel`, `Responsibility`, `ControlledProcess`, `CoordinationMechanism`, `CoordinationLink`, `ControlAction`, `ElementRef`, `ICA`, and `ICASlot` as closed, frozen, tuple-valued field subsets. About 200 lines of hand-written converters (2166-2366) copy field by field; a generic projection can replace them (P6-01).
- **Realization does not re-run matching in production.** `pipeline/synthesis_defaults.py:419-426` passes the operation-enrichment rows into `realize_target_operations`. The `baseline_rows is None` branch (`pipeline/target_realization.py:425-430`) is reachable only when enrichment is absent, and enrichment and realization share the same gate. No recorded run after the p-match merge (`36cf8455`, 2026-10-07 14:18) contains a `target_realization:map_control_action` call (P6-06).
- **The duplication that does exist is the union of baseline and target-derived elements.** The pipeline builds it twice (the effective-view snapshot union at 1259-1408 and the live STPA projection at 571-936), and the model validates it a third time (1477-1748) (P6-07).
- **`target_discovery/transport.py` does not duplicate `stpa/infra/llm.py`.** It is an MCP SSE client (`tools/list`, `tools/call`), not an LLM transport. Its `--timeout` option is stored in `_timeout` (`target_discovery/transport.py:43`) and never read, which is a bug. The discovery LLM interpreter does duplicate call-record bookkeeping that `call_with_policy` already does (P6-05).
- **`strict_schema.py`, `request_schema.py`, and pydantic do not overlap.** `strict_schema.py` is the OpenAI Structured Outputs transform plus `portable_request_schema`; `request_schema.py` adds guided-decoding enum and keyed-row extras. The strict transform itself is never exercised: no tracked or local profile enables it, and recorded request schemas still carry `default` (50,746) and `minLength` (3,113), which the transform removes (P6-04).
- **The root `model_profiles.py` is the implementation, not a copy.** The redundant layer is the 18-line re-export façade `stpa/infra/model_profiles.py`, which belongs to the P2 slice.

Evidence base: AST outlines and `rg` caller surveys across producer `src`, `tests`, `acceptance`, `scripts`, `*.j2`, and `data`, plus `asago-orch/src` and `config/projects.yaml`. Recorded evidence comes from 191 `provider-calls.jsonl` files and 645 `target-realization.yaml` files under `asago-orch/runs/`. A small offline pydantic probe ran with the producer `.venv`. The coverage map at `/tmp/asago-refactor-review/coverage/` has no producer README yet, so dead-path claims rest on recordings and caller surveys, not on line coverage.

## 2. Summary table

| ID | Finding | Files | Src LOC | Test LOC | Replay | Risk | Lane |
| --- | --- | --- | --- | --- | --- | --- | --- |
| P6-01 | Replace hand-written `Systemic*` converters with one field-projecting helper | `models/target_realization.py` | -150 to -180 | 0 to -50 | Safe if snapshots stay byte-identical | Low-Medium | L1 |
| P6-02 | Remove the slice share of the `models/__init__.py` re-export hub and the duplicated `__all__` blocks | `models/__init__.py`, `models/target_realization.py`, `pipeline/target_realization.py`, `pipeline/__init__.py` | -150 (slice); about -400 across slices | 0 (8 import sites edited) | Safe | Low | L1 |
| P6-03 | Remove discovery active-inspection mode and unused CLI options; wire or remove `--timeout` | `target_discovery/discovery.py`, `cli.py`, `transport.py`, `contracts.py` | -250 to -300 | about -250 | Not generate-relevant; discovery manifest controls change | Medium (owner decision) | L2 |
| P6-04 | Remove the unused OpenAI strict-schema transform and null stripping | `strict_schema.py`, `stpa/infra/llm.py:442-455`, `docs/architecture/model-facing-interfaces.md:34-39` | -330 to -350 | -400 to -450 | Safe (never recorded) | Medium (documented option) | L3 |
| P6-05 | Use `call_with_policy`'s own call log in discovery instead of rebuilding records and regex-parsing errors | `target_discovery/llm_interpreter.py:377-621` | -150 to -200 | not counted | Changes discover `calls.jsonl` only (no reader) | Medium | L2 |
| P6-06 | Delete the realization re-matching fallback, extension-adapter shape guessing, unused Protocols, and unused projection fields | `pipeline/target_realization.py`, `pipeline/__init__.py`, `pipeline/synthesis_defaults.py` | -120 to -180 | -100 to -300 (29 tests rewritten to pass rows) | Safe | Low-Medium | L4 |
| P6-07 | Build the baseline/target-derived union once; derive the STPA projection from it | `pipeline/target_realization.py:571-936, 1232-1408`, `models/target_realization.py:1470-1750` | -250 to -350 | -150 to -300 | Behavior-changing if `effective_view` shape changes; safe if only the builder is shared | Medium-High | L5 |
| P6-08 | Fold one-line helpers and repeated 4-tuple returns; flatten the root profile loader | `pipeline/target_realization.py`, `model_profiles.py` | -80 to -120 | small | Safe | Low | L4 |
| P6-09 | Share the prompt-view helpers between provider and pipeline | `stpa/target_realization/provider.py:734-808`, `pipeline/target_realization.py:1885, 2516-2575` | -40 to -60 | small | Safe if rendered views are identical | Low | L4 |

"Replay" means: a replay of a recorded run produces byte-identical provider requests and outputs after the change. `replay_gate.py` and `docs/development/replay-gate.md` compare every output file, so any change to `target-realization.yaml`, provider calls, or prompts counts as behavior-changing.

## 3. Findings

### P6-01 Replace the hand-written snapshot converters

`SystemicStpaBaseline.from_stpa` builds the snapshot through about 20 private converters at `models/target_realization.py:2166-2366` (`_loss_snapshots`, `_hazard_snapshots`, `_constraint_snapshots`, `_control_action_snapshot`, `_responsibility_snapshot`, `_process_model_part_snapshots`, `_feedback_channel_snapshots`, `_coordination_snapshot`, `_ica_snapshot`, and others). Each converter copies a field subset from the matching `stpa/models` type into the `Systemic*` type at lines 195-576.

- Callers of `from_stpa`: `pipeline/synthesis_defaults.py:406`, `pipeline/synthesis_scenarios.py:194`, `pipeline/control_action_enrichment.py:138`, `pipeline/target_realization.py:678`.
- Probe: `ClosedCanonicalModel` is `extra="forbid"` and frozen, and its before-validator dumps a `BaseModel` input to a full dict, so `SystemicHazard.model_validate(hazard)` fails on extra fields. `SystemicHazard.model_validate(hazard.model_dump(include=set(SystemicHazard.model_fields)))` succeeds. A helper that projects `model_fields` recursively (nested models, tuples of models) covers the flat and nested cases.
- Watch the converters that rename or derive fields rather than copy them (for example, constraint `description` versus `rule`, enum-to-string via `_enum_value`, and `_element_reference`). Keep those as explicit overrides and compare `canonical_baseline` output before and after on every recorded baseline.

### P6-02 Remove the slice share of the re-export hub

`models/__init__.py` (407 lines) re-exports the target-realization, capability-profile, and scenario-realization names (about lines 63-85 and 144-206 plus their `__all__` entries, about 150 lines). Repository-wide, only 8 imports go through the package (`CapabilityProfile`, `MemoryMechanism`, `EvidenceSpan`, `MitigationRef`, `RiskCard`, and submodule imports). The 57-line `__all__` at `models/target_realization.py:2369-2425` repeats the hub list; symilar flags the pair (`models/__init__.py:361-376` versus `models/target_realization.py:2405-2420`). The `PUBLIC_MODELS` rule in `tests/test_import_rules.py` does not depend on the hub contents.

Also in this lane:

- `ScenarioRealizationSummary`, `derive_scenario_realization_summary`, and `validate_scenario_realization_source_pins` are exported only through the hub and have no test or external user.
- `pipeline/target_realization.py:2667-2681` exports the six Protocol classes and `reconcile_declared_observed_capabilities`; see P6-06.

### P6-03 Remove discovery active-inspection mode and unused CLI options

Orch always runs discovery in `schema_only` mode. `asago-orch/src/asago_orch/run/discover.py:158-190` builds `asago-target-scan mcp --server-url --target-id --authorization-scope --output-dir --profile --profiles-file --mode schema_only --interpretation-batch-size`.

- `DiscoveryMode.disposable_test_environment`, `--inspect-tool`, `--max-inspection-calls`, `_run_active_inspection` (`target_discovery/discovery.py:1216-~1345`), `validate_active_inspection` (`target_discovery/contracts.py:49-66`), and the transport `call_tool` / `_call_tool_async` have no caller outside the producer CLI and tests. No document describes the mode.
- `--auth-header-env` and `--model-name` are used only by tests.
- `--timeout` reaches `McpTransport.__init__`, which stores it in `_timeout` (`target_discovery/transport.py:43`) and never reads it. Either pass it to the SSE client or delete it. Wiring it is a fix, not a refactor.
- Tests: about 223 lines in `tests/target_discovery/test_discovery.py` (the `InMemoryInventory` helper is shared and stays) and 28 lines in `test_cli_profile.py`.
- Constraint: `data/contracts/target-profile-v1/schema.json:426-427` lists the diagnostic codes `active_inspection_disabled` and `active_inspection_failure`. The contract is producer-owned and mirrored in orch, so leave the codes in the schema even if the code path goes.

### P6-04 Remove the unused strict-schema transform

`to_openai_strict_schema` and `strip_null_fields` (`strict_schema.py:41-457`, about 330-350 lines) run only when a profile sets both `strict_json_schema` and `json_schema_strict` (`stpa/infra/llm.py:442-455`). `config/model-profiles.example.yaml` and the local profile set `strict_json_schema: false`. Recorded requests confirm the transform never ran: 50,746 recorded request schemas contain `default` and 3,113 contain `minLength`, and the transform strips both. `portable_request_schema` (`strict_schema.py:459-493`) is live and stays; move it to `request_schema.py` if the module empties.

- Tests: `tests/test_strict_schema_ref.py` (133), `tests/test_strict_schema_all_of.py` (206), plus strict cases in `tests/test_openai_profile_support.py` and `tests/test_infra_llm.py`.
- The option is documented in `docs/architecture/model-facing-interfaces.md:34-39`. Removal needs an owner decision because it closes the path to OpenAI-hosted models with strict structured outputs. `stpa/infra/llm.py` is in the P2 slice; coordinate the lane.

### P6-05 Use the shared call log in discovery

`target_discovery/llm_interpreter.py` calls the shared `call_with_policy`, sends its log to a `TemporaryDirectory`, and then rebuilds its own call records (about lines 377-621). It recovers error type and HTTP status by regex over the exception display string. The resulting discover-stage `calls.jsonl` has no reader: orch's `calls.jsonl` comes from `asago-orch/src/asago_orch/qualification/model_runtime.py:401` and is a different file. Point `call_with_policy` at the output directory and delete the rebuild. This changes the discover `calls.jsonl` format; the generate replay gate does not compare it. I did not count the affected tests.

### P6-06 Delete the re-matching fallback and other dead adapters

- **Fallback matching.** With the default adapters, `realize_target_operations` always receives enrichment rows (`pipeline/synthesis_defaults.py:419-426`), so the `realize_baseline_rows(...)` call at `pipeline/target_realization.py:425-430` never runs. `realize_baseline_rows` itself stays because enrichment uses it. Make `baseline_rows` required. 25 tests (850 lines) in `tests/test_target_realization.py` and 4 tests (211 lines) in `tests/stpa/test_target_realization_provider.py` call `realize_target_operations` without rows; rewrite them to pass rows rather than delete them.
- **Extension adapter shape guessing.** `_extension_interpreter`, `_construct_extension_adapter`, and `_invoke_extension_interpreter` (`pipeline/target_realization.py:1551-1658`) accept several callable shapes. Production passes no `extension_factory` and uses `interpreter.extend` (`stpa/target_realization/provider.py:296`). Keep one shape.
- **Unused Protocols.** The six Protocol classes at `pipeline/target_realization.py:80-131` appear only in `pipeline/__init__.py` re-exports, with no test use. The `persist_target_realization` alias (`pipeline/target_realization_persistence.py:33`) survives only as a re-export and a `synthesis_types` field name.
- **Unused projection fields.** Production reads only `control_structure` and `ica_enumeration` from `TargetRealizationStpaProjection` (acceptance reads `ica_enumeration`). `denominators`, `target_derived_ica_findings`, and the `effective_*` properties have no production reader.

### P6-07 Build the baseline/target-derived union once

Two code paths combine the baseline with target-derived actions, processes, slots, and ICAs:

1. The effective-view snapshot: `_replace_realization_with_effective_view`, `_build_effective_view`, `_combine_control_structure`, `_combine_ica_enumeration`, and `_systemic_ica_from_target_finding` (`pipeline/target_realization.py:1232-1408`).
2. The STPA projection: `project_target_realization_to_stpa` and its helpers (`pipeline/target_realization.py:571-936`).

The model then re-derives the union in its validators (`models/target_realization.py:1470-1750`: `canonical_effective_view`, `_validate_effective_additions`, `_validate_effective_unions`, `_expected_effective_unions`, and the `_effective_*_ids` helpers) to check that the stored view matches.

- `effective_view` is written to `target-realization.yaml`. All 170 artifacts recorded since 2026-10-03 carry a non-null `effective_view`. Inside the pipeline it serves only as a None gate (`pipeline/synthesis_scenarios.py:183`) and as a source of denominators.
- `target-realization.yaml` is read only by its own write-time round trip (`pipeline/target_realization_persistence.py:27`). Neither orch nor the consumer reads it.
- Options, in increasing risk: (a) share one union builder between both paths and keep the artifact byte-identical (replay-safe); (b) derive the projection from `effective_view` and drop the model's re-derivation validators; (c) drop `effective_view` from the artifact (output change, re-record).
- Observation: none of the 645 recorded `target-realization.yaml` files has a non-empty `target_derived_controlled_processes`. The extension prompt still allows `target_new_controlled_process`, and the provider normalizes the contradiction "existing target plus new process" (`stpa/target_realization/provider.py:842-896`). The process-allocation path (`_allocate_target_process`, `_next_free_process_id`, 1937-1967) is therefore live by contract but unobserved. Do not remove it on recordings alone.

### P6-08 Fold one-line helpers and repeated tuple returns

`pipeline/target_realization.py` splits short logic into many single-use helpers: `_baseline_action_ids`, `_observations_by_identity`, `_operation_identities`, `_record_indexes`, `_enum_effect_kind`, `_enum_temporality`, `_enum_uca_type`, `_profile_id` (`return profile.target_id`, 2650), `_profile_digest` (2654), `_target_action_description` (1885, a pass-through), `_extension_slot_temporality` (2042, deletes its unused argument), and the four-step selection chain `_resolve_response_selection` → `_normalize_response_selection` → `_apply_selection_verifier` → `_selection_diagnostic` (2257-2341). Several functions return the same anonymous 4-tuple of actions, slots, processes, and diagnostics (for example `_extension_compilation_result`, 2071-2084); one small result dataclass removes the repeated annotations.

The root `model_profiles.py` loader uses four one-call helpers (`_load_raw_profiles`, `_resolve_profile_dict`, `_extract_required_fields`, `_extract_optional_fields`) for about 30 lines of logic. Inline them.

### P6-09 Share the prompt-view helpers

`stpa/target_realization/provider.py` defines `_controller_prompt_view` (734), `_extension_target_prompt_view` (744), and `_operation_action_description` (808). `pipeline/target_realization.py` defines `_controller_prompt_view` (2551), `_target_prompt_view` (2564), `_operation_prompt_view` (2516), and `_target_action_description` (1885). Both description helpers wrap `target_operation_action_description`. The views feed prompts, so move one copy next to the models and confirm that recorded prompts render byte-identically.

## 4. Suggested lanes and collisions

| Lane | Findings | Files | Notes |
| --- | --- | --- | --- |
| L1 models | P6-01, P6-02 | `models/target_realization.py`, `models/__init__.py` | The hub edit overlaps other slices that export through `models/__init__.py`; land the slice share and the hub cleanup together or sequence them. |
| L2 discovery | P6-03, P6-05 | `target_discovery/**` | Self-contained. Needs an owner decision on active inspection. Keep the contract codes. |
| L3 strict schema | P6-04 | `strict_schema.py`, `stpa/infra/llm.py`, docs | Coordinate with P2 because it touches `stpa/infra/llm.py`. |
| L4 realization trims | P6-06, P6-08, P6-09 | `pipeline/target_realization.py`, `provider.py`, `pipeline/__init__.py`, `model_profiles.py` | Replay-safe. Do this lane before L5 to shrink the diff. |
| L5 effective view | P6-07 | `pipeline/target_realization.py`, `models/target_realization.py` | Option (a) is replay-safe; options (b) and (c) need re-recording. |

No in-flight branch touches these files.

## 5. Checked and rejected

- **`target_discovery/transport.py` versus `stpa/infra/llm.py`:** different protocols (MCP SSE versus LLM HTTP). No shared code to extract.
- **`strict_schema.py` versus `request_schema.py`:** no overlapping function. Each transform does a different job.
- **Root `model_profiles.py` as a copy:** it is the implementation; the façade in `stpa/infra/` is the redundant layer (P2).
- **Re-matching in realization:** production reuses enrichment rows; only the fallback is dead (P6-06).
- **Target-derived ICA and extension paths:** live. Recorded runs call `extend_uncovered_operations` (latest 2026-10-07 21:29) and `enumerate_target_derived_icas` (latest 2026-10-07 15:06); 39 of the 170 artifacts since 2026-10-03 hold target-derived actions.
- **Extension `ica_slots` proposals versus the systematic slot enumeration (`_systematic_extension_slot_proposals`, 2000-2026):** deliberate. The prompt (`stpa/target_realization/prompts/extension_system.j2:10`) calls provider slots explanatory hypotheses, and the provider renders them for the verifier (`provider.py:804`).
- **Provider extension normalization and salvage (`provider.py:842-966`):** live repair paths for a known contradiction and for partial responses. No duplicate elsewhere.
- **`scenario_realization` (pipeline 303 and model 245 lines):** compact, one production caller (`pipeline/synthesis_defaults.py`).
- **`capability_profile.py` Stage 2 fields and `resolve_*`:** live through the projection contracts. Enum types such as `DataSensitivity`, `BoundaryConfidence`, and `MemoryType` serve as field types. `data_flows`, `memory_mechanisms`, `entry_point_evidence`, and `tool_inventory_evidence` have no `src` reader but are part of `data/schemas/capability-profile.yaml`, so they stay.
- **vulture hits on pydantic validators and enum members:** false positives.

## 6. Out of slice

- `stpa/infra/model_profiles.py` re-export façade (P2), used by `stpa/pipeline/llm_config.py`, `stpa/infra/__init__.py`, and two tests, and pinned by the import rules `stpa-model-profiles-reexports-shared-leaf` and `shared-model-profiles-leaf`.
- Copies of `manifest.atomic_write_text` (15 `src` users) in `stpa/scenario_prod/target_profile_publication.py:40-68` and `stpa/system_model/risk_coverage_review.py:~910-933`.
- The remainder of the `models/__init__.py` hub outside this slice.
- vulture hits on `stpa/infra/manifest.py` fields.
- `replay_gate.py` parallels with orch replay tooling (cross-cutting review).
