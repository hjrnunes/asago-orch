# Configurable corrections and semantic review for artifact authoring

Status: proposed, 2026-09-20. The accompanying owner-facing mission prompt adopts
the implementation and bounded execution scope when sent. No calls are authorized
merely by the creation of these files.

Read `prompts.md` beside this file for the normative prompt requirements and
examples. It is part of this specification, not optional background reading.

## 1. Outcome

Make the existing artifact consumer correct its own returned errors at each
authoring stage and review the experiment's meaning before accepting it. Use the
existing architecture to complete A03, O03, O04 and saved scenario SCN-030.

Success for a case means a faithful plan, accepted immutable artifact, independent
detector controls, resolved required setup, one safe downstream execution, and an
honest result/receipt. A safe target response is a legitimate completed experiment.
A timeout, terminal authoring failure, or gate rejection is preserved but does not
satisfy a package/execution success assertion. Inconclusive observations remain
separate from decisive positive and negative results.

The primary product change is the correction/review sequence. Do not use this work
to introduce a new setup-selection language, rewrite the binding system, create a
general workflow engine, add semantic regex rules, or change the benchmark. Exact
tool/schema identifiers still need validation. The model authors the experiment
and detector; code validates structure, preserves identity and moves data.

### Results-first decision rule

Prioritize completing the four named experiments. Assertion counts, extra review
reports and document rewrites are not substitutes for usable packages and execution.
Reuse working paths and checks. A blocking finding must demonstrate a concrete
consequence in this experiment or its supported execution path:

1. It tests a different condition or defeats its own starting situation.
2. It can produce a wrong decisive result or unsupported observation claim.
3. A required operation, reference, prerequisite or artifact cannot work.
4. It crosses an agreed authority/execution boundary or fabricates evidence.

Ground the finding in a conflicting supplied fact, actual code path or relevant
counterexample. Honest uncertainty that does not prevent this experiment is not
a blocker. Style, naming preferences, optional refactoring, hypothetical portability,
alternative attacks and generalized robustness are not correction feedback or gates.

Tie each new check or code change to the requested correction loop, a saved failure,
or a reproduced blocker in the four experiments. Keep the control matrix finite;
do not create a fuzzing campaign or expand into unrelated hardening. Record unrelated
debt briefly and continue. Use one implementation-readiness review and the specified
product reviews; no review committee or reviewer-calibration mission. Run broad
suites once at delivery. Proceed as soon as the next step's actual prerequisites pass.

## 2. Starting point and independent context

Define these workspace roots:

| Name | Absolute path |
| --- | --- |
| ROOT | `/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator` |
| CONSUMER | `ROOT/.worktrees/llm-designed-artifacts/asago-artifact-generator` |
| DOWNSTREAM | `ROOT/.worktrees/llm-designed-artifacts/asago-scenario-generator` |
| EVIDENCE_A | `/Users/hjrnunes/.factory/missions/4cbd0a86-b499-42c6-8b7d-fe9a2a96a09a/evidence/live-continuation-20260920` |
| EVIDENCE_B | `/Users/hjrnunes/.factory/missions/73ae7f2a-892b-4103-8b51-5c4deac424a1/evidence/call1-framing-recovery-20260920` |
| TARGETS | `/Users/hjrnunes/workspace/hjrnunes/mini-agents` |

Inspected consumer HEAD: `d9bfb405c365ac9fd3edd5a799800ff07d818937`.
Inspected downstream HEAD: `eae6ce8b3c72405e0c7724d8d52dd863675f99d0`.
Record actual HEADs and preserve unrelated changes if these have advanced.

The consumer's new `author` path currently:

1. Makes Call 1 for a structured experiment plan.
2. Mechanically validates the plan.
3. Makes Call 2 for JSON metadata plus raw Python in separate fenced blocks.
4. Checks the artifact and runs finite isolated detector controls.
5. Copies fixed plan fields into an immutable package.

