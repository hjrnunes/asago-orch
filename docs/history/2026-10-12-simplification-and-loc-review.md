# Asago follow-up review: implementation status, simplification, and LOC elimination

Review date: 2026-10-12. Status: review and recommendations; no production changes made.

**All seven bugs in the [October 11 review](2026-10-11-cross-repository-code-review.md) are fixed. Two of its four structural recommendations are implemented: centralized physical-request accounting and shared binding conformance cases. Pure normalization and pure producer repair decisions remain outstanding.**

The deeper review found three additional correctness defects and eight concrete consolidation opportunities worth approximately **593–730 net production Python lines**. This estimate includes replacement code, excludes test reductions, and counts overlapping recommendations once. Larger changes to admission, evidence flow, and producer manifests could simplify the architecture further, but their savings are not established by inspection alone.

The dominant problem is repeated interpretation of the same information: binding declarations checked by two engines, condition semantics maintained in two source files, an admitted route reconstructed later, and canonical execution evidence converted back into older representations. Deleting those extra interpretations offers more value than shortening functions or moving them into new files.

## Scope and measurement

| Repository | Previous reviewed revision | Current reviewed revision |
| --- | --- | --- |
| asago-orch | `f5ff7623e1cb7b04aa426c8b25d6623d11088930` | `994085698de01b995d709bc7ac39e2dab4b1c80d` |
| asago-scenario-generator | `effd911be4c17a4907d6d933df6a3367ce95dc51` | `79b5ff3be888f2ed4dbb9e99f0f47731fbf7ed7c` |
| asago-artifact-generator | `b6536a74d2caa89289c2d480bd107f7ccf10d994` | `83583cd78facc1fc2a39609d8adfae80f9eddf99` |

The previous report is the specification for the implementation audit. Repository `CLAUDE.md` files and the orchestration instructions supply the standards. The review examined current source, changes since those revisions, call sites, duplicated function bodies, and focused offline reproductions. It is a targeted architectural review, not a claim that every line or runtime path has been audited.

Counts below are physical lines in tracked `.py` files, including comments, docstrings, blank lines, and embedded prompts. Production means files under `src/`, including adapter packages; tests means files under a `tests/` directory. Scripts and other Python files are excluded. Changes are additions minus deletions between the two listed commits.

| Repository | Current production LOC | Production change | Current test LOC | Test change |
| --- | ---: | ---: | ---: | ---: |
| Orch | 34,934 | +279 | 47,666 | +812 |
| Scenario generator | 93,584 | +1,049 | 132,621 | +3,621 |
| Artifact generator | 24,351 | +2,328 | 30,706 | +2,518 |
| **Total** | **152,869** | **+3,656** | **210,993** | **+6,951** |

These changes include work beyond the earlier recommendations. In particular, the consumer's required report-kit mirror accounts for 1,394 production lines. Prompt extraction also changes Python counts without necessarily reducing total maintained content. The table establishes scale; it does not equate growth with a design failure. The supported near-term deletion estimate is roughly 0.4–0.5% of current production Python LOC.

## Spec audit: what was implemented

