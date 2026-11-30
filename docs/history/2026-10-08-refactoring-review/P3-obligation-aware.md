# P3 refactoring review: producer `stpa/obligation_aware/` and `stpa/threat_enum/`

Reviewed checkout: producer `asago-scenario-generator`, branch `main`, HEAD `04bdee66`
(last slice commit `5de51d9b`, 2026-10-07). Read-only review; no repository, git, or
live-model state was changed.

## Bottom line

The slice holds 13,376 source lines (measured). I estimate that **about 585 source lines
and about 40 test lines** can be removed through 16 proposals. About 455 of those lines
are unconditionally replay-safe: they keep rendered prompts, JSON schemas, digests, and
persisted artifacts byte-identical. About 90 more are replay-safe only if schema names
or field order are preserved (P3-05, P3-10, P3-14). The remaining 40 change behavior
(P3-13) and need a recorded-replay check first.

The largest gains come from three areas:

1. Slot owner/path resolution and id-to-description indexes, which four modules each
   implement separately (P3-03, P3-04).
2. Provider and contract plumbing: a fake response object, two prompt audits, a second
   context projection, and four near-identical payload-type factories (P3-01, P3-07,
   P3-08, P3-10).
3. Shared batching, retry, and evidence code that routing and governance routing
   duplicate (P3-09).

`ica_verification.py` re-checks ICA identity at four layers (P3-02). Branch
`w2/p-tax-d2` (unmerged, 2026-10-07) edits that same file, so any ICA-verification lane
must wait for that branch or rebase onto it.

All LOC figures are **estimated** unless marked measured. Coverage evidence comes from
partial production coverage data (5 combined runs, 1 skipped) copied from
`/tmp/asago-refactor-review/coverage/data/producer-prod/`. That directory had no README,
so I treat "uncovered" as "not reached in these recordings", not as dead code.

## Summary table

| ID | Proposal | Files | Est. src LOC cut | Est. test LOC cut | Risk | Replay-safe |
| --- | --- | --- | --- | --- | --- | --- |
| P3-01 | Remove fake `SynthesisSlotResponse` built only to call `_draft_considerations` | provider.py | 15 | 0 | Low | Yes |
| P3-02 | Collapse four ICA-identity checks in the correction path | ica_verification.py, provider.py | 10 | 0 | Low | Yes (error text of unreachable branches only) |
| P3-03 | One slot owner/action/process/PM/FB path resolver | routing.py, provider.py, slot_filling.py, prompts.py | 120 | 0 | Medium | Yes, if outputs are identical |
| P3-04 | One id-to-description / id-to-item index for structure and loss analysis | prompts.py, provider.py, ica_verification.py, routing.py | 60 | 0 | Medium | Yes |
| P3-05 | Shared base for three structural response models | contracts.py | 30 | 0 | Low-medium | Conditional (field order) |
| P3-06 | One default `AnalysisControls` factory | routing.py, slot_filling.py, revision.py | 25 | 0 | Low | Yes |
| P3-07 | One prompt prohibited-key audit instead of two | prompts.py, provider.py | 40 | 10 | Low | Yes, if key union is unchanged |
| P3-08 | Project context once per call and reuse it for preflight | provider.py, governance_provider.py | 30 | 0 | Low | Yes |
| P3-09 | Shared greedy batcher, retry loop, and call-evidence builder | routing.py, governance_routing.py, ica_verification.py, slot_filling.py, revision.py | 80 | 0 | Medium | Yes, if batch order is unchanged |
| P3-10 | One generic bounded `*_payload_type` factory | provider.py | 40 | 0 | Medium | Conditional (schema names) |
| P3-11 | Single UCA-to-deviation-field table | provider.py, slot_filling.py | 15 | 0 | Low | Yes |
| P3-12 | Delete dead aliases, unused fields, and `del`-ed parameters | slot_filling.py, revision.py, ica_verification.py, prompts.py, `__init__.py` | 40 | 20 | Low | Yes |
| P3-13 | Remove legacy compatibility branches | routing.py, revision.py, provider.py | 40 | 10 | Medium | **No** |
| P3-14 | Fold `_RevisionProviderDraft` into `RevisionDraft` projection | provider.py, revision.py | 20 | 0 | Medium | Conditional (schema) |
| P3-15 | Inline `recheck_obligations` wrapper | routing.py, pipeline/synthesis_defaults.py | 20 | 0 | Low | Yes |
| P3-16 | Move inline instruction prose into templates | prompts.py, routing.py, revision.py | ~0 net (moves) | 0 | Medium | **No**, unless a golden test proves byte-identity |
| | **Total** | | **~585 (est.)** | **~40 (est.)** | | |

