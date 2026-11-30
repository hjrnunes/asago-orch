# X2: cross-repo duplication, parallel implementations, and import reachability

Slice `X2-cross-repo`. Read-only review at producer `04bdee66`, consumer
`8dd52f6`, and orch `9337033`. Scratch scripts and raw output are in
`/tmp/asago-refactor-review/scratch/X2-cross-repo/`: `importgraph.py`,
`transparent.py`, `facades.py`, `schema_vs_hand.py`, `graph.json`, and
`transparent.json`.

## Bottom line

Most cross-repo duplication already follows the cheapest sound pattern:
the repos share contract data with test vectors, not code. The canonical
digests, the tool-call-condition vectors, and the handoff ownership cases
all work this way. A shared Python package would cost more than it saves for
every pair I examined. The real yield is elsewhere:

1. **Re-export hubs and compatibility façades that nothing in production
   needs.** In the producer, about 1,030 lines exist only to re-export names:
   `models/__init__.py` alone has 190 names and 2 production importers. The
   consumer's `authoring/__init__.py` (146 lines) has 0 importers that use it
   as a hub.
2. **Consumer handoff validation done twice.** `input_adapter.py` runs a
   hand-written validator chain (about 330 lines) and then the full mirrored
   `schema.json` (`input_adapter.py:346-348`). I checked offline: the schema
   alone already rejects 59 of the 91 v4 invalid kit cases that the hand
   chain rejects. Only 9 non-ownership, non-shape rules are hand-only. Most
   of the chain exists to word errors differently. The test file pins that
   wording in a 50-line `_WORDING` table, even though the kit already carries
   the producer's codes.
3. **Rules duplicated across repos that could be contract data.** The handoff
   ownership vocabulary is byte-identical in both repos and drifted once
   (fixed by consumer `000d7b9` on 2026-10-07). `runtime-context.json` has
   three readers or writers and no contract kit at all.
4. **Module-level reachability is near-total and does not find dead code.**
   Every producer module except `replay_gate` (726 lines) is reachable from
   `asago-scenario-generator generate` or `asago-target-scan mcp`. Dead weight
   is at symbol level, which the vulture and coverage baselines already
   measure.

Estimated total cut: producer about −1,160 lines, with another 1,109 lines
moved out of the shipped package; consumer about −460 to −520 lines; orch 0
unless you take the optional X2-09 move. All estimates are by hand unless
marked measured.

## Summary table

| ID | Title | Repos / files | Est. LOC cut | Risk | Replay-safe |
| --- | --- | --- | --- | --- | --- |
| X2-01 | Empty re-export hubs that production does not import through | P: `models/__init__.py`, `stpa/models/__init__.py`, `stpa/infra/__init__.py`, `pipeline/__init__.py`; C: `authoring/__init__.py` | P −780, C −140 (measured file sizes; net of a docstring each) | Low | Yes |
| X2-02 | Delete three compatibility façades | P: `models/attack_pattern.py`, `stpa/infra/model_profiles.py`, `stpa/scenario_prod/attack_shape.py` | P −250 (measured 259, minus about 10 lines of re-pointed imports) | Low | Yes |
| X2-03 | Drop consumer hand validators that the mirrored handoff schema already enforces; report the kit's codes | C: `input_adapter.py:405-784`, `tests/test_handoff_schema_cases.py` | C −180 to −240 src, about −50 tests | Medium | Yes for recorded (valid) inputs; error text changes on invalid input |
| X2-04 | Make the handoff ownership vocabulary contract data | P: `stpa/scenario_prod/handoff.py:116-181,535-555`; C: `input_adapter.py:45-105,785-811`; kit `scenario-handoff/` | P about −40 net, C about −60 | Low–medium (contract change) | Yes |
| X2-05 | Move dev tooling out of the producer's shipped package | P: `replay_gate.py` (726), `stpa/infra/calls_html.py` (383) | 0 net; −1,109 shipped | Low | Yes (the gate itself moves) |
| X2-06 | One canonical-JSON/framed-digest and one atomic-write helper inside the producer | P: `pipeline/projection_contracts.py:61-108`, `stpa/models/scenario_context.py:385-422`, `manifest.py`, `target_profile_publication.py:40-56`, `risk_coverage_review.py:906-935` | P about −90 | Low | Yes (byte-identical output) |
| X2-07 | Give `runtime-context.json` a contract kit owned by orch | O: `qualification/capture_runtime_context.py` (writer); P: `stpa/scenario_prod/target_observations.py`; C: `target_inputs.py:346-448` | C about −80; adds kit data | Medium | Yes if the schema accepts all recorded contexts |
| X2-08 | Keep the transport-retry predicate in each repo; note that orch's discover client has no retry | P `transport_retry.py:29-40`; C `transport.py:29-45`; O `garak_child.py:614-630`, `model_runtime.py:51-81` | 0 | — (observation) | — |
| X2-09 | Option, not recommended now: route orch's discover query-planning LLM call through the producer's loop | O: `qualification/model_runtime.py` (498), `strict_json_schema.py` (255) | O about −750, P about +200 | High | No |
| X2-10 | Leave the two replay gates separate | P `replay_gate.py`; C `scripts/replay_gate.py` | 0 | — | — |

