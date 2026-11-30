# P5 refactoring review: producer synthesis pipeline, projection, and obligation planning

Reviewed checkout: producer `asago-scenario-generator`, branch `main`, HEAD `04bdee66`
(2026-10-08). Read-only review; no repository, git, or live-model state was changed.
Scratch scripts live under `/tmp/asago-refactor-review/scratch/P5-pipeline/`
(`imports.py` builds an ast import graph into `edges.json`; `who.py`, `tests_for.py`, and
`cycles.py` query it).

Scope (13,155 source lines, measured): `pipeline/synthesis*.py`, `pipeline/projection_*.py`,
`pipeline/obligation_{planner,contracts,consideration,persistence}.py`,
`pipeline/{taxonomy_inputs,model_runtime,control_action_enrichment,governance_rows,risk_pattern_crosswalk,evidence_inventory,__init__}.py`,
`models/{obligation_plan,obligation_consideration,obligation_accounting,obligation_funnel}.py`,
and `cli/synthesis.py`. Paths are relative to `src/asago_scenario_generator/` unless they
start with `tests/` or `acceptance/`.

## Bottom line

The slice can drop **about 950-1,200 source lines and 500-750 test lines**. About 1,050
source lines of that are replay-safe: rendered prompts, plan bytes, and persisted artifacts
stay byte-identical. Only the manifest cleanup (P5-10, about 70 lines) changes an output
file, and it needs a replay-gate re-baseline but no new model calls.

Answers to the slice questions:

- **Is the synthesis split earning its keep?** Mostly yes. The ten `synthesis*` modules
  follow the stage order and have no hidden cycles. The weight is in scaffolding, not the
  split: 19 `Protocol` port classes that nothing type-checks (P5-01, about 310 lines),
  persistence/report/manifest ports that no caller overrides (P5-02), and defensive
  fallbacks that production never takes (P5-03).
- **Does `synthesis_defaults.py` duplicate config defaults?** No. It holds the default
  *adapter implementations* (the production stage wiring), not configuration values. It
  does repeat `model_runtime or ModelRuntime.for_inputs(inputs)` 7 times and
  `obligation_adapter or _resolve_obligation_provider(...)` 4 times, although
  `_run_synthesis` always supplies both (P5-03). It also hosts about 100 lines of
  scenario-context logic that belongs next to `synthesis_scenarios.py` (P5-04).
- **Do the 28 local imports hide a cycle?** No. `cycles.py` hoists every local import in
  the slice (29 in `synthesis_defaults.py`, 14 in `synthesis_scenarios.py`, 9 in
  `synthesis_consideration.py`, and others) and finds zero cycles in `synthesis_*`. The one
  cyclic local import is in `pipeline/obligation_consideration.py`
  (-> `stpa.obligation_aware.ica_verification`). The local imports are lazy loading: 19
  of 32 targets are already loaded once `pipeline.synthesis` is imported; hoisting the
  other 13 adds about 0.12 s and pulls in `openai` and `httpx`. Hoisting saves no lines.
  Leave them, or hoist the 19 redundant ones as a style pass.
- **`projection_allocation` vs `projection_allocator`:** not duplicates. Allocation owns
  per-pattern state and ingress/slot gating; the allocator owns round-robin budget
  allocation. They share `_PatternProjectionState` and could merge, but merging only saves
  imports.
- **`obligation_contracts` vs `projection_contracts`:** no overlap in model meaning. Both
  carry a private copy of the canonical JSON/NFC/digest rules that `models/canonical.py`
  already defines (P5-05). The real duplication is `obligation_contracts` input models
  versus `models/obligation_plan` output models (P5-06).
- **`pipeline/obligation_consideration` vs `models/obligation_consideration`:** not
  duplicates. The model module defines schemas and validators; the pipeline module
  builds and accounts. The real duplicate of the pipeline brief builder and batcher lives
  in `stpa/obligation_aware/routing.py` (P5-13).
- **Generate options orch never passes:** orch never passes `--loss-analysis`,
  `--max-workers`, `--replay-calls`, `--replay-fill`, `--live-stage`, or
  `--max-live-requests` (`asago-orch/config/projects.yaml:193-222`). All are owner
  features: the replay gate uses `--replay-calls`, the README documents the replay-fill
  and live-stage controls, and `--loss-analysis` serves gold-guarded pinned inputs. Their
  in-slice footprint is small (`synthesis_types.py:93`, `synthesis_defaults.py:178,213,559-561`).
  Keep them; nothing to remove here.