## Findings

### P3-01: Remove the fake response object in the provider fill path

- Evidence: `provider.py:1361-1365` builds `SynthesisSlotResponse(adapter_kind="fake", ...)`
  only to call `_draft_considerations`. This line is the only source use of
  `adapter_kind="fake"` (`git grep -n 'adapter_kind="fake"' -- src` returns one hit).
- Proposal: change `_draft_considerations` to accept the compiled slots and drafts
  directly, and pass them from the provider path.
- Affected tests: `tests/test_obligation_aware_stpa.py` and other fake-adapter tests
  (11 test files set `adapter_kind="fake"`) keep their public entry point.
- Risk: low. The constructed object never leaves the function.
- Dependencies: none. Pair with P3-05.

### P3-02: Collapse ICA identity re-checks in the correction path

- Evidence: the correction's `ica_id` is compared to the request's `ica_id` four times
  for one correction:
  - `provider.py:1659-1660` (provider boundary),
  - `ica_verification.py:1617-1618` (`_coerce_correction_value`),
  - `ica_verification.py:932-933` (`apply_ica_hazard_verification_correction`),
  - `ica_verification.py:480-481` (`IcaHazardVerificationRecord` validator).
  Coverage marks 933 and 1618 as never reached. Similarly, "corrected request must change
  content" is checked at `ica_verification.py:1249-1252` and again in the record validator
  at `ica_verification.py:501-502`.
- Proposal: keep the provider boundary check and the record validator. Keep
  `apply_ica_hazard_verification_correction`'s check because the function is public.
  Drop the `_coerce_correction_value` identity check (`isinstance` stays) and the
  pre-record digest check, or reduce them to one helper.
- Answer to "does `ica_verification` re-check pydantic invariants": yes, in this
  identity/digest family. The remaining record-validator logic
  (`ica_verification.py:460-567`) is the authoritative invariant set; the procedural
  code mostly builds records and lets that validator enforce them. I found no other
  material duplicate. `_unsupported_record` takes `prior_verdict` and immediately
  deletes it (`ica_verification.py:1749`; see P3-12).
- Affected tests: `tests/test_ica_hazard_verification.py` (837 lines),
  `tests/test_ica_hazard_correction_provider.py` (68 lines). Tests that assert the
  removed error messages need their expected text updated.
- Risk: low.
- Dependencies: **collides with `w2/p-tax-d2`**, which rewrites `_is_absence_downgrade`
  into `_is_downgrade` and adds `_set_downgrade_counts` in the same file. Land after
  that branch.

### P3-03: One slot path resolver

- Evidence: four modules resolve a slot's owner, action, controlled process,
  process-model parts, and feedback channels:
  - `routing.py:463-583` (`_infer_slot_path`, `_owned_action_process_id`,
    `_infer_coordination_slot_path`),
  - `provider.py:759-831` (`_slot_path_ids`, `_responsibility_slot_path_ids`,
    `_coordination_slot_path_ids`),
  - `slot_filling.py:415-485` (`_slot_authority`, `_responsibility_authority`,
    `_coordination_authority`),
  - `prompts.py:872-896` (`_slot_target_process`).
  `ica_verification.py:720-796` (`_direct_control_context`,
  `_coordination_control_context`) repeats the same responsibility/coordination split
  for one more consumer.
- Proposal: add one typed `SlotPath` resolver (a frozen dataclass with
  responsibility, action, process, PM part IDs, and FB IDs) in a small module. Keep each
  caller's projection as a short adapter.
- Affected tests: `tests/test_obligation_aware_stpa.py`,
  `tests/test_obligation_aware_routing_regressions.py`. Add one table-driven test for
  the resolver.
- Risk: medium. The four copies differ in error behavior. Routing rejects and
  slot-filling reports diagnostics. Keep each caller's error handling.
- Dependencies: do before P3-04 or together with it.

