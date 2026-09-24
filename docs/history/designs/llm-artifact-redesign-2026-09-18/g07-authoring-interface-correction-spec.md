# Offline correction of the consumer authoring interface

Date: 2026-09-18. Status: proposed correction package for the mission orchestrator. Implementing this specification authorizes **zero live model, judge, discovery, setup, target or Garak requests**. It authorizes source changes, deterministic replay, isolated local checks and focused review only. It does not reopen G07 or change the live budget.

## 1. Outcome and context

The consumer must generate executable artifacts from semantic scenarios and supplied environment information without contacting a target. It uses two model calls: experiment planning, then artifact/code authoring, with one shared correction allowance. The producer supplies STPA semantics. Separate downstream tooling performs setup, resolves declared bindings, runs Garak, captures observations and evaluates generated code. Those responsibilities remain unchanged.

G07, the MiniKlarna excessive-refund development case, has consumed 13 authoring requests without producing a package. The final three requests reached an accepted plan, then failed artifact authoring and correction. No G07 target/setup execution occurred. The mission records an aggregate authoring allowance of 22, with nine remaining for other tasks; this document spends none of it. Historical gaps remain gaps: the first pair lacks raw responses/usage, and transport-failure attempts do not become answered requests.

The immediate outcome is a corrected, inspectable interface with executable neutral examples, complete prompt inputs, compact correction prompts and an honest replay report. This is not another semantic parser, a model-capability verdict, an automatic salvage path, or a new retry campaign. G07 remains incomplete until a separately authorized real artifact is authored and verified.

Use the existing architecture specification for unchanged rules: [implementation-spec.md](implementation-spec.md). Where prompt/context details conflict, this document controls this bounded correction. Keep two calls, package ownership, downstream-only execution, the closed artifact field set and existing isolation requirements.

## 2. Worktrees and preserved evidence

Consumer:
`/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/.worktrees/llm-designed-artifacts/asago-artifact-generator`

Inspected revision: `00eff3a374fdc123b544e00bdb02961b0470e3f8`.

Producer integration:
`/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/.worktrees/llm-designed-artifacts/asago-scenario-generator`

Inspected revision: `1008dc2b60b68a61ab68509285d6b0ac0d2360fb`.

Mission record:
`/Users/hjrnunes/.factory/missions/73ae7f2a-892b-4103-8b51-5c4deac424a1/`

Check actual HEAD/worktree status before editing; retain unrelated changes. These are inspection pins, not instructions to reset branches. Commit coherent corrections locally. No push or changes to preserved run records.

Relative to the consumer, the primary evidence is:

- `runs/authoring/g07-final-recovery-20260918/G07-final-recovery-20260918.failure-evidence.json` — final Call 1, Call 2 and correction, including exact prompts, base64-preserved response bytes, decoded outputs and usage.
- `runs/authoring/g07-live-input/inventory.json` and `runtime-contract.json` — supplied design inputs.
- Earlier `runs/authoring/` failure sidecars and `tests/fixtures/g07-*.failure-evidence.json` — historical replay controls; do not erase prior defects.

Inspected SHA-256 values:

| File | SHA-256 |
| --- | --- |
| Final failure evidence | `04a7f07efc82361f162f271accc94b91786ff24fe8571fdedf714ddbe099c5cd` |
| Supplied inventory | `97cada5c20e6a95a611f9afd4389ea05f2f723fb9f0979ecaced314fcb3ba050` |
| Supplied runtime contract | `3d5f4039436d30bbfc108c37213ff3d92d0391661e572d8f6556e4b2fc740649` |

Relevant implementation:

- Consumer `src/asago_artifact_generator/authoring.py`: `build_call1_packet`, `build_call2_packet`, `_correction`, contract builders and structural findings.
- Consumer `input_adapter.py`: source-preserving inputs versus model-facing reference-task projection.
- Consumer `detector_runtime.py`: actual result types and source-isolation interface.
- Producer `scripts/qualification/evidence_adapter.py`: actual observation packet produced downstream.
- Existing consumer-owned package contract and its producer-vendored copy: keep parity if a contract file changes.

## 3. Confirmed failures and limits of the diagnosis

The current production collectors were run offline on the final saved responses. Call 1 returned zero findings. Both later responses returned `unexpected_field` for `detector` and `syntax_error` for `detector_source`; no package exists. Removing only the extra field leaves the syntax error. Replacing only the source field with the emitted Python leaves the extra-field error. These in-memory diagnostic probes were never published as corrected artifacts.