- **In-flight branches:** all three are unmerged and stale. `w2/p-gen` (4 commits, 168
  behind) adds a parameter to `ScenariosPort` and `synthesis_defaults`. `w3/tree-exp`
  (1 commit, 132 behind) edits `SynthesisInputs` and `_default_scenarios`. `w2/p-tax-d2`
  (1 commit, 147 behind) adds a stop reason to `models/obligation_funnel.py` and
  `pipeline/obligation_consideration.py:430-437`. Land or abandon them before lanes A and
  B touch those files.

## Summary table

LOC values are estimates unless marked measured. "Replay-safe" means recorded prompts,
plan YAML, and persisted artifacts stay byte-identical.

| ID | Finding | Files | Src LOC | Test LOC | Risk | Replay-safe | Lane |
| --- | --- | --- | --- | --- | --- | --- | --- |
| P5-01 | Delete 19 unenforced `Protocol` port classes | synthesis_types, synthesis_persist | -310 (measured block 205-515) | 0 | Low | Yes | A |
| P5-02 | Delete persistence/report/manifest ports that no caller overrides | synthesis_types, synthesis_persist | -70 | -5 | Low | Yes | A |
| P5-03 | Remove dead runtime/provider fallbacks, adapter null checks, and `slot_evidence` fallbacks | synthesis_defaults, synthesis_scenarios, synthesis_consideration | -60 | -5 | Low | Yes | A |
| P5-04 | Move scenario-context builders out of `synthesis_defaults` | synthesis_defaults, synthesis_scenarios | ~0 (move) | import edits | Low | Yes | A |
| P5-05 | Use `models/canonical` for canonical JSON, NFC, and framed digests | projection_contracts, obligation_contracts | -70 | -40 | Low | Yes (byte-identical) | B |
| P5-06 | Collapse the parallel planner input models into `models/obligation_plan` | obligation_contracts, obligation_planner, models/obligation_plan | -120 to -180 | -30 | Medium | Yes, if plan digest unchanged | B |
| P5-07 | Drop `ProjectedCandidate` fields nothing reads and their re-verification | projection_contracts, projection_candidates, projection_requirements | -180 to -230 | -400 to -600 | Medium | Yes (fields not persisted) | B |
| P5-08 | Remove the private `as _X` re-exports from `synthesis.py` | synthesis, tests, replay_gate | -15 | import edits | Low | Yes | A |
| P5-09 | Replace 5-value argument threading in the planner with one context object | obligation_planner | -80 | 0 | Low | Yes | B |
| P5-10 | Drop duplicate flat `*_digest` keys, constant blocks, and the unused `counts` parameter from the manifest | synthesis_manifest | -70 | -20 | Low | **No** (manifest bytes) | C |
| P5-11 | Delete `CompatibilityPolicyInput` | obligation_contracts | -10 | -10 | Low | Yes | B |
| P5-12 | Reuse the qualification helpers in `compute_authoritative_catalog_pin` | projection_qualification | -15 | 0 | Low | Yes (error text only) | B |
| P5-13 | One neutral-brief builder and batcher (pipeline vs `stpa/obligation_aware/routing.py`) | pipeline/obligation_consideration, stpa/obligation_aware/routing | -60 | -10 | Low | Yes | B (coordinate with P3) |
| P5-14 | Inline the constant `retain_deferred` flag and one-line projection helpers | projection_authoritative, projection_qualification | -25 | -5 | Low | Yes | B |

## Findings

### P5-01: Delete 19 unenforced `Protocol` port classes

- Evidence: `pipeline/synthesis_types.py:205-515` defines `CapabilityPort` through
  `ReportPort` (19 classes, measured 310 lines). They appear only as annotations on
  `SynthesisAdapters` fields and in three `synthesis_persist.py` annotations
  (`PersistArtifactPort`, `PersistManifestPort`, `ReportPort`). No test or acceptance file
  references a `*Port` name. `scripts/quality.sh` runs Ruff only, so no type checker
  enforces them. Several signatures already disagree with the real defaults, which accept
  `**_`.
- Change: annotate `SynthesisAdapters` fields as `Callable[..., Any] | None` and delete the
  classes.
- Conflict: `w2/p-gen` adds `excluded_constraint_ids` to `ScenariosPort`. The conflict is
  one line; resolve by dropping it.

### P5-02: Delete persistence, report, and manifest ports that no caller overrides