## Part A: producer ↔ consumer (↔ orch) parallel implementations

### A1. LLM transport and the one recorded retry

| Side | Files | Lines (measured) |
| --- | --- | --- |
| Producer | `stpa/infra/llm.py` 911, `llm_helpers.py` 1,358, `provider_record.py` 764, `call_log.py` 457, `transport_retry.py` 85, `prompt_preflight.py` 801, `unvalidated_decode.py` 178, `strict_schema.py` 493, `request_schema.py` 146, `model_profiles.py` 140 | about 5,300 |
| Consumer | `authoring/transport.py` 400, `journal.py` 675, `response_decode.py` 234, `context_budget.py` 213, `prompt_safety.py` 216, `correction.py` 555, `profiles.py` 253, `failure_evidence.py` 132 | 2,678 |
| Orch | `qualification/model_runtime.py` 498, `strict_json_schema.py` 255, `garak_child.py` retry wrapper | about 780 |

`target_discovery/transport.py` (261) is an MCP inventory transport, not an
LLM transport, so it is not part of this pair.

**The textual overlap is only the retry predicate.**
`retryable_failure` is copied in three places with identical logic:
producer `stpa/infra/transport_retry.py:29-40`, consumer
`authoring/transport.py:29-45`, and orch `qualification/garak_child.py:614-630`.
symilar reports a 7-line match between the first two. Each copy is about 12
lines.

**The clients differ deliberately and substantially:**

- The producer client (`llm.py:487-911`) supports guided JSON,
  `response_format` with strict schemas, OpenRouter headers, environment
  fallbacks, and record/replay through `provider_record.ProviderCallSession`.
  It also handles the 429 service-tier fallback (`llm.py:781-810`) and the
  retry through `retry_once` (`llm.py:696`).
- The consumer client (`transport.py:47-336`) sends no `response_format`
  (deliberate; consumer `README.md:87-89`). It adds a review-fill completion
  limit, an endpoint-leak preflight, and a `retry_gate` that lets the budget
  refuse the retry. Its replay works by injecting a fake OpenAI client
  (`transport.py:84-87`), not by a recording layer.
- The ledgers differ by owner. The producer writes `provider-calls.jsonl` and
  `calls.jsonl`; the consumer projects one event journal into the ledger and
  `failure-evidence.json` (`journal.py:1-8`). Orch reads both, so their
  formats are owned outputs and must not be merged.

**Proposal: no consolidation.** A shared client package would have to carry
the union of both feature sets and two ledger formats. All three CLAUDE.md
files already state the retry policy, and each repo tests it
(`tests/stpa/test_transport_retry.py`, consumer
`tests/test_authoring_transport_retry.py`, orch
`tests/qualification/test_judge_transport_retry.py`).

**Observation (X2-08, a fact rather than a refactor).** Orch's discover-stage
client `qualification/model_runtime.py:51-81` builds `OpenAI(max_retries=0)`
and has a service-tier fallback (`:290`), but it has no transport retry. The
producer and consumer CLAUDE.md files describe one recorded retry after a 5xx
or a non-timeout connection error; orch's CLAUDE.md is silent on this point.
The owner should decide whether discover's query planner should follow the
same rule.

### A2. Model profile loading

| Loader | Lines | Shape accepted | Validation |
| --- | --- | --- | --- |
| P `model_profiles.py:60-140` | 140 | flat mapping only | requires non-empty `base_url`, `model`, `api_key`; no type checks |
| P `stpa/infra/model_profiles.py` | 18 | pure re-export façade | — |
| C `profiles.py` | 253 | flat or nested `profiles:` | typed errors and per-field type checks; `__repr__` redacts secrets |
| O `qualification/model_profiles.py` | 58 | flat or nested | `base_url` only; `api_key` defaults to `"unused"` |
| O `qualification/model_runtime.py:359-368` | (part of 498) | via `profile_lookup` | passes every setting to its own `LLMClient` |