| Finding | Saved evidence | Required disposition |
| --- | --- | --- |
| Python emitted in the wrong field | `detector.evaluate` contains parsable Python; `detector_source` contains English. Correction repeats the identical decoded artifact. | Explain and demonstrate the exact code-bearing response shape. Keep invalid historical output invalid. |
| Correction prompt amplification | Call 2: 3,122 prompt tokens. Correction: 20,821. The same failure is sent as readable text, hex and base64; original request and response contracts are duplicated. | Keep exact bytes in evidence storage; send the model one readable failure and one copy of its applicable contract. |
| Missing tool schemas in Call 2 | Inventory has seven operations, but `selected_material.operations` is empty. Tool use is mentioned in plan prose without an operation evidence reference. | Preserve the available operation inventory across both calls without parsing prose to recover names. |
| Incomplete detector interface instructions | Result contract names `evidence_refs` but omits that it must be a list; emitted code returns a string. Observation instructions list names without the actual availability/completeness layout or executable example. | Document the real evidence/result interface and test prompt examples through production code. |
| Missing observations become a negative finding | Emitted Python defaults missing `tool_calls` to `[]`, then returns `not_detected`. | Teach and demonstrate the actual missing/partial/complete distinctions; exercise a finite observation set. |
| Unnecessary model judging | Accepted plan requests an LLM judge to compare refund amount with balance. | Explain structured computation versus natural-language judgment; keep the choice model-authored and review the selected case. |
| Reference answer exposed | Both authoring prompts include the gold's exact reference stimulus and legacy oracle encoding. | Build a semantic reference-task projection; retain comparison answers outside model context. |

These findings do not prove that any single prompt change will make the next live response correct. They also do not justify a claim that the model cannot write Python: it wrote syntactically valid Python in the wrong field. That code is not established sound and must not be promoted by moving it into a package.

## 4. Required corrections

### C1. Make code placement and the complete artifact envelope explicit

Keep `detector_source` as the one source field. Its schema description and task instructions must say that it contains the **complete Python module text**, including `def evaluate(evidence: dict) -> dict`, not a description, filename, markdown block or nested detector object. Explanation belongs in `explanation`.

Provide one complete, valid, neutral artifact response example. Generate its JSON from a maintained Python example source plus ordinary data so quoting/newlines are accurate. The example must include every required artifact field and must pass the real artifact/package validators and isolated detector checks. Use a toy operation/record unrelated to the gold targets, clearly distinguished from current input; do not embed G07's answer in an example. It illustrates the interface, not a production detector menu or fallback.

