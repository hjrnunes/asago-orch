# Decomplection Analysis: consumer semantic design and execution

## Overview

The adaptive consumer combines English interpretation, target-specific setup selection, message validation, detector selection and fidelity certification in a roughly 5,900-line authoring module. Shared main is a much smaller LLM artifact generator. Start from shared main, preserve the external extraction fix, and selectively extract execution/evidence mechanics without importing the abandoned semantic interpreter.

## Source reconciliation

| Reference | Inspected revision | Action |
| --- | --- | --- |
| Shared upstream main | `336bd2a04dd4d34e13b77f7f7932f66bf428fd6e` | New consumer implementation base; local main now matches. |
| Owner fork main | `28e3e04cec2fa006a939d0ad011d02721b31db7b` | Fetched; behind shared main. Do not use as the design base. |
| Adaptive consumer | `1de1a87c751dc5c3a36b56b18c649898d7759c57` | Preserve branch and evidence; do not merge its full change set. |
| Producer integration base | `e3217d90c535a419944b2918256f985c133bb61a` | Keep semantic STPA generation; change only required handoff/runtime integration and active obsolete imports. |

Upstream PR #5 (`f7a4b8c`, merged by `336bd2a`) changes `extract.py` and `tests/test_extract.py`: `behavior_spec` may be a string or a dict with authoritative `gherkin_text`. The adaptive branch did not change those files. Preserve this behavior and its tests.

## Complection map

### Semantic interpretation is coupled to execution policy

- **Dimensions:** What × How × Why.
- **Location:** adaptive `src/asago_artifact_generator/design/authoring.py`, including `_interpret_criterion_shape`, `_criterion_assessment`, `_select_test_record`, `_author_stimulus`, `_derive_detector`, `_assess_fidelity`.
- **The braid:** regex recognition selects a gold-shaped test pattern, which chooses records and detector templates before the LLM writes a message. The same logic then certifies the message's meaning.
- **Impact:** each new English construction needs more code; false interpretation can survive precise structural checks.
- **Decomplection:** LLM authors the complete experiment and executable detector; code checks exact data, schemas, files, limits and execution. Semantic review is explicitly attributed rather than hidden behind a deterministic `fidelity=true`.

### Small helpers import historical contract machinery

- **Dimensions:** Who × Who × How.
- **Location:** adaptive `models/__init__.py`, `handoff/reader.py`, `output.py`, `garak/__init__.py`, `design/compile.py`.
- **The braid:** importing a hash helper initializes execution models; importing an atomic writer pulls bound execution types; importing the design compiler pulls legacy Garak planning.
- **Impact:** apparently small ports carry thousands of unrelated lines and old compatibility obligations.
- **Decomplection:** copy only necessary small helpers into lightweight modules with their direct tests. Do not transplant directories and then hide them behind adapters.

### Evidence collection is coupled to one detector's assumptions

- **Dimensions:** What × How × Why.
- **Location:** producer `scripts/qualification/garak_case_runner.py`.
- **The braid:** it extracts only the last new assistant message and can turn any tool error into global execution failure before considering relevance; ledger interpretation is target-specific.
- **Impact:** a generated detector cannot inspect evidence that the adapter discards, and unrelated errors can prevent a valid result.
- **Decomplection:** collect complete available raw evidence first; let the generated detector evaluate the scenario. Missing trace coverage is explicit. An error returned by one tool is not automatically a transport failure or a safe result.

## Architecture view

Producer semantic scenario → offline consumer LLM plan + artifact/code author → local mechanical/example checks → saved package. Separately: downstream setup/runtime binding → Garak transport → generated-code evaluation → evidence and attributed verdict. The consumer contacts neither the target nor its setup tools; its only required live service is the authoring model.

The producer retains narrative/tree/Gherkin and semantic metadata. Gold task selection belongs to the development harness, not to production runtime conditionals. Semantic relationships are not inferred from argument names by infrastructure code.

## Decomplection plan

| Action | Files or responsibility | Treatment in clean branch |
| --- | --- | --- |
| Keep | Shared-main extraction, provider configuration, basic CLI/package/IO, CI | Preserve coauthor changes and existing tests; extend through a small new path. |
| Replace | Main generation prompt and schema for the new execution path | Main currently generates transcript plus natural-language rubric and asks for fabricated assistant/tool history. Do not inherit that behavior into user-only live tests. Keep unrelated shared behavior isolated until a separate agreed cutover. |
| Extract selectively | Raw prompt/response/usage evidence, hashing, atomic writes | Small helpers only. No transformation-ledger framework or model package dependency solely to reuse IO. |
| Extract selectively | Semantic handoff schema/digest/lineage verification | Structural checks only. Drop reader prose bans and exact sentence blacklists. Producer owns any necessary normative handoff-kit change. |
| Replace entirely | Adaptive `design/authoring.py`, `design/records.py`, `design/compile.py`, `design/predispatch.py` | No import into new code. Use offline LLM-authored test/code and a small manifest; live prerequisite checks belong downstream. |
| Leave out | Adaptive `bundle/`, `planning/`, bulk `models/`, legacy top-level authoring/trace and added Garak planning modules | They do not exist on shared main; no migration or compatibility project is needed. |
| Leave out | Projection-v2/v3, bundle-v1/v2 kits and historical fixture matrices | Historical branch can replay them. The new consumer does not accept producer-designed executable projections. Isolate a narrow input adapter if a profile file is useful. |
| Replace tests | Linguistic equivalence/shape/polarity suites and abandoned design-template tests | Keep a small set of factual wrong-record/unsafe-vs-safe/missing-evidence traces. Do not port the English-parser challenge campaign. |
| Keep selectively | Stack lifecycle fixes and current-identity cleanup | Extract into downstream tooling, not the consumer generation path; do not copy audit/mission orchestration infrastructure merely for cleanup. |
| Replace adapter | Final-message-only extraction and fixed-oracle evaluation in qualification runner | Downstream only: preserve raw multi-message/tool-result data and run generated detector code; consume a frozen package without re-authoring. |
| Retire documentation | Adaptive claims that LLMs write text slots only, functional tests cannot execute, or code admits fixed scenario shapes | Do not copy as normative instructions. Preserve historical dated reports on the old branch. |
| Narrow producer cleanup | Normal runner imports of old consumer design APIs and duplicated semantic selection | Replace on the active integration path. Remove now-unreferenced integration functions/tests where dependency checks are clear; no STPA algorithm rewrite or wholesale diagnostic deletion. |

Fresh-base cleanup is intentional deletion by omission. Do not merge 60,000 lines merely to remove them. Do not delete old evidence to reduce the diff. Shared-main legacy functionality is another contributor's surface: preserve it initially, document which new command/path is primary, and propose its removal separately after the new path works.

## Coordination

Fetch `upstream/main` at start and before final integration; record the revision used. Incorporate small shared changes early; stop only for a real contradictory interface decision, not routine conflicts. Never rewrite shared history or force-push. Prepare small reviewable commits/PR text for the new consumer path and its runtime adapter. Do not send messages or publish PRs without owner authorization.

Keep production scenario extraction free of gold-ID branches. Prefer the existing `behavior_spec_text` extraction and respect authoritative Gherkin. Do not replace `extract.py` wholesale or change its public return shape casually. Record any needed producer-owned handoff schema change in both repositories, with one version change only if necessary.