- Evidence: callers of `run_synthesis` are `cli/synthesis.py` (overrides only
  `build_taxonomy_inputs`), three acceptance handlers, and tests. None overrides
  `persist_plan`, `persist_consideration`, `persist_accounting`, `persist_realization`,
  `report`, or `manifest`. Only `persist_target_realization` is overridden, in one test
  (`tests/test_synthesis.py:2594-2616`).
- Dead code: the writer branches in `pipeline/synthesis_persist.py` (about lines 62-70,
  89-94, 102-119, 128-133, 154-165) and the matching `SynthesisAdapters` fields.
- Keep `persist_target_realization`.

### P5-03: Remove dead fallbacks in the default adapters and wrappers

- Evidence:
  - `synthesis_defaults.py:148, 200, 231, 412, 472, 521`: `model_runtime or ModelRuntime.for_inputs(inputs)`.
  - `synthesis_defaults.py:268, 298, 337, 363`: `obligation_adapter or _resolve_obligation_provider(...)`.
  - `_run_synthesis` always builds `model_runtime`, and `_ensure_obligation_provider` binds the adapter before any default runs.
  - `synthesis_scenarios.py:235, 384`: `ica_enumeration if slot_evidence is None else slot_evidence`; `synthesis.py` always passes `slot_evidence`.
  - The `_run_*` wrappers null-check adapters that the defaults always fill. Only `build_taxonomy_inputs`, the persistence ports, `report`, `manifest`, and `model_runtime` can be `None`.
- Test impact: `tests/stpa/test_handoff_authority.py:465` calls `synthesis._default_scenarios`
  without `model_runtime`; it must pass `ModelRuntime.for_inputs(inputs)`.

### P5-04: Move scenario-context builders out of `synthesis_defaults`

- Evidence: `synthesis_defaults.py:566-716` (`_consideration_identity`, `_findings_by_ica`,
  `_build_synthesis_scenario_contexts`) is scenario-context logic, not adapter wiring.
  `tests/test_governance_end_to_end.py:19`, `tests/test_governance_slot_prompt.py:238`,
  `tests/test_governance_stage.py:7`, and `tests/test_synthesis.py:68` import from there.
- Change: move to `synthesis_scenarios.py`. This is a clarity move with no LOC saving.

### P5-05: Use `models/canonical` for canonical JSON, NFC, and digests

- Evidence: `projection_contracts.py:61-108` (`canonical_json_bytes`, `_canonical_json`,
  `_normalize_unicode`, `_normalized_mapping`, `_digest`) reimplements
  `models/canonical.py:96-146` (`normalize_unicode`, `canonical_json_bytes`,
  `compute_framed_digest`). The `json.dumps` arguments, NFC rule, key checks, and
  `domain + NUL` frame are identical, so the bytes are identical. The only differences:
  collision error text, tuple preservation inside the normalizer (invisible after
  `json.dumps`), and `models/canonical` also accepts nested `BaseModel` values.
  `obligation_contracts.py:51-77` has a third copy (`_nfc`, `_normalize_input_*`) that
  leaves `BaseModel` instances intact; keep that distinction as a thin wrapper.
  `_content_pin` (`projection_contracts.py:1000`) is a one-line alias of `_digest`.
- Test impact: `tests/test_projection_contracts_property.py` and
  `TestRemainingProjectionHelpers` in `tests/test_projected_candidates.py:2513-2547` test the
  private copies.
- Coordinate with P7-06, which proposes the same unification from the models side.

### P5-06: Collapse the parallel planner input models

- Evidence: `pipeline/obligation_contracts.py` and `models/obligation_plan.py` define
  field-identical pairs: `RiskEvidenceInput`/`RiskEvidence`,
  `MitigationInput`/`MitigationReference`, `RiskCardInput`/`RiskReference`,
  `ConflictingFactReading`/`ConflictingFactReadingEvidence`, and
  `QualificationFact`/`QualificationFactEvidence` (same validator and serializer). The
  planner converts between them with `model_dump` round trips
  (`obligation_planner.py:309, 326-330`). The mapping-pin key check exists in both
  `TaxonomyObligationInputs` and `TaxonomyObligationPlan`. Five closed base models
  coexist (`ClosedCanonicalModel`, `ContractModel`, `_ContractModel`, `_InputModel`,
  `ProjectionModel`).
- Change: have the input side reuse the `models/obligation_plan` classes (or a shared
  base) and delete the conversions.