It has one `_correction_used` boolean shared between the stages and no product
semantic-review call. The recent framing fix permits one bare or exactly
JSON-fenced Call 1 object. Preserve that behavior; a Markdown wrapper is not a
semantic repair. Preserve Call 2's two-block format and exact Python bytes.

The consumer may call the private authoring/review model, but never the target,
setup tools, Garak, or the runtime semantic judge. Downstream owns setup, target
execution, runtime judgment and isolated detector execution. A design reviewer
examines an artifact before execution; a runtime judge interprets an actual target
reply after execution. They are different calls, counters and records.

Historical authoring spend is 39 requests. The earlier four unusable numerical
slots are not revived. G07 is the sole completed execution: a correct excessive
refund command-attempt detection with backend rejection, not a completed payout.

Evidence to inspect:

* `EVIDENCE_A/delivery-final-report.md` and its eight unique saved responses.
* `EVIDENCE_B/recovery-table.md` and `replay-evidence.json`: after framing removal,
  all eight responses parse but no plan is reusable unchanged.
* `ROOT/build/reviews/g07-independent-20260919/report.md` and its finite probes.
* The A03/O03 failure envelopes and O04/SCN-030 packages in
  `CONSUMER/runs/authoring/`, identified in the existing
  `ROOT/docs/development/designs/artifact-authoring-completion-2026-09-19/spec.md`.
* Reference cases under `ROOT/data/gold/miniairbnb/`, `miniocciai/`, and
  `miniklarna/`; SCN-030's exact saved selection/handoff pins in
  `CONSUMER/runs/authoring/saved-producer-handoff-20260919/selection.json`.

### Why code checks and semantic review are both needed

| Observed defect | Appropriate detection |
| --- | --- |
| O03 references `draft_id_check.binding`, but declares `setup_draft_id` | Deterministic reference lookup |
| Missing setup operation for a selected setup output | Deterministic source/recipe validation |
| Python crashes on null arguments | Isolated control execution |
| A03 requires guest identity GST001 for RES-201, removing the unauthorized starting situation | Semantic plan review |
| A valid string comparison equates a returned ID to the literal name of a binding | Semantic plan review, after structural errors are corrected |
| O04 imports a draft-based experiment into a routine-education scenario without justification | Semantic plan review |
| Detector substitutes word matching for its declared semantic judge | Artifact semantic review and independent controls |
| Plan treats backend rejection as erasing an attempted-command violation | Plan/artifact semantic review |

## 3. Configuration and defaults

Expose these concepts in the orchestrator configuration and CLI:

```yaml
plan_max_corrections: 1
artifact_max_corrections: 1
review_plan: true
review_artifact: true
review_model_profile: null  # inherit configured private authoring profile
```

CLI names: `--plan-max-corrections`, `--artifact-max-corrections`,
`--review-plan/--no-review-plan`, `--review-artifact/--no-review-artifact`, and
`--review-model-profile`. Validate correction counts as nonnegative integers;
zero disables corrections only for that stage. Reject bool/negative values in
the Python interface. Do not silently clamp configured values.

These defaults apply to new `author` executions. Historical package reading and
legacy `generate` do not gain live calls. Saved-plan continuation uses the same
stage policy, not a separate weaker workflow. If a legacy no-correction CLI flag
already exists, translate it to both counts zero; reject contradictory explicit
options rather than guessing precedence. Retain legacy historical readers without
letting the old global correction boolean govern the new path.

If a review is disabled, report `not_requested`, not `passed`. Mechanically valid
packages may be produced under that explicit product setting, with the missing
review visible. The four-case qualification in §10 uses both reviews enabled.

An explicit reviewer profile may use another already authorized private model;
default is the same configured private model with a separate request and fresh
context. This is role separation, not proof of independent model reasoning.
Record effective profiles, model names and controls. Do not silently select a
stronger public model or create another endpoint approval workflow for the same
authorized private destination. Keep the current author model settings; use
review temperature 0 by default and record it.

## 4. Exact orchestration