### P3-04: One structure and loss-analysis index

- Evidence: id-to-item or id-to-description maps are built separately in
  `prompts.py:514-642` (`_reference_map`, `_loss_analysis_references`),
  `provider.py:688-710` (`_structural_descriptions`), `routing.py:264-319`
  (`_reference_sets`), `ica_verification.py:829-846` (`_item_with` linear scan,
  `_loss_context_indexes`), and `threat_enum` `_build_ca_description_lookup`.
- Proposal: add one cached index object built from `(LossAnalysis, ControlStructure)`
  and use it in all five places.
- Affected tests: none directly; prompt-rendering tests guard the output.
- Risk: medium, because ordering of rendered references must stay identical.
- Dependencies: P3-03.

### P3-05: Shared base for structural response models

- Evidence: `StructuralRoutingResponse` (`contracts.py:134-158`),
  `StructuralRevisionResponse` (`contracts.py:703-727`), and `SynthesisSlotResponse`
  (`contracts.py:763-804`) repeat `adapter_kind`, `provider_calls`, `request_ref`,
  `response_ref`, `response_digest`, and the same fake/provider validator.
- Proposal: move the shared fields and validator into a base class.
- Replay safety: conditional. Pydantic places base-class fields first, which changes
  `model_dump` key order. If any of these models is written to a run artifact or
  digested, keep field order by using a mixin validator only, or declare fields in the
  same order. Check persisted outputs before landing.
- Risk: low-medium.

### P3-06: One default `AnalysisControls` factory

- Evidence: identical defaults (`model_profile="synthesis"`,
  `model_name="caller-supplied"`, deadline 300, `DEFAULT_TEMPERATURE`) are built in
  `routing.py:228-245`, `slot_filling.py:326-332`, and `revision.py:1348-1354`.
  Production always supplies controls through `synthesis_defaults._provider_controls`,
  so the `None` branches serve tests only.
- Proposal: one `default_synthesis_controls()` in `contracts.py`.
- Risk: low.

### P3-07: One prompt prohibited-key audit

- Evidence: `prompts.py:115-183` (`audit_prompt_contract`, `_PROHIBITED_PROMPT_KEYS`)
  and `provider.py:116-125, 249-316` (`_PROMPT_PROHIBITED_FIELDS`, then infra
  `preflight_prompt_contract`) audit every call twice with two key lists. Coverage
  marks `provider.py:299-316` as never reached.
- Proposal: keep one key list (their union) and one audit at the provider boundary.
- Risk: low if the union stays the same.

### P3-08: Project context once per call

- Evidence: prompt builders project the typed context, then the provider projects it
  again for the preflight view: `provider.py:1436-1447` (route), `1671-1680` (revise),
  `1749-1764` (fill), `governance_provider.py:77-88`.
- Proposal: return the projected view from the builder and pass it to preflight.
- Risk: low. Rendered prompts do not change.

### P3-09: Shared batcher, retry loop, and call evidence

- Evidence:
  - Greedy fit batching: `routing.py:71-108` (`_budgeted_obligation_batches`) and
    `governance_routing.py:151-185` (`_governance_batches`) differ only in sort key and
    prompt builder.
  - Retry loops: routing `_route_batch` and governance `_run_batch`; call wrappers
    `_call_route` and governance `_call`.
  - Call-evidence builders in routing, governance routing, slot filling, revision, and
    `ica_verification.py:1078-1088`.
- Proposal: one `budgeted_batches(items, key, render, budget)` and one
  `call_evidence(...)` helper. Keep the two retry loops separate unless their failure
  semantics match exactly; they differ in feedback text.
- Answer to "can governance pipelines be parametrized with the main ones": partly. The
  governance pipeline (about 726 lines) already reuses routing, provider, and prompt
  helpers. Batching and evidence can be shared; a full merge would couple risk routing
  to obligation routing semantics, and I do not recommend it.
- Risk: medium. Batch boundaries must stay identical, because they determine recorded
  request content.
- Dependencies: the `ica_verification.py` part follows P3-02 and `w2/p-tax-d2`.

### P3-10: One generic payload-type factory

- Evidence: four `lru_cache` conlist builders in `provider.py` (around 420, 655, 672,
  1122) plus `governance_payload_type` repeat the same "bounded list of N items" model
  construction.