| Earlier recommendation | Status | Evidence at current revisions |
| --- | --- | --- |
| F1: service-tier fallback bypasses request caps | **Fixed** | The original cap-one reproduction now sends one HTTP request. A cap-three run with a 429, plan, and artifact sends and accounts for three. [RequestBoundary.dispatch](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/transport.py:42) gates every physical send. |
| F2: authorization sanitization leaves credentials | **Fixed** | Complete Bearer and Basic values are removed from the discovered profile and actual interpretation prompt. [Dedicated authorization redaction](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/target_discovery/redaction.py:27) precedes generic sensitive-text handling. |
| F3: authoring accepts non-executable stimulus slots | **Fixed** | Plan and artifact checks cover final text, history, scalar types, and identifier syntax. Original undeclared-history and non-scalar counterexamples now return findings. |
| F4: deduplication conflates functional and adversarial scenarios | **Fixed** | [Internal groups include scenario kind](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/scenario_prod/deduplication.py:137), preserving one canonical per kind without changing the public key. Both original winner-order reproductions pass. |
| F5: launcher loses selected configuration | **Fixed** | Explicit configuration reaches the child and [its resolvers](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/run_fresh_package_live.py:207). Tests cover adapter, revision, read-only operations, and default/explicit configuration behavior. |
| F6: reuse ignores target identity | **Fixed** | [Reuse policy](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/run/target_mode_policy.py:72) compares target identity before a new run is created. Tests cover cross-target stages, same-target reuse, twin mode, and legacy records lacking identity. |
| F7: malformed prerequisite binding names crash correction | **Fixed** | Arrays and objects produce type findings; orchestrator tests demonstrate a correction request remains possible. The new defect N2 below concerns a different field. |
| One physical dispatch/accounting boundary | **Implemented** | First attempts, transport retries, and tier fallback use the same reservation/send path. Combined fallback-plus-retry coverage exists. |
| Shared executable binding conformance cases | **Implemented** | Thirty consumer-owned cases are mirrored into orch. Both repositories exercise them; orch rejects unsupported array traversal. Contract mirrors pass doctor. |
| Explicit normalization and pure checks | **Outstanding** | [Artifact checks still rewrite the supplied plan](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/checks.py:516); [plan checks normalize while validating](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/checks.py:1037). Reviewed-candidate snapshots improve evidence but do not make these operations pure. |
| Pure producer repair decisions, separate from callbacks/journals | **Outstanding** | [run_targeted_repair](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/system_model/loss_analysis_repair.py:3758) still uses a mutable outer verdict list, a parse/merge/validate callback, cleanup callbacks, and journal/warning mutations. |

The behavior fixes are implemented. The outstanding items are architectural recommendations; this report does not treat them as failed bug fixes.

## Additional correctness findings

All three findings are P2: concrete defects for the normal development queue. They were reproduced offline. They are not claims about historical live-run incidents.

### N1. Fresh execution reconstructs admission and loses `judge_turns=all`

**Owner: orch.** [Pre-service validation](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/run_fresh_package_live.py:486) calls `admit(..., judge_turns=request.judge_turns)`. It keeps the package, route, and setup separately. Later, [_execute](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/run_fresh_package_live.py:1092) passes only the package into `execute_frozen_live_package`. That function [admits it again](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/frozen_live_dispatch.py:1200) using the default `judge_turns="final"`.

An offline reproduction used the existing three-turn `v4_package` fixture, admitted it with `all`, invoked the real fresh-launcher `_execute`, and intercepted session execution before any lifecycle or service could start:

```text
preflight route: judge_turns=all,   max_semantic_judge=3
execution route: judge_turns=final, max_semantic_judge=1
```

The capture object still uses the preflight route when constructing tool values. Consequently, the tool configuration and execution's recorded route/maximum can disagree. This reproduction establishes the route mismatch; it does not establish that the tool actually sends only one judge request or that a live run fails.

**Recommended change:** preserve the existing `Admitted` value through the private launcher flow and pass it to the execution API, which already accepts it. Keep immutable-member validation for callers supplying a path/package and retain dynamic port/service checks. Do not remove admission validation from the public entry point.

**Regression:** drive the fresh-launcher path for a three-turn package in both `all` and `final` modes; compare tool values, execution route, maximum judge allowance, and final receipt. Existing `test_judge_turns_selects_the_turns_the_judge_grades` tests use a helper path that already passes admitted state and therefore miss this reconstruction.

### N2. A malformed binding source kind bypasses correction by crashing

**Owner: artifact generator.** [_binding_source_ref_findings](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/checks.py:1695) evaluates `source_kind not in SOURCE_KINDS` after the detailed validator has already identified an invalid type. An array or object is unhashable and raises `TypeError`.

Reproduction: start with the valid `world("refund")` fixture, set `plan["runtime_bindings"][0]["source_kind"] = []`, and return that plan from the scripted first authoring call. The actual orchestrator sends one request and saves:

```text
status: failed
terminal: {attempt_index: 0, reason: authoring_crashed, stage: plan}
findings: [(authoring_crashed, run)]
```

No correction request occurs. The earlier prerequisite-name fix is correct; the same unchecked-shape failure survives in another validator branch.

**Recommended change:** stop dependent source validation after invalid source-kind shape, and consolidate binding validation as described in S2. Cover both arrays and objects through the orchestrator, asserting a field-specific finding and a correction opportunity.

### N3. The author report counts logical steps as physical model requests

**Owner: artifact generator.** [Report `_usage`](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/report/sections.py:106) returns `len(steps)`. The report's step projection loses the additional requests recorded in `transport_retries`.

An actual offline authoring run scripted a 429 followed by a valid plan and artifact:

```text
status: accepted
HTTP requests: 3
budget.total_dispatched: 3
report counts(...).requests: 2
```

Both the HTML “Model requests” total and `stage-summary.json.usage.model_requests` inherit that undercount. Runtime budget enforcement is correct, so this does not reopen F1.

**Recommended change:** preserve physical-attempt count in the report model and sum it separately from timeline steps. Test ordinary success, tier fallback, transport retry, and a refused extra attempt. A refused send must not increase the physical count.

## Standards and simplification review

The opportunities below are design judgments based on duplicated rules, redundant representations, and hidden mutable state. They are not formatter/linter findings. Repository ownership, independent runtime environments, immutable runs, and contract mirrors constrain the proposals.

### Near-term deletion plan

| ID | Owner | Change | Estimated net production LOC removed |
| --- | --- | --- | ---: |
| S1 | Consumer/MiDojo adapter | Package one evaluator source instead of maintaining a second copy | 300–330 |
| S2 | Consumer | One structured binding checker, with a fail-fast adapter | 90–120 |
| S3 | Consumer adapters | Share common boundary-record decoding | 75–100 |
| S4 | Consumer adapters | Share adapter CLI mechanics | 40–65 |
| S5 | Orch | Execute Garak through the existing phase runner | 30–40 |
| S6 | Producer | Share defender/context reference collectors | 25–30 |
| S7 | Consumer | Delete the redundant prompt cache and fallback plumbing | 18–25 |
| S8 | Producer | Consolidate repeated repair-record serialization | 15–20 |
| **Total, counted once** | | | **593–730** |

These are planning estimates rather than measured patch results. They allow for replacement helpers and call-site plumbing, and exclude all test/fixture deletions. They assume existing external behavior is retained. Each change should be accepted on its own merit; a new generic framework can easily consume the predicted savings.

### S1. Package one condition evaluator source

**Dimensions: What × Where — condition semantics coupled to runtime packaging.**

The authoring [condition_eval.py, lines 28–377](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/condition_eval.py:28) is repeated in MiDojo's [asago_verifiers.py, lines 36–385](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/packages/asago-bundle-midojo/src/asago_bundle_midojo/bundle_files/asago_verifiers.py:36). AST comparison found 27 identical function/class definitions spanning 268 lines; constants and spacing bring the repeated block to about 350 lines.

MiDojo's separate interpreter explains why generated suites must contain the evaluator. It does not require two independently maintained source implementations. Keep one stdlib-only evaluator and have [compilation](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/packages/asago-bundle-midojo/src/asago_bundle_midojo/compiler.py:279) include its bytes alongside a thin verifier wrapper.

**Deletion calculation:** approximately 350 repeated lines minus 20–50 lines of import/resource-packaging adjustments gives 300–330 net. This includes the compiler's current import of validation/constants from the copied verifier. Existing frozen bundles remain unchanged; new bundles naturally receive new digests.

**Proof required:** authoritative condition vectors, compiled-suite verifier tests, compile/instantiate/parse tests, and importing the generated suite without the consumer package installed. Keep MiDojo's native call translation and verifier result mapping. Delete the source-copy parity test only when compiled-source identity makes it redundant.

### S2. Use one binding-validation engine

**Dimensions: Why × How — executable rules coupled to the error-reporting API.**