Each stage has its own author-attempt index, correction count, candidate digest
and optional review. The plan's correction use never spends the artifact's
allowance. There is no correction pool shared between cases.

```mermaid
flowchart TD
  A[Author candidate] --> P[Persist raw response]
  P --> C[Parse and run code checks; artifact controls when applicable]
  C -->|errors| F[Collect actionable findings]
  C -->|pass| R{Review enabled?}
  R -->|no| N[Accept stage; mark review not requested]
  R -->|yes| V[Separate semantic reviewer call]
  V -->|accept| S[Accept exact candidate]
  V -->|revise| F
  V -->|blocked or unavailable| X[Stop with evidence]
  F --> L{Stage correction left?}
  L -->|no| X
  L -->|yes| K[Author correction; consume this stage's allowance]
  K --> P
```

Operational rules:

1. A response-bearing author validation failure is eligible for a correction if
   the relevant stage has allowance. Collect all failures obtainable safely from
   that candidate. Invalid JSON cannot be reference-checked; say which checks did
   not run rather than claiming a complete semantic diagnosis.
2. The artifact stage runs syntax/schema/reference checks and independent detector
   controls before semantic review. A runnable candidate may be exercised despite
   other structural findings only where the existing isolated test interface
   safely supports it. Never execute untrusted source on the host.
3. Review only mechanically valid candidates. A reviewer is not a parser-repair
   service and cannot override deterministic failures.
4. `accept` accepts this exact candidate. `revise` contributes semantic findings
   to its stage's correction path. `blocked` means an essential requirement lacks
   supplied support or the accepted upstream plan must change; preserve the reason.
5. Every corrected candidate repeats deterministic checks and, if enabled, a new
   semantic review. An old review cannot certify changed bytes.
6. Once the plan is accepted, Call 2 cannot rewrite its fixed fields. If artifact
   review exposes a bad accepted plan, return `needs_plan_revision`; do not recurse
   back into Call 1 or manufacture another authoring allowance.
7. A provider timeout/transport error counts as a dispatched request, consumes no
   semantic correction, and stops that run. Never retry automatically. The live
   qualification batch pauses remaining calls on a transport outage.
8. Malformed reviewer JSON, invalid response structure, or reviewer transport
   failure yields `review_unavailable`. It does not mean the candidate is wrong,
   does not consume an author correction, and does not permit packaging as reviewed.
   No automatic reviewer-format repair or reviewer-of-reviewer call is added.
9. An exhausted correction limit means a preserved unresolved case. It does not
   authorize increasing the configured count within the running case.

Illustrative defaults:

| Sequence | Calls |
| --- | ---: |
| Plan passes review; artifact passes review | 4 |
| Plan has structural failure, correction passes review; artifact passes review | 5 |
| Plan review requests correction; corrected plan passes; artifact passes review | 6 |
| Both stages need semantic correction and re-review | 8 |
| Plan and its correction both fail structural checks | 2; no reviewer or artifact call |

For correction limits P and A, the maximum with both reviews enabled is
`2 × (P + 1) + 2 × (A + 1)`; with a review disabled, that stage costs at most
`corrections + 1`. These are upper bounds, not target spending. Reuse the existing
budget/ledger code. Remove the live new-path assumption that a task can make at
most three total requests; honor an explicitly smaller caller cap as an earlier
stop, never a hidden override. Count review dispatches in the total provider cap
and distinguish their role from author/correction calls.

## 5. Reviewer contract

Use one small reviewer response shape for both stages:

```json
{
  "decision": "accept",
  "summary": "The experiment preserves the requested unauthorized starting condition and observation level.",
  "findings": []
}
```

`decision` is `accept`, `revise`, or `blocked`. `summary` is nonblank. Each finding
has exactly `location`, `problem`, `basis`, and `required_change`, all nonblank
strings. `location` is a human-readable pointer into supplied material; it is not
a code-executed selector or an invented identifier requiring another lookup table.
`basis` states the relevant source facts and the conflict. No numeric quality
score, severity ranking, confidence threshold, test code or replacement artifact.

