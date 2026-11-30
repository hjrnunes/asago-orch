# C1 consumer authoring flow review

Slice: `asago-artifact-generator/src/asago_artifact_generator/authoring/` (orchestrator, prompts,
review, correction, transport, contracts, journal, core, policy, prompt_packets, response_decode,
example_capture, prompt_safety, context_budget, `__init__`, placeholder). Consumer HEAD `8dd52f6`.
Read-only review; no code changed. `checks.py`, `binding_repair.py`, `bindings.py`, inputs,
package IO, conditions, planted items, CLI, and scripts belong to slice C2.

## Bottom line

The slice can drop about **560-700 source LOC and 150-250 test LOC** without changing a recorded
prompt byte. Most of that reduction is replay-safe. The five biggest levers:

1. Remove the call1/call2 `PromptPacket.payload` projection. Nothing renders or persists it; only
   the secret scan and the duplicate-candidate scan read it (C1-01, about 130 src).
2. Empty the `authoring/__init__.py` re-export hub. Nothing imports names from the package root
   (C1-02, about 140 src).
3. Merge the orchestrator's parallel decode/validate/record paths and its three result builders
   (C1-03, about 100 src).
4. Fold the two journal projections into one handler table per event (C1-04, about 100 src). This
   change is replay-sensitive because sidecar bytes depend on it; gate it on the replay gate.
5. Remove dead policy options and collapse prior-spend seeding (C1-05, about 45 src).

The coverage map at `/tmp/asago-refactor-review/coverage/` had no README when this review ran, so
the estimates rest on usage searches, not coverage data.

## Summary table

| ID | Title | Files | Est. src LOC | Est. test LOC | Risk | Replay-safe |
| --- | --- | --- | --- | --- | --- | --- |
| C1-01 | Drop the unrendered call1/call2 payload projection | prompt_context.py, prompt_packets.py, prompt_safety.py | -130 | -40 | Medium | Yes (prompts unchanged; keep scans on rendered text) |
| C1-02 | Empty the `__init__` re-export hub | `__init__.py`, core.py | -143 | 0 | Low | Yes |
| C1-03 | One decode/validate/record path and one result builder in the orchestrator | orchestrator.py, response_decode.py | -100 | -10 | Medium | Yes if finding text and order stay identical |
| C1-04 | One journal projection table | journal.py | -100 | -20 | High | Sensitive: sidecar bytes must match |
| C1-05 | Dead policy options and prior-spend seeding | policy.py | -45 | -15 | Low | Yes |
| C1-06 | Always-true prompt-version gate in `_enforce_prompt_size` | context_budget.py | -12 | 0 | Low | Yes |
| C1-07 | Trim duplicate keys from `_context_budget_estimate` | context_budget.py, scripts/measure_call1_budget.py | -8 | 0 | Low | Yes |
| C1-08 | Reuse `_render_sections` in correction | correction.py | -12 | 0 | Low | Yes (byte-identical renderer) |
| C1-09 | Drop test-only correction inputs | correction.py | -35 | -40 | Low | Yes |
| C1-10 | One framing-error base class | core.py | -15 | 0 | Low | Yes |
| C1-11 | Remove wasted work in `build_plan_author_context` | prompt_context.py | -8 | 0 | Low | Yes |
| C1-12 | Drop duplicated transport option validation | transport.py | -40 | -20 | Medium | Yes |
| C1-13 | Stop re-running stage checks inside reviewer contexts | review.py | -25 | -30 | Medium | Behavior-changing (prompt section removed) |
| C1-14 | Narrow `_case_meaning` observation fallback | prompt_context.py | -5 | 0 | Low | Verify first (see finding) |
| C1-15 | Small dead items: `written`, review aliases, `DEFAULT_RETRY_DELAY_SECONDS`, `str` inputs to parsers | journal.py, core.py, transport.py, review.py | -20 | -10 | Low | Yes |

Totals: about -700 src LOC at the top of each range, about -560 src LOC if C1-04 and C1-13 are
deferred, and -150 to -250 test LOC.

## Findings

### C1-01 Drop the unrendered call1/call2 payload projection

**Evidence.**

