# P7 refactoring review: producer models, data, CLI, report, STPA pipeline

Slice: `asago-scenario-generator` at HEAD `04bdee66`, paths `src/asago_scenario_generator/{models,data,cli,report}/`, `stpa/models/`, `stpa/pipeline/`, plus the `stpa/scenario_prod/attack_shape.py` shim and `stpa/scenario_prod/enrichment.py` that the models feed.
Mode: read-only review. No producer file changed. Experiments ran in a scratch copy under `/tmp/asago-refactor-review/scratch/P7-models-data/hub/`.

## Summary

The slice holds about 2,000 removable or collapsible source lines, most of them in three places:

1. Two re-export hub packages (`models/__init__.py`, `stpa/models/__init__.py`) and two compatibility facades carry about 900 lines that production code does not need. A scratch experiment proves the hubs are removable: with both hubs emptied and two import lines redirected, every one of the 195 producer modules imports in a fresh process, and the unit suite passes except for the 4 test modules that import from the hubs.
2. The envelope `consumer_hints` and `system_context` enrichment (about 340 source lines, about 1,700 test and feature lines) computes fields that no downstream reader consumes, using keyword and phrase matching that the producer guide forbids for semantic choices.
3. Threat gating (`data/threat_gating.py`, `models/threat_scope.py`, about 330 lines) is a general gating engine whose production use is one lookup: the attack-pattern IDs of in-scope threats.

The remaining findings are smaller: canonical-JSON reimplementations, unused condition kinds and the LAAF taxonomy axis, compatibility aliases in `execution_classification.py`, duck-typed access in the HTML report, and a few dead helpers.

## Evidence base

- Vulture dead and test-only lists filtered to the slice (`scratch/P7-models-data/dead.txt`, `testonly.txt`). Almost every "unused method" hit is a pydantic `@field_validator` or `@model_validator`, which pydantic calls; those hits are false positives.
- AST import map and public-name reference counts (`scratch/P7-models-data/imports.py`, `usage.py`, outputs `ap_imports.txt`, `usage1.txt`).
- Orch reachability: the `generate` argv in `asago-orch/config/projects.yaml`, plus `rg` over orch `src/`, `config/`, `scripts/`.
- Production coverage: `/tmp/asago-refactor-review/coverage/producer-modules.tsv` and `producer-functions.tsv`. These producer tables are provisional: the recordings stop replaying at stage 5, so `stpa/scenario_prod/` and later code is unmeasured, not unused.
- Hub-removal experiment (P7-01, P7-02): scratch copy of tracked HEAD files; both hub `__init__.py` files reduced to a docstring; `data/threat_gating.py:31` and `data/loaders.py:18` redirected to the defining submodules. Results:
  - Fresh-process `import` of each of the 195 modules: 0 failures.
  - `pytest tests -n 8`: 6,112 passed, 3 skipped, 1 failed, 4 collection errors. The failure is `test_acceptance_hygiene_checks.py::test_repository_satisfies_the_hygiene_rules`, which needs a git checkout (scratch has no `.git`). The 4 errors are exactly the test modules that import from the hubs: `tests/stpa/test_envelope_enrichment_property.py`, `tests/test_conversational_patterns.py`, `tests/test_threat_gating.py`, `tests/test_threat_surface_derivation_property.py`.
  - The `omission_evidence` lazy import in `stpa/models/scenario_spec.py:286-297` claims a cycle through "asago.models package init". With a module-level import added, all 195 modules still import, with and without the hubs. The comment's cycle no longer exists at HEAD.

## In-flight branches

| Branch | Last commit | Merged into HEAD | Overlap with this slice |
| --- | --- | --- | --- |
| `w3/int-32` (contains `w3/p-order`) | 2026-10-08 01:17 | no | Removes `ScenarioSpec.execution_contract` (`stpa/models/scenario_spec.py:175-179`). Do not duplicate; coordinate edits to `scenario_spec.py`. |
| `w3/tree-exp` | 2026-10-07 12:18 | no (132 commits behind HEAD) | Adds 83 lines to `cli/synthesis.py`. Edits to the CLI conflict textually; none of the findings below need to touch it except P7-12. |

## Findings

LOC counts are physical lines from `wc -l`. "Replay-safe" means a recorded producer run replays with identical provider requests and identical published artifacts.

### P7-01 Delete the `models/__init__.py` re-export hub

- Evidence: `models/__init__.py` (407 lines, about 190 re-exported names). Source importers: only `data/threat_gating.py:31` (`CapabilityProfile`) and `data/loaders.py:18` (`EvidenceSpan`, `MitigationRef`, `RiskCard`). Test importers: `tests/test_threat_surface_derivation_property.py:33`, `tests/test_conversational_patterns.py:18`, `tests/test_threat_gating.py:22`. The scratch experiment above shows no import-order side effect.
- Change: reduce the file to a docstring; redirect 2 source and 3 test imports to the defining submodules.
- Size: about -405 source lines; about 5 test lines changed.
- Risk: low. Replay-safe (no runtime value changes).
- Lane: mechanical; one commit.