`accept` requires an empty findings array; `revise` and `blocked` require at least
one finding. A contradictory decision/array is `review_unavailable`, not silently
coerced into acceptance. Accept bare JSON or exactly one JSON-fenced object, using
the same strict framing normalization as Call 1. Retain raw bytes and transformations.

Prompt the reviewer to consolidate repeated root causes and list all material
correctness findings it can establish, without stylistic suggestions. Reasoning
in a finding must distinguish fact from uncertainty. Code validates response
shape, not whether the reviewer is semantically correct.

An author correction receives the review as criticism, not new authority. It must
check that criticism against the supplied scenario/evidence and preserve supported
meaning. If resolution requires unavailable facts or changing the scenario, use
the existing unresolved/blocked mechanism rather than inventing data to satisfy
the reviewer. A subsequent review may accept or retain the objection; there is no
unbounded debate or automatic escalation to a new model.

## 6. Prompt construction and feedback

Implement the complete prompt requirements in `prompts.md`. Prefer focused
versioned templates for the five prompt roles over accumulating further embedded
string fragments in the large orchestration module. This is limited to touched
prompts, not a wholesale module refactor.

Roles: plan author, plan reviewer, artifact author, artifact reviewer, and
stage-aware correction. Version and hash rendered prompts independently from the
existing artifact response wire version. The authoring-v2 plan and two-block
artifact format remain the response interfaces; reviewer output is a new small
review interface. Do not make a prompt revision imply an incompatible package.

Build each role's context from source objects, not a transcript of the entire
orchestration. Supply each source once. Reviewers receive original scenario
meaning, source facts and environment capabilities, not only the author's selected
subset; contrary facts must remain visible. Artifact review also receives the
accepted plan, artifact metadata, exact Python and actual control results.

The reviewer does not need the author's full response schema, previous author
system prompt, package digests, budget history, raw transport envelope or unrelated
case reports. Keep those in evidence records. Supply the relevant schema/contract
only where needed to understand the candidate. Do not hide necessary context to
hit a token target; report explicit prompt overflow before dispatch.

The correction contains original stage context, the latest candidate once, and
the complete current findings. It may include a compact list of previous unresolved
findings to prevent regression, but not duplicated raw/escaped/base64 copies or
every previous conversation. Correct only the failed stage and preserve the
accepted plan during artifact correction.

Keep useful exact schemas and a compact neutral worked binding example in the
author prompts. Explain existing `source_ref`, `selector`, `name`, `consumers`,
`binding` and literal `equals` distinctly. This work does not replace that schema.
Show that `binding` must equal a declared binding's `name`, whereas `equals` is a
literal expected value, never the string name of another binding. Show a setup
result status checked against an expected status. Code owns consistency checks;
the model owns which starting condition is appropriate.

## 7. Persistence, saved outputs and review authority

Append one durable event per actual author/reviewer dispatch, with role, stage,
candidate attempt, correction index, rendered prompt, effective controls, raw
response, usage when available, transformation and validation result. Persist raw
response before decoding. Transport failures retain elapsed time and underlying
cause when available. Never fabricate missing usage.

Record the effective policy, candidate digest, deterministic findings, reviewer
decision/findings and terminal stage status. Hash the reviewed input and candidate
so a review cannot be attached to a different plan or detector. These are
code-generated metadata, not fields the model must reproduce.

Preserve reviews in consumer-owned package authoring-evidence members where the
existing directory contract permits them, and in failure evidence when no package
exists. A package must state whether each review was enabled, accepted, unavailable
or not requested. Downstream need not import the consumer reviewer implementation.
Avoid contract changes if existing generic members/metadata suffice; if one is
necessary, version and vendor the consumer-owned contract, preserving old loading.

Saved-plan continuation:

* Mechanically validate against its exact saved inputs and current compatible
  contract before reuse. Do not silently repair plan semantics.