All four read the same producer file, `config/model-profiles.yaml` (the
consumer and orch say so in `config/projects.yaml:233-239` and
`model_profiles.py:1`). The loaders differ deliberately: each repo validates
the fields it uses. The one real inconsistency is that the producer rejects
the nested `profiles:` form that the other two accept. I did not open the
untracked profile file, so I did not check whether any file uses the nested
form.

**Proposal:** delete the producer façade `stpa/infra/model_profiles.py`
(part of X2-02; 2 src importers, `stpa/pipeline/llm_config.py:9` and
`stpa/infra/__init__.py:20`, and 2 tests). Keep the other loaders. If no
profile file uses `profiles:`, the consumer and orch can drop that branch,
which saves about 10 lines each. That change is unverified.

### A3. Structured-output schema helpers

- The producer's `strict_schema.py` (493 lines) converts Pydantic schemas to
  OpenAI strict schemas and strips synthetic nulls. `request_schema.py` (146)
  adds keyed rows and enums, and `unvalidated_decode.py` (178) handles
  tolerant construction.
- Orch's `qualification/strict_json_schema.py` (255) is a smaller second
  implementation of the same conversion and null stripping. It is used only
  by the discover client (`model_runtime.py:16,204,287,467`) and arrived with
  `136abf9 feat(qualification): move runtime tooling into orch`.
- The consumer has no equivalent because it sends no schema. Its
  `response_decode.py` (234) captures provider fields and decodes strict
  JSON, with no conversion to a Pydantic schema. Its `contracts.py` (1,101)
  holds response contracts, not schema conversion.

**Proposal:** keep both converters. They run in different environments, and
they feed different request digests, so merging them changes recorded request
bytes. The only way to remove orch's copy is X2-09 (below), which I do not
recommend now.

### A4. Replay gates

| Gate | Lines | Recording source | Shipped? |
| --- | --- | --- | --- |
| P `src/asago_scenario_generator/replay_gate.py` | 726 | `provider-calls.jsonl` plus `--replay-calls` CLI flag | **yes, in the wheel** |
| C `scripts/replay_gate.py` | 965 | `failure-evidence.json` per item; fake OpenAI client injected through the CLI's transport factory | no (moved out by `b914c9e`, 2026-10-06) |

Measured overlap with `difflib` on stripped lines: 214 matching lines, 93 of
them in blocks of 5 or more lines. The blocks are
`replay_environment`/`install_network_guard` (P244-270 ↔ C344-370) and the
`_first_difference` family (P375-419 ↔ C437-479). The consumer gate is
evidently a port that has since diverged: it has parallel items, a status log,
and Unix-socket allowance. The producer gate has template-removal handling
(`replay_gate.py:327-375`).

**Proposals:**

- **X2-05:** move the producer gate to `scripts/replay_gate.py`, following the
  consumer's `b914c9e`. Its only importers are `tests/test_replay_gate.py`
  and `scripts/replay-check.sh:23` (`python -m ...`). Add
  `stpa/infra/calls_html.py` (383 lines, a `python -m` HTML renderer whose
  only non-hub importer is `tests/stpa/test_calls_html_property.py`). Both
  changes are replay-safe and remove 1,109 lines from the shipped package.
- **X2-10:** do not share the comparison core. About 150 shared lines do not
  justify a third distribution or a vendored copy with a parity check. The
  gates also replay different recordings through different seams.

### A5. Handoff ownership check (X2-04)

The `_FORBIDDEN_KEYS` and `_FORBIDDEN_VALUE_PATTERNS` constants are identical
apart from one comment line: producer `stpa/scenario_prod/handoff.py:116-181`
and consumer `input_adapter.py:45-105`. I checked this by `diff`; it is also
symilar's only 60-line cross-repo block. The scans are equivalent: producer
`handoff_ownership_violations` at `handoff.py:535-555` (with `_iter_strings`
at `:521-533`) and consumer `_ownership_violations`/`_keys_and_strings` at
`input_adapter.py:785-811`. Lane t-own added the shared cases
(`0bc095f5`, 2026-10-07). Consumer `000d7b9` (2026-10-07) had to fix drift
first ("match the producer's handoff ownership scan"). The kit's
`expected-violations.json` now catches drift after the fact. However, each
new forbidden key still needs edits in two repos plus a kit case.

**Proposal:** the producer adds `ownership-rules.json` to the
`scenario-handoff` kit, listing the forbidden keys and the
`[code, pattern, flags]` triples. The producer's generator, `handoff.py`, and
the consumer's `input_adapter.py` all load it. The consumer verifies it
through the existing `verify_contract_lock`.

- Cost: one kit file of about 50 lines, mirrored byte-identically, plus orch
  `doctor` coverage, which already hashes the whole kit.