- Proposal: one generic factory parametrized by item type, bounds, and model name.
- Replay safety: conditional. Generated model names and titles appear in the JSON
  schema sent to the model. Pass the existing names explicitly and assert schema
  byte-identity in a test.
- Risk: medium.

### P3-11: Single UCA-to-deviation-field table

- Evidence: `provider.py:1311-1316` (`_materialize_slot_draft`) and
  `slot_filling.py:637-642` (`_validate_finding_type`) hold the same table. On the
  provider path the second check validates output the first table produced, so it
  cannot fail.
- Proposal: define the table once and import it in both places.
- Risk: low.

### P3-12: Delete dead aliases, unused fields, and deleted parameters

| Item | Evidence | Search |
| --- | --- | --- |
| `fill_slots` alias | `slot_filling.py:1727`, `__all__` 1735; no other use | `git grep -nw fill_slots -- src tests acceptance scripts` (2 hits, both definitions); orch: 0 |
| `baseline_resp_ids`, `baseline_cp_ids`, `baseline_hazard_ids`, `baseline_constraint_ids` | `revision.py:233-236`, set at 510-513, never read | `git grep -nw baseline_resp_ids` (2 hits: field and assignment); vulture baseline agrees |
| `prior_verdict` parameter | `ica_verification.py:1741, 1749` (`del prior_verdict`) | read of function body |
| `correction_feedback` parameter | `prompts.py:1591` (`del correction_feedback`) | read of function body |
| `briefs`, `target_index` in `_route_payload` | `prompts.py:1278` (`del briefs, target_index`) | `git grep -n _route_payload` (2 src, 3 test hits) |
| `build_neutral_obligation_briefs` alias and star re-export | `__init__.py` | `git grep -n build_neutral_obligation_briefs`: 9 src, 17 test lines, 0 docs/templates, 0 orch |

- Proposal: delete each item; rename the 17 test call sites to the canonical name.
- Risk: low. `prior_verdict` removal touches `ica_verification.py`, so sequence it after
  `w2/p-tax-d2`.

### P3-13: Remove legacy compatibility branches (behavior-changing)