[_collect_binding_findings](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/checks.py:1489) runs detailed validation and, when that succeeds, invokes `validate_bindings` on the same declaration. The second implementation repeats parsing, field checks, closed-value checks, source/schema lookup, and type compatibility. [bindings.py:133](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/bindings.py:133) serves live prompt/example callers, so deleting the API without replacement would break behavior.

Use one checker returning structured findings and parsed bindings. Keep a small fail-fast adapter that raises `BindingValidationError` for callers needing that interface. Authoring can still collect independent faults, preserve paths, and attach repair suggestions.

**Deletion calculation:** the second validation loop is 44 lines; duplicate field checks 11, closed-value checks 11, and source/schema handling 53, with additional repeated parsing checks. Allow 25–45 lines for bridges/adapters: approximately 90–120 net. Do not count normalization changes from D1 in this estimate.

**Proof required:** shared binding cases, malformed shapes through correction, repair-option tests, source namespace/record-key companion rules, and rendered prompt golden tests. N2 is direct evidence that maintaining the two rule paths is already error-prone.

### S3. Share the adapters' boundary-record codec

**Dimensions: What × Who — common orch evidence decoding coupled to tool identity.**

Garak [report_parse.py:511–593](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/packages/asago-bundle-garak/src/asago_bundle_garak/report_parse.py:511) and MiDojo [records.py:88–163](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/packages/asago-bundle-midojo/src/asago_bundle_midojo/records.py:88) both interpret MCP envelopes, join text blocks, decode JSON values, handle `isError`, format JSON-RPC errors, and recognize counts. Their text extraction is AST-identical.

Move common decoding into the existing `asago_bundle_core` dependency. Retain adapter-local native format translation and record admission. Garak's sequential turn indices and MiDojo's sink-delivery/malformed-record policy are real differences.

**Deletion calculation:** remove approximately 85–110 repeated lines, retain 10–15 lines of imports/wrappers: 75–100 net.

**Proof required:** both parsers' fixtures, error envelopes, mixed text/JSON payloads, sequential indices, and MiDojo sink delivery. Preserve the orch-owned receipt contract byte-for-byte.

### S4. Share adapter CLI mechanics

**Dimensions: How × Who — command execution mechanics coupled to adapter identity.**

The Garak [CLI, lines 22–103](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/packages/asago-bundle-garak/src/asago_bundle_garak/cli.py:22) and MiDojo [CLI, lines 22–99](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/packages/asago-bundle-midojo/src/asago_bundle_midojo/cli.py:22) repeat compile/instantiate handlers, JSON input, errors, capability gaps, and exit codes. Their compile and instantiate handlers are AST-identical.

Use a small bundle-core CLI builder supplied with the three operations and tool-specific parse options. Preserve both console scripts, help text, and Garak's optional `--report`. A registry or inheritance hierarchy is unnecessary.

**Deletion calculation:** roughly 160 lines become 95–120 shared/configuration lines: 40–65 net. Retain command-level tests for both adapters and parameterize common mechanics.

### S5. Remove Garak's second subprocess execution path

**Dimensions: How × Who — phase execution coupled to one tool's identity.**

[GarakEntry.generate, lines 236–264](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/garak_entry.py:236) repeats the existing phase runner's subprocess launch, timeout handling, and status writing. The [runner dynamically calls it](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/tool_runner.py:79) when an entry exposes `generate`. This is active code, not an unused method.

Garak already declares a `run` phase with its argv, cwd, timeout, and `capture="garak"`. Let that declaration use the ordinary phase runner and remove the special dispatch branch and duplicate launch implementation.

**Deletion calculation:** about 33 method lines plus the special branch, with a small allowance for test-injection/call-site adjustments: 30–40 net. Keep `BundleEntry`'s adapter-command runner; it serves a different purpose. Do not claim a process-tree cleanup improvement without separately changing and testing that behavior.

**Proof required:** exit codes, timeout `-1`, exact capture filenames/status payload, and native-output reporting. The shared runner also populates `ToolRun.statuses/native`; check callers before changing the historical empty-result behavior. Migrate the direct `generate` tests and pinned-Garak fixture to the supported `run_tool` entry point. Preserve the generic served-tool cleanup tests.