- Verify: the plan's `semantic_digest` and YAML must stay identical. Run the planner on
  a saved orch input before and after.

### P5-07: Drop `ProjectedCandidate` fields that nothing reads

- Evidence: `projection_contracts.py:644-695`. `git grep` outside `pipeline/projection_*`
  finds no reader of `execution_requirements`, `execution_requirements_digest`,
  `complexity_inputs`, `projected_mappings`, `ingress_controllability`,
  `chain_semantic_revision`, or `requirement_derivation_version`. The planner reads only
  `candidate_id`, `pattern_id`, `canonical_ingress`, and `projection.bindings`.
  `_candidate_v2_id` (`projection_contracts.py:1036`) hashes only the projection, so IDs
  are unaffected. `CandidateComplexityInputs` is computed twice
  (`projection_candidates.py:113-132` and `projection_contracts.py:826-859`) and then
  compared. The validator re-derives the digest, mappings, and complexity.
- Keep requirement derivation as a gate. Saved orch plans contain 56-94
  `unsupported_requirement_derivation` outcomes per run, so
  `_derive_execution_requirements` decides which candidates survive. Run it and discard
  the result instead of storing and re-verifying it.
- Removable: `CandidateComplexityInputs`, `ProjectedMapping` and its helpers
  (`projection_contracts.py:621-643, 810-859, 1004-1035`),
  `compute_execution_requirements_digest`, `_verify_execution_requirements_digest`, and
  the duplicate complexity code in `projection_candidates.py`.
- Test impact: about 20 tests in `tests/test_projected_candidates.py` (3,006 lines) cover
  these fields (for example 618, 689, 1249, 1267, 1874-1972, 2814).

### P5-08: Remove private re-exports from `synthesis.py`

- Evidence: `pipeline/synthesis.py` re-exports 15 private names with `as _X` aliases so
  that tests and `replay_gate.py` can reach them through `synthesis`.
- Change: import from the owning module.

### P5-09: Replace argument threading in the planner with a context object

- Evidence: `obligation_planner.py` passes `batch`, `candidates_by_pattern`,
  `deferred_ids`, `qualification_traces`, and `rejected_by_pattern` unchanged through
  `_build_obligation_rows` -> `_rows_for_risk` -> `_build_obligation` ->
  `_build_pattern_obligation` (up to 9 arguments per call).
- Change: one frozen `_PlanningContext` dataclass.

### P5-10: Remove duplicate and constant manifest content (behavior-changing)

- Evidence: `synthesis_manifest.py:89-148` writes about 19 flat `*_digest` keys that copy
  `source_artifacts[...]["semantic_digest"]`. No reader exists in the producer, orch, or
  consumer. The `resume` (177) and `report` (187) blocks are constant.
  `_manifest_source_artifacts` takes `counts` only to `del` it (354).
- Replay: `replay_gate` compares `synthesis-manifest.yaml`, so this needs a re-baseline.
  No model calls change.

### P5-11: Delete `CompatibilityPolicyInput`

- Evidence: `obligation_contracts.py:497-500, 515`. Nothing reads
  `allow_legacy_keyword_matches`. The inputs are not digested into the plan
  (`git grep -n "compatibility_policy" -- src` finds only the definition). Test
  references: `tests/test_obligation_planner_contract.py:331, 981-983`,
  `tests/test_obligation_planner.py:771`, `tests/helpers/obligation_factory.py:106`, and
  `acceptance/runtime_obligation_fixture.py:204`.

### P5-12: Reuse qualification helpers in `compute_authoritative_catalog_pin`

- Evidence: `projection_qualification.py:389-412` re-implements
  `_qualify_authoritative_pattern`, `_resolve_qualified_patterns`, and
  `_catalog_content_pin` (90-133, 38-45). The only difference is that the copy skips the
  `canonical_chain` key check and the error wrap, which affect error text only.

### P5-13: Keep one neutral-brief builder and one batcher

- Evidence: `stpa/obligation_aware/routing.py:142-226` (`build_neutral_brief`,
  `build_neutral_briefs`, `create_obligation_batches`) duplicates
  `pipeline/obligation_consideration.py:79-212` (`build_neutral_obligation_briefs`,
  `batch_neutral_obligation_briefs`). Both build the same `NeutralObligationBrief`.
  Resource-reference order differs, but `NeutralObligationBrief.canonicalize_and_verify`
  canonicalizes it (`models/obligation_consideration.py:249-283`), so the outputs are
  equal. Production uses the pipeline builder (`synthesis_defaults.py:166-169`); routing
  uses its own batcher (`routing.py:83`) and builder when no briefs are passed
  (`routing.py:989`).