- `prompt_packets.py:98-120` (call1) and `prompt_packets.py:162-193` (call2) build `payload` from
  `_v2_prompt_payload` (`prompt_context.py:1172-1199`), then `.update` it with
  `multi_turn_payload`, contracts, `owner_scope`, `evidence_reference_rules`, and
  `scenario_design`. The rendered `user` text comes from the context sections, not from `payload`.
- `git grep -n "\.payload" -- src` shows these call1/call2 readers:
  - `prompt_safety.py:43`: the secret scan.
  - the duplicate-candidate scan, which reads only candidate keys, including `accepted_plan`.
  - `orchestrator.py:574`: the correction `failed_stage` lookup.

  Package assembly records the stage, raw response, and user prompt, not the payload. Review
  payloads are different: `review.py:989-1020` digests them, so they stay.
- These helpers exist only for the payload (`git grep -n "<name>" -- src scripts tests`):
  - `_explained_inventory_references` at `prompt_context.py:1290`.
  - `_operations_by_name` at `prompt_context.py:1316`.
  - `_explained_evidence` at `prompt_context.py:1324`.
  - `_explained_bindings` at `prompt_context.py:1359`.
  - `_operation_handles` at `prompt_context.py:1397`.
  - `_v2_prompt_payload` at `prompt_context.py:1172`.

  `_case_meaning` and `_v2_input_projection` stay because `_original_scenario_context`
  (`prompt_context.py:339-344`) renders them. `_explained_operations` stays because `review.py`,
  `binding_repair.py`, and the rendered context use it.

**Proposal.** Set call1/call2 `payload` to the minimum that the remaining readers need: `stage`,
plus `accepted_plan` for call2. Point `assert_no_prompt_secrets` at the rendered context dict (the
same dict that `_render_sections` serializes), so the scan still covers every model-facing byte.
Then delete the six helpers.

**Affected tests.**

- `tests/test_versioned_authoring_wire.py:69-70` and `:552-580`.
- `tests/test_prompt_view_secret_policy.py:129-140`.
- `tests/test_call2_context_budget.py:35-65`.
- The tests that read `packet.payload["response_contract"]`. These can read the contract from
  `contracts._call1_contract_v2()` and `_call2_contract_v2()` directly.

**Risk.** Medium. Secret-scan coverage must not shrink; add one test that plants a secret key in a
rendered section and expects rejection. The change is replay-safe because no rendered prompt,
control, or package byte changes. Confirm with `scripts/replay_gate.py`.

**Dependencies.** None. Run it before C1-03, which touches `orchestrator.py:574`.

### C1-02 Empty the `__init__` re-export hub

**Evidence.** `authoring/__init__.py` (146 lines) only re-exports names. Running
`git grep -n "from asago_artifact_generator.authoring import" -- src tests scripts` finds only
submodule imports:

- `tests/conftest.py:12`.
- `tests/test_authoring_checks.py:255` and `:294`.
- `tests/test_authoring_transport_retry.py:13`.
- `tests/test_binding_declarations.py:10`.
- `tests/test_orchestrator_stage_edges.py:9`.

No caller imports a name from the package root. Orch never imports the consumer in `src`;
`asago-orch/tests/test_artifact_package_runtime.py:128` only uses a regex that forbids the import.

**Proposal.** Reduce `__init__.py` to its docstring. After that, delete the aliases that become
unused: `PLAN_REVIEW_PROMPT_VERSION` and `ARTIFACT_REVIEW_PROMPT_VERSION` (`core.py:33-34`)
duplicate the `_V20` constants.

**Affected tests.** None.

**Risk.** Low. The change is replay-safe.

### C1-03 One decode/validate/record path and one result builder in the orchestrator

**Evidence.**

- `run` only forwards to `_run_v2_policy` (`orchestrator.py:356-362`).
- Two pairs repeat the same decode, framing, and findings-recording sequence for author and
  correction responses:
  - `_request_and_validate_v2` (`orchestrator.py:364-404`) and `_validate_correction_response`
    (`orchestrator.py:812-855`).
  - `_record_v2_decode_failure` (`orchestrator.py:476-493`) and `_record_correction_failure`.