- Evidence:
  - `routing.py:379-382`: `_validate_semantic_assessment` accepts `None`, but the
    provider schema requires the assessment (coverage: 382 not reached).
  - `revision.py`: `_validate_gap_decisions` legacy no-decisions path, and
    `dismissed_gap_ids` (2 src, 2 test hits) on `RevisionDraft`, which the provider
    never fills.
  - `provider.py:1061-1069`: `accept_historical_typed_deviation` validator ("Keep
    deterministic typed fixtures compatible"). Pydantic calls it, so a zero-call grep
    does not prove it dead; it serves fixtures that pass `IcaDeviationDraft` objects.
- Proposal: remove after confirming that no saved recording replays through these
  shapes.
- Risk: medium. Old recordings or fixtures may stop validating.
- Replay-safe: **no**.

### P3-14: Fold `_RevisionProviderDraft` into a `RevisionDraft` projection

- Evidence: `provider.py:1017-1030` duplicates `RevisionDraft` fields. Vulture flags
  the class as unused, but it is referenced through a forward annotation (false
  positive).
- Proposal: derive the provider shape from `RevisionDraft` with an explicit field
  subset.
- Replay safety: conditional on identical JSON schema. `revision.py` has 25% coverage
  in the recordings; `compile_revision_draft` and `revise_structure_once` run only when
  an upstream gap route exists. Add a focused test before touching it.

### P3-15: Inline the `recheck_obligations` wrapper

- Evidence: `routing.py:1285-1300` only forwards to `route_obligations`; its sole caller
  is `pipeline/synthesis_defaults.py:334-338`.
- Proposal: call `route_obligations` directly.
- Risk: low. The caller is outside the slice, so coordinate with the pipeline lane.

### P3-16: Move inline instruction prose into templates (behavior-changing)

- Answer to "how much of `prompts.py` duplicates templates or the generic builder":
  little. All 20 templates are referenced; none is dead. `prompts.py` is mostly typed
  context assembly. The duplication is internal: routing builds a full
  description-rich index and then `_compact_routing_target_payload`
  (`prompts.py:1386-1525`) strips it to IDs plus a glossary. About 130 lines of
  reference-index code (`prompts.py:514-642`) overlap P3-04. Inline instruction strings
  (analyst instruction, routing and revision instructions, resource
  description/relevance) are scattered across `prompts.py`, `routing.py`, and
  `revision.py`.
- Replay-safe subset: P3-04 index sharing, P3-12 `del`-argument removal, and P3-08.
- Proposal for prose moves: add a golden test that renders each prompt and compares
  bytes, then move strings. Without that test, the move is behavior-changing.

## Suggested lanes

| Lane | Proposals | Notes |
| --- | --- | --- |
| A: dead code and wrappers | P3-12 (except `prior_verdict`), P3-15 | Replay-safe; start now. |
| B: provider/contract plumbing | P3-01, P3-05, P3-06, P3-07, P3-08, P3-10, P3-11 | Add schema and rendered-prompt golden tests first. |
| C: structure resolution | P3-03, P3-04 | One reviewer; medium risk. |
| D: batching and evidence | P3-09 (routing/governance parts) | After C if both edit `routing.py`. |
| E: ICA verification | P3-02, P3-09 (ica part), P3-12 `prior_verdict` | **Wait for `w2/p-tax-d2`** or rebase onto it. |
| F: behavior-changing | P3-13, P3-14, P3-16 | Needs recorded replay and explicit approval. |

## Routing branches not reached in recordings

From the partial coverage data (`routing.py` 82%):

- `routing.py:212-222`: `create_obligation_batches` input validation.
- `routing.py:875-887`: `_unresolved_routes`.
- `routing.py:985-989`, `1059-1063`: plan/catalog brief path.
- `routing.py:1202-1211`: `_exhausted_batch_result`.
- `routing.py:379-385`: `None` semantic assessment (P3-13).
- `governance_routing.py:291-302`: retry and budget-exhaustion paths.

I recommend keeping these branches: they handle provider failure and exhaustion, which
recordings rarely trigger. Cover them with deterministic tests instead.

## Checked and rejected

- **Removing `controller_description`** (`ica_verification.py:137-182`): the field is a
  synonym on `IcaHazardVerificationRequest` and feeds the request's semantic digest.
  Removing it changes digests in recorded batches. Rejected as not replay-safe for the
  savings (about 5 lines).
- **Merging paired `*_id`/`*_handle` fields in draft models**: changes the model-facing
  schema. Rejected.
- **Removing the `slot_filling` `SlotIcaDraft` compilation path** (`compile_slot_provider_entry`):
  production never reaches it, but 11 test files depend on it through fake adapters
  (`SlotIcaDraft(` 31 uses, `IcaDeviationDraft` 29 uses in tests/acceptance). Removal
  means rewriting the fake test harness; rejected for this pass.
- **Removing the second full-enumeration validation in `slot_filling.py:1716`**: cheap
  and authoritative at the stage boundary. Kept.
- **`context_coverage.py` (54% covered)**: `context_coverage_gaps` returned early in all
  recordings (`context_coverage.py:95-111` not reached), but the module is a live
  supplement step called from `provider.py:1849-1884`. Not dead.
- **Changing `threat_enum` keyword N/A quality**: deterministic existing behavior; out
  of scope for refactoring and covered by the no-keyword-replacement rule.
- **Vulture hits on pydantic validators and fields**: framework-invoked; noise.
- **Merging governance routing into obligation routing**: see P3-09.

## Out-of-slice observations

- `threat_enum/coverage.py`: `_partition_by_*` and `_breakdown_by_*` are near
  duplicates (about 30 lines). The functions are in the slice, but `eval_metrics.py`
  re-exports the metrics under the same names; coordinate with the scenario/eval lane.
- Dependency direction is inverted in places: `contracts.py` imports
  `ica_verification`; `provider.py` imports private `slot_filling` helpers;
  `prompts.py` lazily imports `provider`; `governance_*` import private helpers from
  `prompts`, `provider`, and `routing`. P3-03 and P3-04 reduce this coupling.
- `contracts.__all__` re-exports `ica_verification` and `obligation_consideration`
  models; trimming it is a public-API change for the pipeline package.
- `pipeline/synthesis_defaults.py` holds a fourth default-controls builder
  (`_provider_controls`), related to P3-06.