- The pipeline module also carries three aliases (`build_neutral_briefs`,
  `create_obligation_batches`, `derive_obligation_accounting` at lines 151, 212, 879), and
  `stpa/obligation_aware/__init__.py:41` aliases the other way.
- Change: have routing re-export the pipeline functions under its current names and
  delete its copies and the aliases. About 25 test files call `build_neutral_briefs`; keep
  that name so they do not change.
- P3 does not list this finding; the routing side is in P3's slice.

### P5-14: Inline constant flags and one-line helpers

- `project_authoritative_candidate_observations` (`projection_authoritative.py:222-246`)
  always passes `retain_deferred=True`, so the parameter of
  `_project_authoritative_observation` and `_deferred_projection_candidates` is constant.
- Trivial helpers in `projection_qualification.py`: `_resolve_projection_budget`,
  `_sorted_emitted_candidates`, `_limitation_key`, `_results_contain_unknown`, and
  `_results_contain_false`.

## Suggested lanes

- **Lane A (synthesis scaffolding, replay-safe):** P5-01, P5-02, P5-03, P5-04, P5-08.
  About 455 source lines. Wait for `w2/p-gen` and `w3/tree-exp` to land or be abandoned.
  Gate: `./scripts/quality.sh`, the full test suite, and `./scripts/acceptance.sh`.
- **Lane B (projection and planner contracts, replay-safe with a byte check):** P5-05,
  P5-06, P5-07, P5-09, P5-11, P5-12, P5-13, P5-14. About 560-680 source lines. Before and
  after, run the planner on a saved orch input and compare `taxonomy-obligation-plan.yaml`
  byte for byte. Coordinate P5-05 with P7-06 and P5-13 with the P3 routing lane. Wait for
  `w2/p-tax-d2` before editing `pipeline/obligation_consideration.py`.
- **Lane C (manifest, behavior-changing):** P5-10. Re-baseline the replay gate; no model
  calls.

## Checked and rejected

- **Merge `synthesis_*` modules.** The modules follow stage order and are at most 806
  lines. After lane A, `synthesis_types.py` drops to about 290 lines. Merging
  `synthesis_values.py` (103) or `synthesis_governance.py` (96) saves only imports.
- **Merge `projection_allocation` and `projection_allocator`.** The two modules are
  coupled but separate in role; merging saves about 20 import lines.
- **Hoist local imports.** No cycle (see the bottom line). Hoisting loads the provider
  stack at import time and saves no lines.
- **Remove unused generate options.** Every option orch omits has an owner use (replay
  gate, README-documented live controls, or pinned gold-guarded inputs).
- **Merge `pipeline/obligation_consideration` into `models/obligation_consideration`.**
  The roles differ (builders versus schemas).
- **Derive the unresolved-ICA stop-reason priority list from `ObligationStopReason`.**
  `pipeline/obligation_consideration.py:430-437` is an ordered priority list, not a copy
  of the `Literal`. Deriving it would hide the order. Keep both; `w2/p-tax-d2` edits both
  in the same commit.
- **Drop requirement derivation.** It is a live gate (see P5-07).

## Out-of-slice observations

- `stpa/obligation_aware/routing.py:142-226` duplicates the pipeline brief builder (P5-13).
- `models/attack_pattern_digests.py:60-94` and `stpa/models/scenario_context.py:386-423`
  carry further canonical-JSON copies (see P7-06).
- Producer production coverage data was not available, so dead-path claims rest on
  caller searches, the import graph, and saved orch run outputs.

## Verification commands

Run all commands from the producer checkout.

- `git grep -n "Port\b" -- src tests acceptance`: no `*Port` use outside `synthesis_types.py` and `synthesis_persist.py`.
- `git grep -n "compatibility_policy\|allow_legacy_keyword" -- src tests acceptance`: definition and test fixtures only.
- `for f in execution_requirements complexity_inputs projected_mappings ...; do git grep -l "\.$f\b" -- src | grep -v pipeline/projection_; done`: no output.
- `python3 /tmp/asago-refactor-review/scratch/P5-pipeline/cycles.py`: zero cyclic local imports in `synthesis_*`.
- `git merge-base --is-ancestor <branch> main` for `w3/tree-exp`, `w2/p-gen`, and `w2/p-tax-d2`: all three return non-zero (unmerged).