### S6. Share producer source-reference collectors while retaining policy differences

**Dimensions: What × Where — structural reference traversal duplicated by presentation and validation.**

[validators.py:201–239](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/scenario_prod/validators.py:201) and [presentation.py:460–495](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/scenario_prod/presentation.py:460) repeat defender/context traversal. Their four functions occupy about 71 lines.

Share the two leaf collectors and let validation explicitly add its extra controller/control-action IDs. The sets are not completely identical; merging policy indiscriminately would widen accepted evidence references.

**Deletion calculation:** about 71 lines replaced by a 37-line shared pair plus approximately six caller lines: 25–30 net. Verify causal-tree grounding and exact allowed-reference sets, including coordination paths.

### S7. Delete the consumer's redundant prompt cache

**Dimensions: Value × Time — stage-level mutable cache coupled to per-dispatch provenance.**

The orchestrator maintains `_prompt_packets` and threads it into [package assembly](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/package_assembly.py:169) solely to provide `_attempt_user_prompt`'s fallback. But [every production ledger dispatch](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/journal.py:340) already stores `prompt_user=packet.user`. The package assembly production caller and failed-request export use that ledger.

Export `record.get("prompt_user")`, remove the cache, assignments, fallback, and parameter threading, and preserve graceful absence for synthetic test ledgers. Estimated net deletion: 18–25 lines. This also removes the chance that a stage-level cache supplies a different correction/review prompt than the dispatch that actually ran.

**Proof required:** dispatch provenance, failed request files, package usage normalization, and review/correction prompt identity. Keep exposed `AuthoringResult.raw_responses` aliases; their compatibility has not been established as removable.

### S8. Consolidate repair-record serialization

**Dimensions: What × How — repair identity coupled to journal serialization mechanics.**

[record_loss_presence_repair, lines 1609–1632](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/system_model/loss_analysis_repair.py:1609) and [record_missing_hazard_chain_repair, lines 1653–1676](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/system_model/loss_analysis_repair.py:1653) repeat the same proposed/applied/outcome serialization, differing in record kind, identity, and entries.

Use one small recorder with explicit data arguments. Keep semantic repair decisions outside it. Approximately 48 lines become 28–33: 15–20 net. Assert exact record payloads for repaired/rejected outcomes and preserve the existing identities and raw-step suffixes. This does not implement the broader pure-repair recommendation by itself.

## Architecture view: larger simplifications

The existing repository split is useful: the producer owns scenario semantics, the consumer owns authored packages and tool compilation, and orch owns execution and scoring. Most removable complexity sits inside these boundaries or in multiple representations of their contracts.

### D1. Normalize once and make accepted plans stable

**Dimensions: Value × Time and What × When.** Artifact validation can change its input plan, and journal references depend on when that mutation occurs. A fixture reproduction removed a prerequisite consumer, ran `collect_artifact_findings_v2`, and observed the consumer added back to the supplied plan. This proves mutation; it does not prove every already-normalized accepted plan changes again.

Keep `normalize_binding_declarations`, but make stage entry produce a normalized candidate and explicit transformation list. Validation, prompt construction, artifact checks, and journal recording then read that canonical value. Public convenience wrappers can normalize a copy. Preserve the original provider response and freeze or independently copy the accepted plan.

The repeated sites include [artifact normalization](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/checks.py:527), [source canonicalization inside checks](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/checks.py:1647), normalization in `supplied_binding_values` and prompt construction, and [transformation-list slicing](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/orchestrator.py:1483). Expected additional net deletion is only about 20–40 lines after stage-entry plumbing; the main gain is stable provenance and fewer mutation sites. Excluded from the near-term total because this changes the stage boundary.

### D2. Carry admitted state rather than reconstructing it

**Dimensions: Why × When.** Preflight and execution derive the same policy at different times with different inputs, producing N1. Retain one admission result, while leaving genuinely dynamic checks at execution time. The existing `Admitted` type already provides the seam; introducing another general-purpose context type is unnecessary.