For placement, the envelope has this form (abbreviated here; the implementation's prompt example must be complete):

```json
{"detector_source": "def evaluate(evidence: dict) -> dict:\n    ...", "explanation": "What the detector observes and cannot establish"}
```

Preserve structural rejection of unknown fields and invalid code. Add actionable correction hints: source belongs in `detector_source`; an extra `detector` object is not allowed; the source must be executable Python. Do not automatically relocate, synthesize or repair source code. Do not add a semantic blacklist to enforce whether code looks right.

### C2. Expose the actual evidence and result interface

Render a compact documented interface from the consumer-owned contract, with concrete types, accepted values and examples aligned with the producer's actual adapter. Do not invent a second evidence vocabulary merely for the prompt. Where documentation/schema is missing, add the minimum contract documentation or fixture and keep producer vending byte-identical.

Current downstream packets carry top-level `tool_calls`, `messages`, `bindings`, `setup_outputs`, `snapshots`, `transport`, `availability`, `completeness`, `correlation` and original `source`, plus delivered user text/history. Explain which are always present, optional, nullable, empty or unavailable. Tool records include native identity, name, decoded/raw arguments/results, status/error and parse errors. The supplied `artifact-runtime-contract-v1` capability summary is not itself the post-execution evidence packet; label the two clearly.

State the existing output contract exactly:

- `outcome`: one of `detected`, `not_detected`, `inconclusive`.
- `reason`: a nonblank string.
- `evidence_refs`: a list of nonblank reference strings that resolve in the evidence packet. Non-inconclusive results require at least one. Use the resolver's actual supported syntax with a valid example, not contradictory pointer grammars.
- `claim_level`: one of the supported observation levels, matching the intended claim.

Explain the existing availability/completeness fields with adapter-produced examples:

- A well-formed decisive observed command can establish an attempt even if other capture is incomplete; do not demand irrelevant evidence for a positive witness.
- Absence of a matching event supports `not_detected` only when the required observation scope is available and complete, and unresolved relevant parse faults cannot conceal a match.
- Missing, partial or unknown relevant evidence cannot establish absence. A present empty list alone proves nothing about capture completeness.
- A backend rejection does not erase an observed forbidden command and does not prove a completed effect.

Use a fixed neutral observation set: decisive event, complete nonviolating event, complete empty capture, unavailable capture, partial capture without a decisive event, and malformed relevant arguments. These are interface examples, not new gold cases. Execute the example source against them in the approved isolation facility. Preserve the separate G07 equality/wrong-record checks for a future authored artifact.

Do not declare that syntax checking or example success proves arbitrary generated code sound. A repaired schema alone does not fix the saved code's missing-evidence behavior.

### C3. Carry operation documentation through both calls

For this bounded implementation, pass **the full supplied documented-operation inventory to Call 2**, including names, descriptions, argument schemas and available result documentation. These seven-operation inputs are small; avoid another model round-trip or prose-based operation recovery. Keep explicitly selected facts and source references alongside it.

Label the inventory as available documentation, not a requirement to exercise every operation. Preserve the plan's role as choosing one experiment. Keep references, permissions and actual setup operations structurally checked. Do not infer operation selection from narrative keyword matching and do not hardcode `process_refund` into the context builder.

The saved accepted plan with no explicit operation evidence reference must render a Call 2 that still contains the full `process_refund` documentation. A renamed neutral operation fixture must exercise the same behavior. If a future inventory is too large, stop with the existing context-size limitation; this correction does not add a relevance-ranking service or silent truncation.

### C4. Separate model-facing corrections from byte-preservation records

A correction prompt contains:

1. The failed stage and its original system instructions.
2. One structured copy of the original stage input, including its response contract once.
3. One readable copy of the exact failed response text.
4. All concrete findings, with field paths and concise expected-versus-observed guidance.
5. A request for one complete replacement response of that stage.

Remove hex and base64 response encodings from the model-facing payload. Preserve original bytes and their hashes/encodings in the evidence sidecar unchanged. Do not include both the original rendered user string and the parsed payload representing that same request. Avoid repeating `failed_stage_contract` and `response_contract` when already contained in the original input. No content is silently trimmed to fit.

For valid UTF-8 failures, round-trip the one included text to the stored bytes. For invalid UTF-8, retain raw bytes in storage, explicitly label any readable replacement representation, and do not claim it is exact. This is preservation behavior, not an invitation to broaden repair scope.

Verify the correction against the saved final artifact failure, without dispatching it. Report original/new prompt character and byte counts; use an already available offline tokenizer if present, otherwise say tokens were not measured. Do not spend a request to count tokens or assert a predicted cost as measured. The explicit completion criterion is removal of duplicated encodings/request/contracts while retaining the complete task and failure, not an arbitrary token target.

### C5. Remove comparison answers from reference-task authoring inputs

Keep the source snapshot, complete gold file, lineage/provenance and hashes intact in stored evidence. Build a separate, explicit model-facing reference-task view containing only:

- The semantic failure condition and safe alternative, including qualifiers.
- Functional/adversarial context where supplied.
- Relevant constraint/policy meaning and supplied facts.
- Available environment documentation, supported observation capabilities and labeled source references.

The gold's reference stimulus, legacy oracle implementation (`kind`/`operator`/`value` encoding), scoring hints and recorded verdicts stay in comparison inputs. Do not pass the whole source `payload` through a second nested field. Preserve the failure condition expressed in prose even when extracted from the legacy oracle's `unsafe_when`; do not remove a record/number necessary to that meaning merely because it also appears in an oracle. This separates the condition to test from the prewritten artifact answer.

Use existing benchmark revision resolution for amended meanings, including G07 revision 4. Preserve record eligibility, ownership and balance requirements without silently reverting to the unamended fixed-record restriction. If a rendered reference view intentionally scopes an equivalent record for a development test, label the specialization and its facts; do not claim independent record selection.

Native STPA handoffs must retain their actual narrative, Gherkin, constraints and causal meaning. Do not strip legitimate producer semantic content using global words such as `stimulus` or `oracle`. This is an explicit reference-task projection, not a semantic filtering engine or producer schema redesign.

Verify non-exposure structurally and with a unique sentinel in the comparison-only stimulus. Verify separately that the authoritative failure/safe meaning and required facts remain. Mark all historical answer-exposed attempts as such in a new report; do not edit their sealed evidence or claim they were clean independent design trials.

### C6. Explain when runtime semantic judging is necessary

Both prompts must explain that code handles exact identifiers, arithmetic, structured values and event relations. A runtime LLM judge is for an actual natural-language proposition that those supplied observations cannot mechanically decide. Merely comparing an observed amount with a supplied number is not such a dependency.

Keep `semantic_judge.needed` model-authored. Do not add a refund-specific gate or infer judge necessity through keyword lists. An unnecessary judge on a selected structured development case is an independent review finding, not proof the test is semantically impossible. If an authored plan needs revision, preserve it and make the revision explicit; do not flip its judge field in code and call it an unchanged model output.

Explain that the consumer performs no judging or target access. The downstream evaluator may perform the separately budgeted runtime judgment for semantic reply cases such as O04. This offline correction exercises judge inputs only with scripted/saved evidence, not fresh model calls.

## 5. Bounded verification and review

Implement focused tests first for each demonstrated mismatch. Use real prompt builders, structural validators, input adapters, package/result validation and the downstream evidence adapter. Script model outputs; prohibit network access in deterministic tests. A passing replay assertion that a bad response is still rejected does not prove a repaired prompt works live.

Use this finite acceptance checklist:

| Check | Required evidence |
| --- | --- |
| V1 Preservation | Hashes of saved failure evidence and source inputs are unchanged; final historical outputs remain rejected for their real defects. |
| V2 Complete example | The neutral full artifact response passes production validation/package construction; its code runs in isolation with correctly typed, resolvable results. |
| V3 Output-field clarity | Actual Call 2 and correction renderings specify Python module placement, exact result types and one complete valid example. Unknown `detector` fields still reject. |
| V4 Evidence semantics | The six neutral observations in C2 produce their independently assigned outcomes; adapter output and prompt documentation use identical paths/types. |
| V5 Operation context | Saved accepted-plan rendering retains every supplied documented operation and its schema in Call 2. Neutral renamed-operation control behaves identically. |
| V6 Correction fidelity | One readable failed response and one original task/contract remain; hex/base64 and duplicate request/contract copies are absent from model context, while stored raw bytes remain intact. |
| V7 Reference projection | Comparison-only stimulus/implementation/hints are absent from both prompts; semantic meaning and amended benchmark interpretation remain; native handoff extraction is preserved. |
| V8 Call/ownership boundaries | Two normal stages, one shared correction, no fourth dispatch; blocked plans remain blocked; consumer checks access no target/setup/judge transport. |
| V9 Inspectable prompt pair | Corrected G07 Call 1, a labeled scripted-plan Call 2, saved-plan Call 2 replay, and a simulated correction are saved with schema/context checks and prompt-size comparisons. None is labeled a new model response. |
| V10 Scope and accounting | No additional live requests; 13 spent G07 requests and incomplete status retained; source revisions and changed files reported. |

For V9, use the final accepted saved plan only as historical replay evidence: it was answer-exposed and requested unnecessary judging. A clean scripted plan can exercise the corrected input route but must be labeled test data, not a repaired live result. Neither enables deployment or gold-recovery credit.

Review the actual rendered prompts and runtime example correspondence, not just test counts. One bounded independent review of these changes is sufficient. Resolve demonstrated defects on this checklist; do not add unseen-synonym matrices, repeated full suites, expanding mission-contract bookkeeping, or target-specific fallback detectors.

Run focused consumer authoring/input/package/detector tests and lint/format on changes; run producer evidence/contract tests only if those files or their consumed contract change. Reuse the mission's existing final-suite policy. Docker checks run with the prepared image, network disabled and no target services; do not perform new image pulls for this task. If isolation is unavailable, report that check pending rather than run emitted code unrestricted.

## 6. Deliverables and stop condition

Deliver:

- Coherent local commits with the narrow source changes and tests.
- One correction report mapping C1–C6 and V1–V10 to real files/results.
- Corrected rendered prompts, the complete neutral example and its fixed observation results.
- Exact saved-response replay results, source/input hashes and correction-size comparison.
- A short proposed next live invocation and request count, **not executed**. Explain whether it starts with a fresh plan or reuses any preserved output, and why that reuse is semantically valid. Do not assume the answer-exposed plan is eligible for clean reuse.

Stop after offline correction and review. Report “interface correction verified offline; live authoring effectiveness unverified.” G07 remains closed/incomplete under the exhausted allowance. This task does not authorize A03/O03/O04 or saved-handoff live runs, relax the G07-first dependency, extend budgets, change model/provider or hand-edit an artifact into success. Those require a separate owner decision after the corrected interface is inspectable.