- Savings: about 60 lines in the consumer and about 40 net lines in the
  producer.
- Effect: future drift becomes impossible rather than detected.
- Rendered prompts and outputs do not change, so the change is replay-safe.

This is low priority by LOC but high for correctness. The scan stays
mechanical: it is a boundary check on producer output, not a semantic
judgment, so it does not replace LLM judgment.

### A6. Consumer handoff validation done twice (X2-03, top finding)

`_handoff_view` (`input_adapter.py:329-348`) validates a handoff in three
steps:

1. A hand-written chain: `_validate_handoff_payload` (`:405-431`) and its
   callees (`:455-784`, about 330 lines).
2. The content digest.
3. The **full mirrored schema**: `first_schema_error(_handoff_schema(...),
   payload)` at `:346-348`.

I ran every kit case and all recorded v4 handoffs through each path offline
(`schema_vs_hand.py`, using the consumer venv and importing only
`input_adapter`):

| Kit | Rejected by both | Hand-only: ownership | Hand-only: attack shape | Hand-only: other | Schema-only (caught later by step 3) |
| --- | --- | --- | --- | --- | --- |
| v3 | 45 | 13 | 0 | 9 | 2 |
| v4 | 59 | 13 | 8 | 9 | 2 |

The schema accepts all 1,839 recorded v4 handoffs from the 2026-10-07 runs,
and so does the hand chain.

The 9 "other" hand-only rules are whitespace-only text and four cross-field
rules:

- An observable criterion requires `claim_level`.
- An analytical-only criterion has no `operation_name`.
- An analytical-only safe outcome has no record or fact references.
- `status == bound` holds exactly when `reason == bound`.

Everything else in the hand chain restates the mirrored schema:

- `_validate_handoff_field_names` (`:468-480`)
- the kind enum and the object checks (`:410-421`)
- `_validate_handoff_gherkin` (`:495-514`)
- most of the observation, safe-outcome, and deduplication type checks
  (`:516-784`)
- `_validate_schema_fields` with `_tool_call_root_rules` (`:691-724`)

The chain exists mainly to give bespoke error wording. The consumer pins that
wording case by case in `tests/test_handoff_schema_cases.py:25-90`
(`_WORDING`), while the kit already ships the producer's codes in
`expected-violations.json`.

**Proposal:**

1. Keep the ownership scan, `_validate_attack_shape`, the version gate, and
   the 9 hand-only rules (about 60 lines).
2. Validate the full schema before the digest, and report
   `schema_violation:<top-level field>` exactly as the producer's
   `handoff_schema_violations` does (`handoff.py:557-575`).
3. Assert the tests against `expected-violations.json` instead of `_WORDING`.

Estimated cut: consumer −180 to −240 src lines and about −50 test lines; no
producer change. This needs no contract change because the frozen v3 schema
already covers the same ground.

The change is behavior-changing on the error path only, because
`InputSourceError` text changes for invalid input. Recorded valid inputs
behave identically, so the replay gate over recorded author stages stays
green. Risk is medium: error text appears in `failure-evidence.json` for
rejected inputs, so check whether orch's diagnosis reads it (I found no
consumer of the exact strings in orch `src/`).

### A7. Tool-call condition language

| Side | File | Lines | Role |
| --- | --- | --- | --- |
| P | `stpa/tool_call_condition.py` | 217 | closed Pydantic shapes (the leaf) |
| P | `stpa/discriminating_condition.py`, `scenario_prod/condition_check.py`, `condition_family.py`, `tool_call_binding.py` | 345 + 1,114 + 952 + 490 | authoring and binding the condition (producer meaning) |
| C | `authoring/condition_eval.py` | 377 | validator and evaluator that mirror Garak; checks authored example captures |
| C | `authoring/condition_types.py` | 163 | operand type findings against the inventory |
| O | `score/evidence.py:519-545`, `beyond_gold/grouping.py:50-66` | about 45 | walk comparisons for operation names and grouping keys |
| Garak fork | `toolcall.ToolCallCondition` | — | the executing detector |

This already uses the right pattern. The producer owns
`tool-call-condition-v1` with `vectors/validate.json` and `evaluate.json`
generated from Garak. The consumer runs every vector
(`tests/test_condition_eval.py:41-46`) and asserts exact Garak error strings.
The producer does not evaluate conditions. Orch's two walkers serve different
outputs.

**Proposal:** none. Replacing the consumer's `validate_condition` with
`schema.json` would lose the exact Garak messages that the vectors pin. In
production only the boolean result is used (`oracle_self_test.py:109`), but
the saving is small (about 60 lines).