### P7-02 Delete the `stpa/models/__init__.py` re-export hub

- Evidence: 266 lines; zero source importers. Test users: `tests/stpa/test_envelope_enrichment_property.py:50,588` (class `TestEnrichmentModelExports` asserts the hub exports) and `tests/test_removed_surfaces.py:77,83` (asserts names are absent, still passes with an empty hub).
- Change: reduce to a docstring; delete `TestEnrichmentModelExports` (about 30 lines); redirect the line-50 import.
- Size: about -265 source, about -30 test.
- Risk: low. Replay-safe.
- Lane: mechanical; can share a commit with P7-01.

### P7-03 Delete the `models/attack_pattern.py` compatibility facade

- Evidence: 194 lines, a `__getattr__` facade over the `attack_pattern_*` modules. Its only source importer is `models/__init__.py` (gone after P7-01). Seventeen test and acceptance files import from it; one reaches a private name (`_canonical_json`) through `__getattr__`.
- Change: rewrite the 17 test imports to `attack_pattern_contracts`, `attack_pattern_chain`, `attack_pattern_projection`, `attack_pattern_digests`, `attack_pattern_validation`; delete the facade.
- Size: about -194 source; about 17 test import blocks changed.
- Risk: low. Replay-safe.
- Lane: mechanical; after P7-01.

### P7-04 Delete the `stpa/scenario_prod/attack_shape.py` re-export shim

- Evidence: 47 lines that only re-export `stpa/models/attack_shape.py`. Importers: `stpa/scenario_prod/handoff.py:69`, `tests/stpa/test_scenario_handoff_v4.py:19-20`, `tests/stpa/test_attack_shape.py:19`.
- Change: point the three importers at `stpa.models.attack_shape`; delete the shim.
- Size: -47 source; 3 import lines.
- Risk: low. Replay-safe.
- Lane: mechanical. Coordinate with the P4 (scenario_prod) reviewer, who owns `handoff.py`.

### P7-05 Remove envelope `consumer_hints` and `system_context` enrichment

- Evidence:
  - Producer: `stpa/scenario_prod/enrichment.py` (274 lines), the call sites in `stpa/scenario_prod/assembly.py:24,43-44,64-91`, and the model fields in `stpa/models/scenario_envelope.py:57-87`.
  - The values come from keyword and phrase lists (`_TOOL_KEYWORDS`, `_MULTI_TURN_PHRASES`, `_contains_any_keyword`, `_narrative_indicates_multi_turn`). The producer `CLAUDE.md` assigns semantic choices to the LLM, so this style violates the guide.
  - `primary_attack_zone` is never passed. Neither field appears in the handoff v4 schema. No reader exists in the consumer, orch, or `report/`.
  - The fields' only effect: they enter the manifest `scenario_collection` digest (`pipeline/synthesis_manifest.py:410-412`).
  - Coverage: unmeasured (stage 5+); tests exercise all functions.
- Tests to delete: `tests/stpa/test_envelope_enrichment.py` (842), `tests/stpa/test_envelope_enrichment_property.py` (610), `features/envelope_umcf_system_context.feature` (118), `features/envelope_8b06_consumer_hints.feature` (157), plus their `acceptance/` handlers.
- Size: about -340 source, about -1,730 test and feature lines.
- Risk: medium. Not replay-identical: the manifest `scenario_collection` digest changes for every run. Provider requests do not change, because no prompt reads these fields.
- Lane: behavior change; needs owner sign-off on the manifest digest change. Coordinate with P4.

### P7-06 Consolidate canonical JSON and NFC reimplementations onto `models/canonical.py`

- Evidence: `models/canonical.py:96-146` defines `normalize_unicode`, `canonical_json_bytes`, `compute_framed_digest`. Reimplementations:
  - `pipeline/projection_contracts.py:61-108`: byte-identical behavior (same NFC rule, same collision checks, same `json.dumps` arguments, same `domain + NUL` frame). Out of slice (pipeline lane).
  - `stpa/models/scenario_context.py:386-423` (`semantic_digest`, `_canonical_json`, `_normalize`): identical output for valid input. It differs only by not rejecting non-string keys or NFC key collisions.
  - `pipeline/obligation_contracts.py:50-75` (`_nfc`): the same input normalization with different error text. Out of slice.
  - `data/canonical.py` (`_nfc`, `_canonical_json` without NFC): used by `data/taxonomy_pins.py` and one test.