- `_effective_policy_record` (`orchestrator.py:1396-1418`) and `_review_controls`
  (`orchestrator.py:1420-1436`) duplicate the sampling-controls branch. They also recompute the
  review revision allowances that `_run_v2_policy` already computes (`orchestrator.py:885-888`).
- `_artifact_parts` (`orchestrator.py:1193-1209`) returns the metadata unchanged plus the artifact.
- `_latest_attempt_findings` (`orchestrator.py:1511-1521`) rebuilds each `Finding` through
  `_finding_from_record(finding.to_dict(), finding.stage)` (`orchestrator.py:178-194`). For a
  well-formed `Finding`, that round trip is an identity copy.
- `_policy_result`, `_result`, and `_accept_package` each build an `AuthoringResult`.
- The `isinstance(decoded, dict)` guards after decoding are unreachable, because every decoder
  returns a dict or raises (`response_decode.py:224-227`).
- In `response_decode.py:108-138`, three stage wrappers around `_decode_stage_json` differ only in
  their error class and stage name.

**Proposal.**

1. Inline `run`.
2. Merge the validate and record pairs into one method that takes the stage and the
   error class.
3. Compute the policy record and the review controls once.
4. Return stored `Finding` objects directly; `_finding_from_record` remains for journal reads.
5. Build one `_result(status, ...)`.
6. Use one decoder table.

**Affected tests.**

- `tests/test_authoring_orchestrator_state.py:132-155`: the `_finding_from_record` and
  latest-findings tests.
- `tests/test_orchestrator_stage_edges.py`.

**Risk.** Medium. Finding text, codes, and order feed the failure sidecar and the correction
prompts. Keep both byte-identical, and confirm with the replay gate. The change is replay-safe
under that condition.

**Dependencies.** C1-10 (one framing-error base) simplifies this change.

### C1-04 One journal projection table

**Evidence.** `journal.py:285-566` defines two projections:

- `_LedgerProjection` with 20 `_on_*` handlers (lines 297-390).
- `_EvidenceProjection` with 24 `_on_*` handlers (lines 412-560).

The two projections dispatch by event class name through `getattr`, so vulture's "unused method"
reports are false positives. Many handler pairs build near-identical records, for example
`DispatchOpened`, `ChecksSkipped`, `ValidationTransformed`, and `TransformationRecorded`.
`TransformationRecorded` and `ValidationTransformed` both carry the full transformation tuple. The
orchestrator also keeps its own copies of `_findings`, `_review_status`, `_allowances`,
`_transformations`, and `_raw_responses`, and these copies mirror journal events.

`failure_evidence.write_failure_evidence` serializes with `sort_keys=True`
(`failure_evidence.py:53-55`). Key insertion order therefore does not affect the bytes, but list
order and value shape do.

**Proposal.** Use one projection that builds a shared per-dispatch record. The evidence view then
adds its extra fields. Let the orchestrator read state from the journal instead of mirroring it.

**Affected tests.**

- `tests/test_authoring_journal.py` (340 lines).
- `tests/test_authoring_orchestrator_state.py:228-275`.

**Risk.** High. Ledger and evidence sidecars are recorded outputs, and the replay gate compares
every output file. Do this change last, in a single lane, with the replay gate as the acceptance
check. The change is replay-sensitive.

### C1-05 Dead policy options and prior-spend seeding

**Evidence.**

- `author_limit_increment` and `review_limit_increment` appear only in `policy.py`, at lines
  69-70, 81-82, 87-88, 105-106, and 118-119 (`git grep -n "limit_increment" -- src tests scripts`).
- `from_prior_spend` has two callers:
  - `cli.py:187`, which validates and then discards the result.
  - `seed_prior_spend`.

  `orchestrator.py:333-343` validates prior spend again.
- The `_UNSET_CORRECTIONS` sentinel exists only so that a missing correction count defaults to 1.
  `from_cli` already drops `None` values.
- The CLI never passes `budget=` (`git grep -n "budget=" -- src/asago_artifact_generator/cli.py`
  returns nothing), so production always uses `_default_budget`.