### A8. Attack shape

- Producer: the `stpa/models/attack_shape.py` models (385) and a pure
  re-export `stpa/scenario_prod/attack_shape.py` (47; 1 src importer at
  `handoff.py:69` and 2 tests).
- Consumer: `attack_shape.py` (181) holds the cross-field rules the schema
  cannot express, with the producer's rule numbers (`attack_shape.py:1-7`).
  `authoring/shape_gate.py` (152) refuses shapes the target cannot run; that
  is consumer-owned execution feasibility, not a duplicate.
- The 8 v4 `shape-*` invalid cases guard the cross-field rules; the A6
  experiment shows the consumer rejects all 8.

**Proposal:** delete the producer façade (X2-02). Keep the consumer rules:
the contract tests are the guard, and the rules are about 90 lines.

### A9. Contract kits, canonical JSON, and digests

- Consumer `contract_kit.py` (102): `canonical_json`, `framed_digest`,
  `verify_contract_lock`, `first_schema_error`, and `ClaimLevel`. This is
  already the consumer's single home (`target_inputs.py`, `input_adapter.py`,
  and `package_io.py` import it).
- Producer canonical modules:
  - `models/canonical.py` (220) is the reference.
  - `data/canonical.py` (23) has no NFC normalization, for data pins.
  - `stpa/infra/canonical_ids.py` (34) is unrelated: it allocates IDs, and
    only the name matches.
- Orch re-implements framed digests in `qualification/target_profile.py:15-40`,
  `artifact_package_runtime.py:503-512`, and `gold_guard.py:32`.

The cross-repo copies are all pinned by `canonical-digests.json` in each kit,
so the contract-data approach already holds. **Proposal:** none across repos.
Within the producer, see B2 (X2-06).

### A10. `runtime-context.json` has no contract (X2-07)

- Orch writes `runtime-context.json` in
  `qualification/capture_runtime_context.py` (1,948).
- The producer reads it as closed Pydantic models in
  `stpa/scenario_prod/target_observations.py` (442), passed as
  `--target-observations` (`config/projects.yaml:205-206`).
- The consumer reads it with about 100 lines of hand validation
  (`target_inputs.py:346-448`) plus fact derivation (`:202-345`).

No `contracts/` directory in any of the three repos has a kit for this file.
The other cross-repo files (`execution-target-profile.json`, the handoff,
`artifact-package`, and `target-manifest`) all have kits.

**Proposal:** orch, as the writer, owns a `runtime-context` kit (schema,
valid cases, invalid cases, lock), mirrored into both readers and checked by
`doctor`. The consumer swaps its hand validators for `first_schema_error`,
saving about −80 lines. The producer keeps its Pydantic models and adds a kit
test.

The value is mostly drift protection across three owners. Risk is medium
because the schema must accept every recorded context; verify that against
`runs/*/stages/discover/output/runtime-context.json` before you adopt it.

### A11. Other parallel implementations noted

- **Atomic write:** the consumer (`failure_evidence.py:56-68`,
  `input_adapter.py:224`, `package_io.py:191-202`) and orch (5 sites) each
  have their own copy. The cross-repo copies stay because a shared helper is
  not worth a dependency. For the producer, see X2-06.
- **Gherkin rendering:** the consumer's `_render_handoff_gherkin`
  (`input_adapter.py:818-826`) mirrors `HandoffGherkin.to_feature_text`. The
  consumer's production-coverage map
  (`/tmp/asago-refactor-review/coverage/consumer-functions.tsv`) marks it
  tests-only, because the producer always writes the `.feature` companion.
  This is a nit (9 lines).

## Part B: within-producer parallels

### B1. Model-versus-logic pairs (legitimate layering)

| Concept | Model module | Logic module(s) | Verdict |
| --- | --- | --- | --- |
| Target realization | `models/target_realization.py` 2,425 (closed contracts) | `pipeline/target_realization.py` 2,681 (pure composition); `stpa/target_realization/provider.py` 1,267 (LLM adapter) | Layering. symilar's 7–8-line matches (`models/target_realization.py:361-376` ↔ `provider.py:111-122`) are request-schema models (`TargetDerivedICADraft` repeats `SystemicICA` fields). Merging them changes request schemas, so it is not replay-safe and the yield is low. |
| Scenario realization | `models/scenario_realization.py` 245 | `pipeline/scenario_realization.py` 303 | Layering. |
| Obligation consideration | `models/obligation_consideration.py` 793 | `pipeline/obligation_consideration.py` 892 | Layering. The docstrings state the split (`models/...:1-8`, `pipeline/...:1-6`). |
| Loss analysis | `stpa/models/loss_analysis.py` 524 (boundary schema) | `stpa/system_model/loss_analysis.py` 3,212, `loss_analysis_gates.py` 2,677, `loss_analysis_repair.py` 3,363 | Layering. The volume problem is inside the logic modules, which are the slice reviewers' scope. |
| "Three manifests" | `manifest.py` 36 is **atomic write**, not a manifest | `stpa/infra/manifest.py` 62 is the `STPARunManifest` model; `manifest_helpers.py` 89 counts calls per stage; `pipeline/synthesis_manifest.py` 806 is the synthesis manifest | Not duplicates. `manifest.py` is misnamed; fold it into the X2-06 helper. |