This is primarily a correctness change. No substantial LOC reduction is claimed: public package loading, digest checks, port availability, and service identity checks still have jobs. Do not remove them just because the private launcher can reuse its static admission.

### D3. Stop converting canonical execution receipts back through legacy evidence

**Dimensions: What × How — current evidence semantics coupled to historical record layout.**

The live path currently does roughly this:

```text
adapter execution-receipt-v1
    -> tool_evidence: frozen-format detections, messages, calls
    -> frozen_runtime: evidence packet, reconstructed result, ledgers
    -> execution_receipt: canonical execution record plus frozen evidence
```

The conversions begin in [generation_dispatch](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/run_fresh_package_live.py:902), [tool_evidence](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/tool_evidence.py:59), and [_dispatch_generation](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/frozen_runtime.py:323). Detector outcomes become numeric scores and nested legacy results, then become rich outcomes again. This increases the number of places that must understand turns, attempts, judge counts, and failures.

Prefer one internal canonical receipt/result throughout the new execution path, with one explicit serializer for the historical frozen receipt. Preserve old-run readers, legacy failure type strings, per-attempt/per-turn evidence, and persisted `receipt.json` compatibility. The later adapter parse with boundary records has a distinct purpose: it incorporates settled request/call evidence. Do not delete that parse merely because another parse occurs earlier.

**No net deletion estimate yet.** A replacement compatibility serializer is required, and the existing files are not wholly redundant. First implement a small offline parity experiment for single-turn, sequential, failed-turn, repeated-attempt, and boundary-enriched receipts. Compare every persisted field before proposing broad removal.

### D4. Give producer repair a pure decision result

**Dimensions: What × How × When.** [run_targeted_repair, around lines 3758–3890](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/system_model/loss_analysis_repair.py:3758) combines parsing, semantic merge, validation, cleanup, callbacks, warning updates, and durable recording. Its outer mutable verdict list makes callback timing part of the result protocol.

Return a decision value containing the merged draft, proposed/applied changes, warnings, and verdict. The runner can then perform cleanup, notifications, and record writing once. Preserve the exact repair opportunities and semantic rejection rules. This may initially add lines; splitting the 4,076-line module alone does not eliminate work or prove simplification.

### D5. Carry producer manifest contributions as data