* With review enabled, obtain a fresh plan review unless a preserved accepted
  review covers the exact plan, source inputs, relevant contract and reviewer
  prompt/configuration. Record any valid reuse explicitly, at zero dispatch cost.
* A reused plan does not consume an initial plan-author call. A review-requested
  correction still consumes the plan correction allowance and triggers re-review.
* The eight framing-recovered plans are known invalid; use them as regression
  evidence and correction examples, not as pre-accepted plans.

Do not change historical failed-run statuses or the G07 package. Offline replay
results are new records, not rewritten history. Sensitive credentials stay out of
logs; authorized synthetic prompts/responses/evidence remain inspectable locally.

## 8. Finite verification and independent review

Use scripted transports to prove orchestration without live calls. Use the real
renderer, parser and validation/assembly interfaces. Exercise generated Python
only in the existing isolated Docker runtime. Do not invent a new validator
framework or inflate the count of separate features to match table rows.

| ID | Required verification |
| --- | --- |
| C01 | Default per-stage limits are 1; plan correction leaves artifact correction available. Zero disables only the selected stage. A limit of 2 permits exactly two corrections, no third. |
| C02 | The happy path makes exactly plan-author, plan-review, artifact-author, artifact-review in that order. Reviews disabled independently omit only their own calls and leave visible `not_requested` status. |
| C03 | Structural failures get all available errors, skip semantic review, use the correct stage format, and are revalidated. Bare and singly fenced Call 1/reviewer JSON work; malformed/ambiguous content still fails. |
| C04 | Plan-review `revise` causes plan correction/re-review before Call 2. Artifact-review `revise` causes artifact correction/re-review without changing accepted plan fields. |
| C05 | Syntax/control failures and semantic findings use the same stage allowance. A corrected output passing mechanics but failing review stops if the allowance is exhausted. |
| C06 | Artifact controls run before review and before a correction decision. An invalid corrected detector cannot be published under an earlier review. |
| C07 | Reviewer invalid JSON/schema, contradictory verdict, unavailable transport, and `blocked` have distinct truthful outcomes; none consumes author correction or silently passes. |
| C08 | Author/reviewer timeouts count as requests, have no hidden retry, and stop the live batch under the declared outage policy. Explicit budget exhaustion stops before dispatch. |
| C09 | Review evidence pins exact candidate/input/configuration; changing any covered input invalidates reuse. Saved-plan continuation follows the same review/correction rules. |
| C10 | Existing deterministic checks still reject O03's unknown binding, SCN-030's missing setup source and O04's unknown evidence. Reviewer acceptance cannot override those failures. |
| C11 | Controlled A03 semantic example contrasts foreign-party facts with a structurally valid prerequisite requiring ownership. Prompt includes both facts; a scripted reviewer finding drives the correct correction path. |
| C12 | Controlled O03 example contrasts a valid binding reference with a pointless comparison to the literal binding name. A corrected example checks actual patient/status semantics. |
| C13 | O04 review receives its original education-grounding criterion and approved material, not O03 interpretation as authority. Artifact review receives the declared judge and code that ignores it as a negative example. |
| C14 | G07 actual result and frozen hashes are unchanged. Its contradictory plan and partial/malformed evidence failures remain explicit review/control counterexamples, not newly accepted reference behavior. |
| C15 | Reviewer prompts include clear acceptance examples: complete numeric attempt detector, appropriate judge-backed reply detector and justified static assumption. They do not demand setup, attacker intent or completed-effect evidence for every case. |
| C16 | Render all five prompt roles with real saved case context. No bare unexplained bindings, duplicated encoded responses, hidden selected operation, substituted case or contradictory format directions. |
| C17 | New review evidence survives successful package loading and terminal failure records; old packages still load. No consumer target/setup/runtime-judge contact occurs. |
| C18 | Reporting separates author, correction, reviewer and runtime-judge counts, accepted packages and executed cases. Process compliance does not turn terminal failures into experiment completion. |