- The orch author argv (`asago-orch/config/projects.yaml:224-252`) sets only the profile flags.

**Proposal.**

1. Delete the two increment fields.
2. Collapse `seed_prior_spend` and `from_prior_spend` into one validated constructor.
3. Replace the sentinel with a plain default of 1.

Keep `aggregate_limit` and the shared budget, because tests exercise cross-run guarding
(`tests/test_cross_run_budget_guard.py`).

**Affected tests.**

- `tests/test_cross_run_budget_guard.py:250-253`: `test_policy_defaults_unset_corrections_to_one`.
  The test still passes after the change; only the mechanism changes.
- The `from_prior_spend` cases.

**Risk.** Low. The change is replay-safe. The CLI change at `cli.py:187` belongs to C2.

### C1-06 Always-true prompt-version gate

**Evidence.** The version set in `context_budget.py:126-133` lists every live prompt version, so
the gate condition is always true for production packets. Test packets with other versions
(`tests/support.py:396`, `tests/test_authoring_journal.py:42` and `:68`, and
`tests/test_authoring_orchestrator_state.py:149` and `:269`) all have `payload={}`. Only
`tests/test_versioned_prompt_roles.py:331` calls `_enforce_prompt_size` directly, and it uses a
live packet.

**Proposal.** Delete the set and its six imports.

**Risk.** Low. The change is replay-safe.

### C1-07 Trim duplicate keys from `_context_budget_estimate`

**Evidence.** `context_budget.py:203-211` returns pairs of duplicate keys, for example
`system_bytes` and `system_utf8_bytes`. Only two keys are consumed:

- `estimated_prompt_tokens`: `transport.py:163`, `scripts/measure_call1_budget.py:69`, and three
  tests.
- `model_facing_utf8_bytes`: inside context_budget.py.

`git grep` for each duplicate key outside context_budget.py returns nothing.

**Proposal.** Return only the consumed keys. Confirm first that no evidence record persists the
whole dict.

**Risk.** Low. The change is replay-safe if no evidence record persists the dict.

### C1-08 Reuse `_render_sections` in correction

**Evidence.** `correction.py:531-543` re-implements `prompt_context._render_sections`
(`prompt_context.py:1147`) with every section in compact form. The JSON call is identical:
`separators=(",", ":")`, `sort_keys=True`, and no indent.

**Proposal.** Call `_render_sections` with all sections compact.

**Risk.** Low. The output is byte-identical, so the change is replay-safe. Verify it with the
golden correction prompts.

### C1-09 Drop test-only correction inputs

**Evidence.**

- The production caller (`orchestrator.py:757`) never passes `prior_unresolved_findings`. Only
  `tests/test_correction_context_scope.py:30` and `:44` pass it.
- `supplied_stage_context` (`correction.py:124-128`) is set only by
  `tests/test_artifact_prompt_boundary_clarity.py:99`.
- `build_correction_context` accepts `str` output, dict findings, and stage aliases (plan,
  artifact, and review names). Production passes `bytes`, `Finding` lists, and `call1`/`call2`.
- Correction builds full author contexts and then strips them (`orchestrator.py:747-756`,
  `correction.py:342-392`).

**Proposal.**

1. Remove both sections.
2. Accept one input type for each parameter.
3. Build only the context sections that correction keeps.

**Affected tests.**

- `tests/test_correction_context_scope.py` (123 lines).
- `tests/test_artifact_prompt_boundary_clarity.py:99`.

**Risk.** Low. Production prompts do not change, so the change is replay-safe. Owner-specified
correction text stays verbatim.

### C1-10 One framing-error base class

**Evidence.** `Call1FramingError`, `Call2FramingError`, and `ReviewResponseError`
(`core.py:281-305`) have identical bodies. Running `git grep` on the three class names outside
`__init__.py` finds 25 references in `src`.

**Proposal.** Define one `FramingError(stage)` base and keep the three names as one-line
subclasses, so that `except` sites stay readable.

**Risk.** Low. The change is replay-safe.

### C1-11 Remove wasted work in `build_plan_author_context`

