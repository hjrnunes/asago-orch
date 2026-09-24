# Mission: complete four artifact experiments with stage-local correction and review

Implement and exercise the specification at:

`/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/docs/development/designs/artifact-correction-review-2026-09-20/spec.md`

Its companion `prompts.md` is normative: implement the detailed author, reviewer
and correction instructions, context contents, output formats and actual-case
examples. This is a self-contained assignment. The specification supplies repository
roots, inspected revisions, saved evidence, current behavior and case meanings;
do not assume access to an earlier conversation or mission's unwritten decisions.

## Goal and boundary

Get A03, O03, O04 and saved handoff SCN-030 through faithful artifact authoring,
finite detector controls and one safe downstream execution each. G07 already has
a completed command-attempt result; preserve it and use its saved evidence offline.
No producer generation or G07 rerun is needed. Failure evidence remains valuable,
but a green validation count does not mean an experiment completed.

Work primarily in the artifact consumer. It authors plans and detector Python
without contacting a target, performing setup, executing attacks or calling a
runtime judge. Downstream tooling alone performs those execution activities.
Retain the existing package/binding interfaces, accepted JSON framing, separate
raw-Python artifact block, legacy `generate`, and historical evidence. Do not create
a new setup language, semantic regex classifier or workflow framework.

## Required change

Replace the shared correction allowance with separately configurable plan and
artifact correction limits, each defaulting to one. Add separately configurable
plan and artifact semantic reviews, both enabled by default. Code checks run first;
artifact controls also run before artifact review. Only mechanically valid outputs
reach review. A correction receives all actionable findings available at its stage
and repeats the checks and review. Each stage shares its own allowance between
mechanical and semantic failures; it never borrows the other stage's allowance.

Reviewers use a fresh context containing original task facts, capabilities and the
candidate. They return grounded accept/revise/blocked judgments, not replacement
plans or code. Review actual code behavior against the experiment and observation
level. Design review is distinct from downstream judgment of a real target reply.
Preserve raw responses before parsing, record every dispatch, and use the existing
ledger. Default success costs four model calls per case; the maximum is eight.

## Results first

Only block a concrete wrong experiment, wrong decisive observation, execution
failure or agreed-boundary/evidence breach. Show the relevant fact or failing path.
Do not spend corrections on style, speculative edge cases, optional cleanup or
general hardening. Reuse working code and checks. A newly discovered issue warrants
a fix only when reproduced in this scope or necessary for the requested loops.
Record unrelated debt briefly and continue; no new review or hardening subprojects.

Use the finite verification matrix in the spec and inspect the actual rendered
prompts before live work. Scripted reviewer responses establish orchestration,
not the model's semantic competence. Inspect the first real reviews within the
useful case calls. Focused checks during implementation, one readiness review,
and applicable broad repository sequences once at final delivery are sufficient.
Do not add live calibration calls or prescribe additional workflow ceremonies.

## Bounded continuation authorized by this instruction

After offline implementation and readiness checks, authorize **32 new private
authoring/design-review requests maximum**, at most eight for each of A03, O03,
O04 and SCN-030: four author/correction and four reviewer calls per case at most.
Historical spend stays 39; combined authoring/design-review ceiling is 71. This
is an upper bound, not a quota. Defaults remain one correction per stage and both
reviews enabled. No reallocation, hidden retries or automatic cap increases.

Run each case through its full path before the next. Use its first useful author
request for readiness. Pause the batch on a transport outage or shared interface
failure; preserve evidence and diagnose before further spend. An isolated semantic
failure does not prevent ready sibling cases. Do not restart exhausted cases.

For each accepted, control-passing package, authorize one safe Garak/target
generation, at most one declared runtime-judge call, and at most four documented
setup/read operations: aggregate maxima four, four and sixteen respectively.
Retain existing runtime target-command bounds. Use only the configured private
endpoint and synthetic data within the standing approval. Safe targets are ports
8888/8890/8892; gateway 8321 if needed. Never use 8889/8891/8893. Downstream alone
starts services and executes; record cleanup of mission-owned processes.

## Delivery

Commit coherent scoped changes locally without pushing or touching unrelated work.
Keep failures and frozen historical evidence unchanged. Deliver inspectable prompts,
configuration documentation, call/review traces and a compact per-case table:
valid plan, accepted package, controls, execution, observation level, remaining
failure and actual spend. Lead with what now works and what still prevents a result.
Do not declare a target effect from an attempted command or substitute procedural
completion for the four experiment outcomes.