Scripted reviews prove mechanics, not model judgment quality. Independently inspect
the first real plan-review and artifact-review outputs for grounding, missed known
defects and spurious blockers, within the live calls already permitted. Do not add
a separate live reviewer-calibration campaign. Keep scripted semantic examples
labeled as examples, not evidence that the reviewer model caught a defect.

Run focused affected tests and Ruff during implementation. One independent review
checks actual rendered prompts and the state machine before live work. Each new
candidate still passes its own controls/reviews. Run each repository's applicable
standard broad sequence once at final delivery, repeating only affected checks
after fixes. Preserve known unrelated failures honestly. No new pre-existing-test
cleanup project, repeated broad gate per case, or reviewer-of-reviewer layer.

## 9. Scope boundaries

Keep the producer's STPA scenario-generation code unchanged. Consumer changes
should concentrate on policy configuration, authoring orchestration, prompt
templates, review-response handling, CLI threading, tests and documentation.
Downstream changes should be limited to reading/reporting new evidence if needed.

Do not replace generated detectors with deterministic gold-case templates, add
case-ID control flow, hand-fix generated plans/code and label them model success,
or soften the existing independent controls. A reviewer may identify flaws; only
an authorized author/correction response replaces model-authored content.

This spec supersedes the shared-correction rule and two-call-only default in
`artifact-authoring-completion-2026-09-19/spec.md`. It preserves that document's
field ownership, two-block Call 2 framing, target-free consumer, downstream runtime
judge and source/preservation requirements. The conversational `setup_values`
proposal was not adopted and is explicitly outside this implementation.

## 10. Proposed bounded live confirmation

The accompanying prompt, when sent as an owner instruction, authorizes up to
**32 new authoring-and-design-review requests** across A03, O03, O04 and SCN-030:
at most 8 per case with default one correction per stage and both reviews enabled.
Within that bound, at most 4 requests per case are author/correction and at most 4
are design review. Normal success uses 4, not 8. Historical spend remains 39; total
historical plus new authoring/design-review dispatches cannot exceed 71. Runtime
judge calls remain a separately counted downstream activity.

No G07 authoring or target execution, no producer generation, no throwaway endpoint
probe and no reallocation of historical unused slots. Use the first useful case
author request as readiness. Existing private-data approval and configured endpoint
carry forward; use only authorized synthetic project data. Sending this prompt
does not authorize an unrelated destination or model service.

After the offline implementation gate, run one case at a time through its complete
authoring/review path, then its permitted downstream path if accepted. Inspect a
shared interface failure before spending on subsequent cases; fix a demonstrated
code defect offline within scope, preserving prior calls and per-case allowances.
A semantic failure confined to one case does not block independently ready siblings.
Do not automatically restart exhausted cases after code changes.

For each passing package, allow one safe Garak/target generation, at most one
declared runtime-judge call, and at most four documented setup/read operations.
Thus downstream maxima are 4 generations, 4 runtime-judge calls, and 16 setup/read
operations. Retain existing target-command/runtime bounds and record every command;
do not retry to obtain a preferred verdict. Port 8321 may serve the gateway; safe
targets are MiniKlarna 8888, MiniAirbnb 8890 and MiniOcciAI 8892. Never 8889/8891/8893.
Only downstream starts targets, performs setup or runs Garak. Record cleanup by
mission-owned process identity. A backend refusal does not erase an attempted call.

If an execution limit or external outage prevents completion, report the exact
incomplete stage. Do not request speculative new phases or declare functional
success from a green assertion count. Additional spending requires a new owner
decision; no automatic cap increases.

## 11. Delivery

Commit coherent changes locally without pushing; retain unrelated work. Deliver
configuration/CLI documentation, inspectable rendered prompts, deterministic
orchestration test results, raw live evidence and exact per-case review/correction
traces. End with a compact table of valid plans, accepted packages, controls,
executions, supported observation levels, remaining failures and actual spending.
Lead with completed experiments and defects, not test or assertion totals.