### B2. Canonical JSON and atomic writes (X2-06)

Canonical-JSON variants in the producer (measured):

| Site | NFC | `allow_nan` | Key-collision check | Identical to `models/canonical.py`? |
| --- | --- | --- | --- | --- |
| `models/canonical.py:96-147` | yes | False | raises | reference |
| `pipeline/projection_contracts.py:61-108` (`canonical_json_bytes`, `_normalize_unicode`, `_normalized_mapping`, `_digest`) | yes | False | raises | **yes**: byte-identical output, because tuples serialize as lists |
| `stpa/models/scenario_context.py:385-422` (`semantic_digest`, `_canonical_json`, `_normalize`) | yes | False | silently merges | yes, except on NFC key collision |
| `models/attack_pattern_digests.py:78-95` | yes | False | no | **no**: dumps in `mode="python"` and sorts unordered fields |
| `pipeline/synthesis_manifest.py:657` | no | True | — | no |
| `target_discovery/prompts.py:172` | no | True | — | no |
| `data/canonical.py:15` | no | False | — | no |

**Proposal:** point `projection_contracts.py` and `scenario_context.py` at
`models.canonical.canonical_json_bytes` and `compute_framed_digest`. That
removes about 60 lines with byte-identical digests. The one exception is an
input with colliding NFC keys, which would now raise instead of merging.
Leave the four intentionally different variants alone, because changing them
changes digests.

Also merge the three atomic writers into one `atomic_write_bytes` (about −30
lines):

- `manifest.py:10-36`
- `stpa/scenario_prod/target_profile_publication.py:40-56`
- `stpa/system_model/risk_coverage_review.py:906-935`, which lacks the
  directory fsync

The merge is replay-safe, because file bytes do not change and only
durability improves.

### B3. Façades and hubs (X2-01, X2-02)

Pure re-export façades (non-`__init__`), found by AST scan (`facades.py`):

| Module | Lines | Src importers | Dev importers |
| --- | --- | --- | --- |
| `models/attack_pattern.py` (with a module `__getattr__` for "legacy private helper imports") | 194 | 0 (only the `models` hub) | 15 test files |
| `stpa/scenario_prod/attack_shape.py` | 47 | 1 | 2 |
| `stpa/infra/model_profiles.py` | 18 | 2 | 2 |

The other small modules the scan flagged (`_constants.py`, `_validation.py`,
`obligation_funnel.py`, `resource_operations.py`, `outcome_grounding.py`,
`assembly.py`) hold real definitions and are not façades.

The hub tables are in Part C.

### B4. How each stage calls the LLM

The producer has **one shared loop**: `call_with_policy`
(`stpa/infra/llm_helpers.py:1184-1338`) with `CorrectionPolicy`, preflight,
decode, validate, exact-feedback correction, and logging. Its call sites
(measured):

- 15 modules make 28 calls to `call_with_policy`, and 15 modules construct
  `CorrectionPolicy`. These span `system_model` (9 modules),
  `obligation_aware` (2), `target_realization` (1), `scenario_prod/stage5`
  (2), and `target_discovery/llm_interpreter.py` (1).
- No stage calls `llm_client.complete` directly; the only `.complete(`
  caller is `llm_helpers.py`.
- The "attempt" loops I found (`ica_verification.py`, 29 matches) are domain
  bookkeeping, not request loops.

The pattern's total size is about 6.1k lines for `stpa/infra` plus
`strict_schema`, `request_schema`, and `model_profiles` (measured 6,117). Per
stage, the remaining glue is the `CorrectionPolicy` construction and result
validators. No second loop exists to consolidate. The size of `llm.py` and
`llm_helpers.py` is a slice-level question.

The consumer's equivalent is the orchestrator's dispatch path:
`authoring/orchestrator.py` with `journal.py` and `correction.py`. It is
separate by ownership and format; see A1.

## Part C: import reachability

### Method

`importgraph.py` parses every tracked `.py` file in the three repos with
`ast` and resolves the following:

- relative imports
- `from pkg import name`, where `name` is a submodule
- every parent package of an imported module, since Python runs each
  `__init__`
- imports inside functions (lazy imports)
- `importlib.import_module` and `__import__` calls with string literals

It reports `TYPE_CHECKING` imports separately. No `importlib` string imports
exist in the producer or consumer `src/`. Jinja uses
`FileSystemLoader(prompts_dir)` (`stpa/infra/templates.py:25`), which loads
templates, not Python modules.

Production roots:

- **Producer:** `asago_scenario_generator.cli`, whose only command is
  `generate` (`cli/synthesis.py:26`), and
  `asago_scenario_generator.target_discovery.cli` (`mcp`). These are the two
  `[project.scripts]` entries, which orch runs as `{bin:producer}/...`
  (`config/projects.yaml:198`, `run/discover.py:158`).
- **Consumer:** `asago_artifact_generator.cli`.
- **Orch:** `asago_orch.__main__`, plus the modules orch launches with `-m`:
  - `qualification.capture_runtime_context` and `run_recipe`
    (`run/discover.py:196,626`)
  - `run_fresh_package_live` and `probe_detector`
    (`config/projects.yaml:268,289`)

Orch never imports the producer or consumer. The one string reference,
`tests/qualification/test_artifact_package_runtime.py:128`, is a forbidden
pattern. The scan found 0 cross-repo import edges.

`transparent.py` is a second, "need-based" mode. It resolves each name
imported through a re-export `__init__` to its defining submodule. It also
gives pure re-export packages no outgoing edges. This mode approximates which
modules production actually needs, rather than which ones Python executes.

### Results (measured; lines are `wc -l`)

**Runtime mode (what Python executes):**

| Repo | Src modules | Reachable in production | Only from tests/acceptance/scripts | From nothing |
| --- | --- | --- | --- | --- |
| Producer | 195 / 92,417 | 194 / 91,691 | 1 / 726 (`replay_gate`) | 0 |
| Consumer | 39 / 19,235 | 39 / 19,235 | 0 | 0 |
| Orch | 69 / 27,356 | 67 / 26,968 | 2 / 388* | 0 |

\* Orch's `qualification/live_helpers.py` (68) and `stage_coverage/worker.py`
(320) are launched by file path (`run_fresh_package_live.py:88`,
`stage_coverage/report.py:133-136`), so both are production too.

**Need-based mode (hubs see through to defining modules):**

| Repo | Needed in production | Dev-only | From nothing | Pure re-export hubs |
| --- | --- | --- | --- | --- |
| Producer | 177 / 90,144 | 4 / 1,322: `replay_gate` 726, `stpa/infra/calls_html` 383, `models/attack_pattern` 194, `stpa/scenario_prod/__init__` 19 | 0 | 14 / 951 |
| Consumer | 37 / 19,088 | 0 | 0 | 2 / 147 |
| Orch | 62 / 26,895 | 3 / 398 (the two file-launched modules, plus `asago_orch/__init__` 10) | 0 | 4 / 63 |

The headline is that module-level dead code is essentially zero. Only about
1.4% of producer `src` lines is dev-only even in need-based mode, and all of
it is tooling or façades (X2-02, X2-05). Unreached code lives inside reachable
modules, at symbol level:

- vulture's `producer-vulture-used-only-by-tests.txt` lists 228 symbols
  (consumer: 7).
- The consumer's production-coverage map
  (`/tmp/asago-refactor-review/coverage/README.md`) shows 747 of 817
  functions run in production, 66 are tests-only, and 4 never run. Statements
  split 83.0% production, 14.4% tests-only, and 2.5% never.
- The producer coverage map is still pending.

### Re-export hubs (`__init__.py` with `__all__`)

"Via hub" counts importers that import a non-module name from the package
itself. "Bypass" counts importers outside the package that import a
submodule directly. Measured by `importgraph.py`:

| Hub | `__all__` | Lines | Src via hub | Dev via hub | Src bypass | Dev bypass |
| --- | --- | --- | --- | --- | --- | --- |
| P `models` | 190 | 407 | 2 (`data/threat_gating.py:31`, `data/loaders.py:18`) | 3 | 71 | 106 |
| P `stpa.models` | 111 | 266 | 0 | 1 (`test_envelope_enrichment_property.py:50,594` asserts names are in `__all__`) | 73 | 181 |
| C `authoring` | 60 | 146 | 0 | 0 | 1 | 74 |
| P `stpa.system_model` | 29 | 82 | 0 | 14 (mostly `PROMPTS_DIR`) | 1 | 85 |
| P `target_discovery` | 24 | 55 | 0 | 5 | 0 | 6 |
| P `pipeline` | 22 | 57 | 0 | 0 | 3 | 51 |
| P `stpa.infra` | 19 | 64 | 0 | 0 | 37 | 135 |
| P `stpa.obligation_aware` | 18 | 63 | 1 | 0 | 6 | 42 |
| O `run` | 19 | 49 | 1 | 8 | 6 | 17 |