**Dimensions: What × Where × When.** [SP3's manifest handling, run.py:1420–1559](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/scenario_prod/run.py:1420) reconstructs prior-stage information from files although the full pipeline already has the SP1 result.

Pass a typed manifest contribution to the final writer in the full pipeline; retain one disk-loading boundary for standalone/resumed SP3. About 125 function/class lines are involved. Allowing 65–85 replacement/plumbing lines suggests **40–60 net**, conditional on preserving standalone missing/malformed-manifest behavior. Excluded from the near-term total. Verify deterministic manifest ordering, stage status, and existing output locations.

## Conditional model removals

These have identifiable removal targets, but direct Python API compatibility needs a deliberate decision before implementation. They are excluded from the 593–730 estimate.

| Candidate | Why it may be removable | Expected net reduction | Condition |
| --- | --- | ---: | --- |
| [CausalFactorDeclaration](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/scenario_prod/stage5/wire.py:46) and [assembly copy](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/scenario_prod/stage5/assemble.py:207) | Provider wire data already has a separate model. Deterministic compilation builds this intermediate declaration, which assembly copies into `CausalFactor`, principally renaming evidence to description. Compile directly to the final model. | 35–40 | Retain source-namespace and evidence validation; migrate supported direct callers and tests of the intermediate type. |
| [ScenarioSpec stimulus/oracle/prepared fields](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/models/scenario_spec.py:175) and [StimulusTurn](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/models/semantic_conditions.py:80) | Production reference checks found no reads/writes of the obsolete fields beyond definitions. Normal dumps already omit their `None` defaults. They retain concepts now owned by consumer authoring. | About 50 | Confirm old direct `ScenarioSpec` construction/deserialization is not supported. Preserve negative handoff contract cases that forbid producer-authored runtime material. |

A producer import-graph scan found all 212 Python modules reachable from current CLI roots. Reachability does not prove every function is necessary, but it provides no basis for claiming large dead modules can simply be deleted.

## What should remain

- **Contract and report-kit mirrors.** Their duplication is required by repository ownership and offline distribution. Doctor verifies identity. Count savings only after an explicitly designed distribution change.
- **Independent runtime environments.** Compile common source into a tool bundle where appropriate; do not make MiDojo import the installed consumer or make orch depend on consumer internals.
- **Historical run readers and frozen records.** Existing runs, `runs/legacy/`, receipt compatibility, and provenance are not cleanup targets. No saved records were modified during this review.
- **Detailed findings and correction opportunities.** A fail-fast-only rewrite would reduce code by removing user-visible behavior. S2 preserves both APIs through one rules implementation.
- **Different adapter semantics.** Native translation, turn attribution, and sink delivery remain local even when envelope decoding is shared.
- **Semantic tests.** Parameterization and shared fixtures can reduce test boilerplate, but no test-LOC savings are included here. Do not remove coverage to meet a deletion target.

## Recommended implementation order

1. Fix N1–N3 with reproductions at the launcher/orchestrator/report boundaries. Preserve the seven completed fixes.
2. Implement S1 and S2 separately. They remove the largest repeated semantic implementations; run generated-bundle import tests and shared binding conformance respectively.
3. Delete the redundant prompt cache (S7), then unify the process runner (S5). These reduce alternate state/execution paths without changing contracts.
4. Consolidate boundary decoding and CLI mechanics (S3–S4), followed by the small producer collectors/recorders (S6–S8). Keep each patch independently reviewable.
5. Complete explicit normalization and pure repair decisions (D1/D4). Track fewer mutation sites and clearer result values as success measures, even where net LOC is modest.
6. Run the receipt-parity experiment before D3, and preserve standalone behavior before D5. Decide direct Python API compatibility before deleting the conditional model types.

For each deletion patch, report production additions/deletions separately from test changes and moved lines. The acceptance criterion is fewer maintained rule/state paths with identical required behavior. A file split or a helper extraction with no deleted interpretation should not be reported as LOC elimination.

## Verification and limits

| Area | Offline verification |
| --- | --- |
| Orch configuration/reuse/bindings | **113 passed:** `test_selected_configuration.py`, `test_reuse_target.py`, `qualification/test_binding_cases.py`, `qualification/test_runtime_bindings.py`. The first sandboxed run had two local-socket permission failures; the permitted rerun passed. |
| Consumer dispatch/slots/type handling/conformance | **110 passed:** `test_authoring_dispatch_boundary.py`, `test_authoring_transport_retry.py`, `test_stimulus_slot_conformance.py`, `test_prerequisite_binding_type.py`, `test_binding_cases.py`. |
| Producer fixes and structural behavior | **235 passed:** 78 covering deduplication, redaction/discovery, loss-presence repair, and missing-chain correction; another 157 covering manifest stage keys, shape presentation, production wiring, mechanism grounding, targeted repair, and draft boundaries. |
| Independent conformance check | **31 passed** in orch's binding-case test file; this overlaps the 113-test run and is not an additional unique test count. |
| New defects | Offline fresh-launcher admission interception; malformed-source-kind plan through actual authoring orchestration; scripted 429/plan/artifact run through report loading. |
| Contract/environment doctor | All configured mirrors and gold guard passed. Existing warnings remain: absent MiDojo runtime and 18 abandoned stage records. No records changed. |

No private model, external provider, or live target was contacted. Full repository suites and lint gates were not rerun for this documentation-only review. MiDojo runtime behavior was inspected at source/fixture level; the missing local runtime prevents claiming an actual MiDojo execution check. Follow each owning repository's gates when implementing a recommendation.

This follow-up adds only this document. The earlier report, unrelated checkout changes, untracked files, and consumer `.codex/` were left untouched.