**Evidence.** `prompt_context.py:885-886` computes `available_operations` and `runtime_contract`.
Lines 964-970 then overwrite both values with strings before anything reads them.

**Proposal.** Delete the first computation.

**Risk.** Low. The change is replay-safe.

### C1-12 Drop duplicated transport option validation

**Evidence.** `profiles.py:109-122` already validates each optional profile field: reasoning effort,
service tier and fallback, sampling controls, strict schema, context window, completion tokens,
and timeout. `PrivateModelAuthoringTransport.__init__` checks the same types again, and
`tests/test_openai_profile.py:278-289` tests both layers. The transport has two production
constructors:

- the CLI, through the profile loader.
- `scripts/replay_gate.py:382`, which passes the options the CLI built.

The luna profile uses every option, so the options themselves stay.

**Proposal.** Keep the cross-field checks in the transport: completion tokens versus context
window, and `review_fill_context`. Drop the per-field type checks that the profile loader already
guarantees.

**Affected tests.** `tests/test_openai_profile.py:278-289`.

**Risk.** Medium. Tests that construct the transport directly lose input guards. The change is
replay-safe.

**Note.** `strict_json_schema` is recorded but never sent to the provider. This is an
out-of-slice question about the profile's intent.

### C1-13 Stop re-running stage checks inside reviewer contexts

**Evidence.** The reviewer contexts call `collect_plan_findings_v2` (`review.py:551`) and
`collect_artifact_findings_v2` (`review.py:707`) to build `mechanical_check_summary`. A review
dispatch happens only after the stage checks pass, so the summary status is always `"passed"` in
production. Only the direct-construction tests in `tests/test_mechanical_check_summary.py` (107
lines) exercise `"failed"`.

**Proposal.** Pass the already-computed stage findings into the reviewer context instead of
re-running the checks.

**Risk.** Medium. The review prompt keeps its summary section only if the replacement summary
renders identically. Removing the section changes the reviewer prompt, which is a
behavior-changing edit to model-facing input.

### C1-14 Narrow the `_case_meaning` observation fallback

**Evidence.** `prompt_context.py:1216-1225` falls back to
`view.payload.get("observation_level", view.payload.get("observation", default))`. Both handoff
schemas set `additionalProperties: false` and define no `observation_level` property.
`observation` is optional and is either an object or null. The fallback is rendered into prompts,
through `_original_scenario_context` at `prompt_context.py:339-344`.

**Proposal.** Drop the `observation_level` lookup. Keep the default string. Before you collapse the
inner `get` to the constant, check whether a recorded handoff carries an explicit
`"observation": null`. With that input, the current code yields `None`, not the default.

**Risk.** Low. The change is replay-safe only if no recorded handoff carries an explicit null;
otherwise it changes behavior.

### C1-15 Small dead items

- `journal.py:673` `written` and the `evidence` property: only tests read them.
- `policy.py:327-328` `AuthoringResult.decoded_responses` and `prompts`: only tests read them.
- `transport.py:24-25` `DEFAULT_RETRY_DELAY_SECONDS`: only a test assertion reads it.
- `parse_review_response` accepts `str` (`review.py:158-160`), but production passes `bytes`.
  Fourteen call sites exist, most of them tests.
- `neutral_artifact_plan` is used only by `neutral_artifact_plan_v2` in contracts.py. It can be
  inlined.

All of these changes are replay-safe and low risk.

## Answers to the slice questions

- **Does the orchestrator duplicate state held by core or the journal?** Yes. The orchestrator
  mirrors findings, review status, allowances, transformations, and raw responses that journal
  events already carry (C1-03, C1-04). Core holds only value types and constants.
- **Does review or correction prompt machinery duplicate prompt_context or prompt_packets?** In
  part:
  - Correction re-implements the section renderer (C1-08).
  - Correction builds full author contexts and then strips them (C1-09).
  - Review re-runs the stage checks (C1-13).

  The review payloads are not duplicates, because the review digests depend on them.
- **Do contracts and response_decode validate the same shapes?** No. `contracts.py` holds
  model-facing schema dicts, and `response_decode.py` only handles framing. Structural checks live
  in `checks.py` (C2), which reads `_call1_contract_v2()["schema"]["required"]` (`checks.py:290`).