- Not a duplicate: `models/attack_pattern_digests.py:50-95` sorts `_UNORDERED_FIELDS` before hashing, so its digests differ by design. `stpa/infra/canonical_ids.py` allocates IDs and is unrelated.
- Size: about -80 to -120 source lines across the four sites.
- Risk: low. Replay-safe when digests stay byte-identical. Pin this with a test that compares old and new digests over recorded `scenario_context` and projection payloads before deleting the old functions.
- Lane: mechanical with a digest-equality guard; split per site.

### P7-07 Collapse threat gating to the one lookup production uses

- Evidence: production calls only `determine_threat_scope(profile).in_scope[*].attack_pattern_ids` (`pipeline/taxonomy_inputs.py:107-114`). The following are unused in production: path parameters, `out_of_scope`, `threat_name`, `gating_reason`, and the gating log output. Every pattern's `threat_id` exists in `owasp-agentic-threats-v1.1.yaml`, so that file contributes only ordering and names.
- Files: `data/threat_gating.py` (292), `models/threat_scope.py` (39).
- Change: replace both with a function of about 30 lines that returns the ordered pattern IDs for the profile's in-scope threats.
- Tests: `tests/test_threat_gating.py` (595) shrinks to a focused test of about 80 lines; other tests that reference `threat_scope` need import updates.
- Size: about -300 source, about -500 test.
- Risk: medium. The returned pattern-ID order must stay identical, or the taxonomy inputs digest and prompt ordering change. Guard with an equality test over the three recorded profiles (klarna, airbnb, occiai).
- Lane: refactor with an output-equality guard.

### P7-08 Trim unused condition kinds and the LAAF taxonomy axis

- Evidence: the bundled catalog uses only `op: existence` (16 occurrences). `EqualityCondition`, `MembershipCondition`, `PropertyMatchCondition` (`models/attack_pattern_contracts.py:145-202`) have no source consumer outside the `attack_pattern_*` modules. Coverage marks `_membership_values_unique`, `_validate_membership_values`, `MembershipCondition.unique_values` as tests-only and `PropertyMatchCondition.matching_type_and_path` as never executed. `All`, `Any`, `Not` stay, because `pipeline/projection_contracts.py` evaluates them.
- LAAF axis: production calls `load_taxonomy_resolver()` with no arguments (`pipeline/taxonomy_inputs.py:36`). LAAF pins and identifiers appear only in `tests/test_taxonomy_pins.py`. Every catalog entry has `laaf: null`.
- Size: about -80 to -150 source; tests in proportion.
- Risk: medium. The condition union and the `laaf` key are part of the catalog schema and the mapping-set digest. Removing the key changes digests unless the serializer keeps emitting `laaf: null`.
- Lane: schema change; decide with the taxonomy owner. Lower priority than P7-01 to P7-07.

### P7-09 Remove compatibility surfaces from `execution_classification.py`

- Evidence (`stpa/models/execution_classification.py`, 846 lines, 89.7% production coverage):
  - Unused compatibility properties: `ExecutionTargetProfile.environment_id`, `ExecutionTargetProfile.authority`, `TargetSemanticInterpretation.agreement`. `profile_id` has one test user (`tests/stpa/test_stpa_producer_seams.py`).
  - Alias constants `EXECUTION_TARGET_PROFILE_DIGEST_FRAME` (line 27) and `MCP_INVENTORY_DIGEST_FRAME` (line 29) only rename the schema-version constants used at lines 265 and 621. Inlining them is trivial.
  - `_freeze_json` duplicates the canonical freeze helpers. `_input_schema_argument_names` duplicates logic in `McpToolObservation.validate_observation` (about lines 245-253).
- Not removable: the simulation branch (`ProfileBasis.simulation`, `SimulationBehavior`, about lines 317-346 and 689-713). It is in the mirrored `target-profile-v1` schema, `pipeline/synthesis_defaults.py:463` and `pipeline/synthesis_scenarios.py:148` branch on it, and orch's `qualification/target_profile.py:55` types `source_protocol` as `Literal["mcp", "simulation"]`. Removing it is a cross-repository contract change.
- Size: about -40 to -60 source.
- Risk: low for the properties and aliases (replay-safe). Coordinate the simulation branch with the orch target-profile owner if anyone wants it removed.
- Lane: mechanical.

### P7-10 Replace duck-typed access in `report/synthesis.py` with typed attribute access

- Evidence: `report/synthesis.py` (482 lines) reads every input through `_value(obj, *names)` and `_items(obj, *names)` (lines 254-282), with fallback names that the current models do not define: `"envelopes"`, `"routes"`, `"gaps"`, `"id"`, `"obligation_refs"`, `"trace_refs"`, `"scenario_generation_status"`. The report is rendered non-fatally (`pipeline/synthesis_persist.py:167`). Orch and the consumer do not read `synthesis-report.html`.
- Change: type the `render_synthesis_report` parameters and drop the fallback names.
- Size: about -60 to -100 source.
- Risk: low. The HTML output is not part of any digest or contract. A fallback name that is in fact live would silently blank a report cell, so compare rendered HTML before and after on a recorded run.
- Lane: mechanical. Alternative: delete the report entirely if no one reads it (owner decision; -482 source and the report tests in `tests/test_synthesis.py`).