**X2-01 proposal:** reduce `models`, `stpa.models`, `stpa.infra`, and
`pipeline` (producer) and `authoring` (consumer) to a docstring.

- Re-point the 2 producer src importers and about 4 test importers.
- Drop or rewrite the `__all__` assertion at
  `test_envelope_enrichment_property.py:594`.
- Keep `stpa.system_model` for `PROMPTS_DIR`, or point its tests at
  `_constants`. Keep `target_discovery`, which its tests use as an API.

All five hubs are pure imports plus `__all__`; I checked by AST and found no
side-effect statements. Emptying them also stops every `models.*` import from
eagerly loading all 15 submodules. The change is replay-safe because no
output changes. The residual risk is an import-order dependency (for example
Pydantic forward references) that the hub happens to satisfy; the full test
suite catches that.

`asago_orch.run` is used through the hub by `__main__`, so leave it.

## Suggested lanes

1. **Lane x2-hubs (producer + consumer, low risk; X2-01, X2-02):** empty five
   hubs, delete three façades, and re-point imports. Gates: each repo's
   quality and pytest runs, plus a replay of one recorded run per repo.
   About −1,170 lines.
2. **Lane x2-input (consumer only, medium risk; X2-03):** drop
   schema-restating validators, emit kit codes, and replace `_WORDING` with
   `expected-violations.json`. Gates: consumer pytest and the replay gate over
   the three w3c6 author stages. About −230 to −290 lines including tests.
3. **Lane x2-canon (producer only, low risk; X2-06, X2-05):** unify the
   canonical, digest, and atomic-write helpers, and move `replay_gate` and
   `calls_html` to `scripts/`. Gates: canonical-digest kit tests and the
   replay gate. About −90 lines, plus −1,109 shipped.
4. **Lane x2-contracts (producer authority + consumer + orch doctor,
   low–medium risk; X2-04, X2-07):** add ownership rules as kit data, and
   add an orch-owned runtime-context kit. Mirror byte-identically and pass
   `uv run asago-orch doctor`. About −180 lines, plus new kit data.
5. **Decision only (X2-08):** decide whether orch's discover client should
   make the one recorded transport retry.

## Checked and rejected

- **Shared LLM client package (A1):** the two feature sets and ledger formats
  differ by owner. The only shared text is the 12-line retry predicate, which
  is tested in each repo.
- **Merging orch's `strict_json_schema.py` into the producer's
  `strict_schema.py`:** they run in separate environments, and merging them
  changes recorded request bytes.
- **X2-09, moving discover's query-planning LLM call into the producer's
  `asago-target-scan` and deleting orch `model_runtime.py` and
  `strict_json_schema.py` (about −750 orch lines):** this crosses the
  discover ownership line, changes the stage interface, and invalidates
  recorded discover runs. Revisit only if orch's client has to grow (for
  example to add the retry from X2-08).
- **Shared replay-gate core (X2-10):** about 150 shared lines over different
  recording seams.
- **Consumer `validate_condition` replaced by `schema.json`:** this would lose
  the exact Garak error strings that the vectors pin.
- **Consumer attack-shape rules as JSON Schema:** sequential positions and
  per-channel speaker rules are not expressible cleanly, and kit cases
  already guard them.
- **Merging `SystemicICA` with `TargetDerivedICADraft` and the duplicated
  `action_state`/`hazard_path` literals** (`stpa/obligation_aware/provider.py:500-515`
  ↔ `stpa/target_realization/provider.py:128-150`): these are request-schema
  models, so merging them changes request schemas, and the yield is low.
- **Consumer `strict_json_schema` profile control accepted but never sent:**
  this is deliberate and documented (consumer `README.md:87-89`).
- **Untracked `*.py.manifest.json` files under producer `src/`:** they are
  gitignored local artifacts and outside the tracked-files scope.
- **`models/attack_pattern_digests.py`, `synthesis_manifest.py`,
  `target_discovery/prompts.py`, and `data/canonical.py` canonical
  variants:** their settings differ intentionally, and merging them changes
  digests.
- **Orch's two condition walkers** (`score/evidence.py:530-545`,
  `beyond_gold/grouping.py:50-66`): they produce different outputs (operation
  sets versus grouping keys).