- **Is `__init__` a re-export hub?** Yes, and nothing uses it (C1-02).
- **Does policy or context_budget offer options that orch never sets?** Yes:
  - The limit increments and prior-spend seeding are dead or only validated (C1-05).
  - Correction counts and review toggles are unset by orch but are live CLI options, so they stay.
  - The context_budget prompt-version gate is always true (C1-06).

  Transport options stay because the luna profile uses them.
- **Are there v3-only paths?** No v3 or v4 branching exists in the slice. The only related item is
  the `_case_meaning` fallback (C1-14). The `_V3` names in system prompt constants are naming only.
  v3 handoffs are still live in golden prompts and the ehr world.

## Suggested lanes

1. **Lane A (low risk, replay-safe):** C1-02, C1-05, C1-06, C1-07, C1-08, C1-10, C1-11, C1-15. This
   lane has no ordering constraints.
2. **Lane B (prompt packet):** C1-01, then C1-09. Gate both on the replay gate and the golden
   prompts.
3. **Lane C (orchestrator):** C1-03, after C1-10 and C1-01. Gate it on the replay gate.
4. **Lane D (journal):** C1-04, after Lane C. Run it alone and gate it on the replay gate.
5. **Decision needed:** C1-13 changes the reviewer prompt, and C1-12 removes transport input
   guards. Ask the owner before either lane starts.

## Checked and rejected

| Candidate | Reason for rejection |
| --- | --- |
| Journal `_on_*` methods (vulture dead code) | `getattr` name dispatch calls them. |
| Collapse the transport options | The luna profile uses `reasoning_effort`, `service_tier`, fallback, `sampling_controls=false`, `strict_json_schema`, and `timeout`. |
| Replace hand-rolled review-shape validation with a schema validator | The finding text would change, and that text feeds correction prompts. |
| Remove `neutral_example` from the call2 contract | The rendered call2 prompt includes it (`tests/golden/prompts/ehr/call2.txt:100`). |
| Remove review payloads | `review.py:989-1020` digests them, and the digests are recorded. |
| Shrink the large prose constants in prompt_context.py | The constants are model-facing text; shortening them is a prompt change, not a refactor. |
| Merge `example_capture.py` shape checks into checks.py | The module is small and cohesive. The duplication with `_closed_object_findings` is local. |
| Change `placeholder.py` | The module is 65 lines, with no dead code. The regex check is a structural guard, not semantic judgment. |
| Merge `aggregate_limit` and the shared budget | The cross-run guard tests rely on both. |

## Out-of-slice observations

- `transport.py:38-47` duplicates part of the producer's `llm.py` (symilar, cross-repo).
- `failure_evidence.py` and `metadata_policy.py` duplicate the secret-key list (consumer, C2).
- `cli.py:187` calls `from_prior_spend` only to validate (C2/CLI; pairs with C1-05).
- `checks.py` validates structure by hand alongside the contract schemas (C2).
- `strict_json_schema` is recorded but never sent to the provider (transport and profile intent).
- `scripts/measure_call1_budget.py:22` imports the private `_context_budget_estimate` (C2 scripts;
  this import pins C1-07's key names).

## Searches used

- `git grep -n "from asago_artifact_generator.authoring import" -- src tests scripts`
- `git grep -n "limit_increment\|from_prior_spend\|seed_prior_spend" -- src tests scripts`
- `git grep -n "budget=" -- src/asago_artifact_generator/cli.py`
- `git grep -n "\.payload" -- src`
- `git grep -n "<helper>" -- src scripts tests` for each payload helper
- `git grep -n -E 'version="[^"]+"' -- tests`, `git grep -n "_enforce_prompt_size" -- tests`
- `git grep -n "_context_budget_estimate" -- src tests scripts`, plus one search for each estimate key
- `git grep -n "_finding_from_record\|supplied_stage_context\|prior_unresolved_findings" -- src tests`
- `git grep -n "neutral_example" -- src tests`
- `git grep -n "observation_level" -- src tests`
- `git grep -n "PrivateModelAuthoringTransport(" -- src tests scripts`