### P7-11 Delete small dead or obsolete helpers

| Item | Evidence | Size | Risk |
| --- | --- | --- | --- |
| `data/loaders.py:21-45` `_UniqueKeyLoader`, `_construct_unique_mapping`, `load_yaml_strict` | No reference in `src/`, `tests/`, `acceptance/`, `scripts/`; coverage says never executed. | -25 | low, replay-safe |
| `data/loaders.py:236-243` empty section headers ("Attack Goals Taxonomy", "Threat-goal affinity map") | Leftovers from deleted loaders. | -8 | none |
| `stpa/models/scenario_context.py:290-326` `_legacy_context_digest`, `_drop_unset_action_semantics` | Accepts contexts written before typed action semantics. No test references them. The only reload is the in-process round trip at `pipeline/scenario_realization.py:102`. | -25 | low-medium: loading an older saved `scenario_context` would then fail. Confirm no `--reuse` path reloads pre-semantics contexts. |
| `stpa/models/scenario_spec.py:286-297` lazy `omission_evidence` import | The cycle the comment describes no longer exists (experiment above). Type the field as `OmissionEvidenceBasis \| None` and drop the validator. | -12 | low; check the dumped JSON is unchanged (the field already validates to that type). Coordinate with `w3/int-32`. |

### P7-12 Remove the `--execution-target-profile` CLI alias

- Evidence: `cli/synthesis.py:41-42` declares `--execution-target-profile` as a second name for `--target-profile`. Orch `src/`, `config/`, and `scripts/`, plus producer `scripts/` and `docs/development/`, never pass the alias. The `execution-target-profile.json` hits in tests are file names, not the option.
- Size: -1 source line.
- Risk: low. Conflicts textually with `w3/tree-exp`.

## Rejected candidates

- Vulture "unused method" hits on pydantic validators, the `_missing_` enum hook, and the facade `__getattr__`: the framework or interpreter calls them.
- `stpa/models/execution_classification.py` as a whole: live. The CLI loads `ExecutionTargetProfile` from orch's discover output, and it has 16 source references.
- `stpa/infra/canonical_ids.py`: ID allocation, not a canonical-JSON duplicate.
- `models/attack_pattern_digests.py` hashing: its unordered-field sorting changes digests, so merging it into `models/canonical.py` is not a pure consolidation.
- `stpa/pipeline/llm_config.py:59` `resolve_llm_client_from_env`: vulture lists it as test-only, but `resolve_llm_client` (line 87) calls it whenever no `--profile` is given. It is a live CLI path that orch does not take.
- `--loss-analysis`, `--live-stage`, `--max-live-requests`, `--max-workers`, `--replay-calls`, `--replay-fill`: orch never passes them. `--replay-*` and `--max-workers` appear in producer `scripts/`, and the live-stage options are operator controls for private-model work. Keep them unless the producer owner retires them.
- `models/attack_pattern_projection.py` and `attack_pattern_chain.py`: 100% production coverage through the projection pipeline.
- Small `stpa/models` modules (`run_identity`, `_validation`, `target_subject_model`, `ica_enumeration` helpers, `causal_factor.collect_source_ids` and `namespace_for`): live.

## Out-of-slice notes

- Unreferenced data files (read-only data; not counted as LOC): `owasp-llm-top10`, `owasp-agentic-top10`, `nist-ai-100-2`, `attack-goals`, `threat-goal-affinity`, `schemas/attack-tree.yaml`, `behavior-spec-format`, `staging/*.md` under `data/`. No `src/` code loads them, and no path is built from a variable that could reach them (all `DATA_ROOT` joins are literal). Delete them in a data-cleanup commit after checking that no doc or script cites them.
- `pipeline/projection_contracts.py:61-108` and `pipeline/obligation_contracts.py:50-75` belong to the pipeline reviewer; P7-06 depends on them.
- `stpa/scenario_prod/handoff.py` and `assembly.py` belong to P4; P7-04 and P7-05 touch them.

## Suggested order

1. P7-01, P7-02, P7-03, P7-04 (mechanical, replay-safe, about -910 source).
2. P7-11, P7-12, P7-09 property and alias parts (mechanical).
3. P7-06 with digest-equality guards.
4. P7-07 with an order-equality guard.
5. P7-10.
6. P7-05 and P7-08 after owner decisions (digest and schema changes).

Run the producer gates (`./scripts/quality.sh`, `./scripts/acceptance.sh`, `uv run pytest tests/ -q`) and a replay of the `w3b1` recordings after each group.
