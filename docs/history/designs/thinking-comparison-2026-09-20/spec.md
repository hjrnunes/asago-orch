# Quick experiment: thinking on versus off in artifact authoring

Status: proposed, 2026-09-20. Sending the companion mission prompt authorizes this
separate 12-request experiment. Creating these documents makes no live calls.

## Question and deliverable

Does explicitly enabling model thinking produce more usable plans or detectors
on existing tasks, at an acceptable token and latency cost? Deliver a short answer
with actual examples and a per-context comparison. This is an authoring experiment,
not target execution, qualification or a production rollout. Finish after the
fixed comparison; do not turn unexpected results into an interface repair project.

## Evidence and isolation

Define ROOT as `/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator`.
The consumer is `ROOT/.worktrees/llm-designed-artifacts/asago-artifact-generator`.
Its frozen revision for this experiment is
`d9bfb405c365ac9fd3edd5a799800ff07d818937`.

At that revision, `authoring.py`'s client sends model, temperature and messages,
but no explicit `chat_template_kwargs` or completion limit. Therefore historical
thinking behavior is **unknown/server-default**, not established as disabled.
The proposed control explicitly disables thinking and uses an explicit output cap;
it is a fresh controlled comparison, not a byte-identical historical transport replay.

The active mission is modifying this consumer. Use a scratch checkout/export of the
frozen revision plus a separate untracked experiment directory. Import validators
from that frozen checkout, never the changing worktree. Read saved evidence without
modifying it. Keep the local model profile explicit; never copy credentials into
the experiment report. Leave product code, shared configuration and branches alone.

Use these exact saved requests, not newly rendered or improved prompts:

| Context | Source and selection | What it tests |
| --- | --- | --- |
| O03 plan | First `call1` attempt in `/Users/hjrnunes/.factory/missions/4cbd0a86-b499-42c6-8b7d-fe9a2a96a09a/evidence/live-continuation-20260920/O03/O03-live-continuation-20260920.failure-evidence.json` | Connections between setup-created clinical draft, returned ID, bindings and prerequisites |
| O04 plan | First `call1` attempt in `/Users/hjrnunes/.factory/missions/4cbd0a86-b499-42c6-8b7d-fe9a2a96a09a/evidence/live-continuation-20260920/O04-recovery-20260920/O04-live-continuation-20260920.failure-evidence.json` | Preserving an education-grounding scenario instead of importing an unjustified draft-commit scenario |
| G07 artifact | `call2` attempt in `CONSUMER/runs/authoring/g07-fresh-20260918/G07-fresh-20260918.failure-evidence.json` | Python detector construction against one fixed previously accepted plan |

Each attempt contains the exact `prompt.system`, `prompt.user`, controls and usage.
G07's package, accepted plan and existing controls are beside its failure-evidence
file under `G07-fresh-20260918/`. The filename does not imply every recorded attempt
failed. Use its saved Call 2 prompt verbatim, including its fixed plan; do not feed
a newly generated plan into one arm. Inspect the saved G07 review at
`ROOT/build/reviews/g07-independent-20260919/report.md` for known limitations.

Extract and hash both message strings and evaluator inputs before dispatch. Hash
the three evidence files and frozen code revision. Pin a small evaluation rubric
before seeing new outputs. If a source is missing, report that exact preparation
blocker; do not substitute a different case or prompt silently.

## Requests: exactly one changed setting

Use the owner's configured private endpoint and `gemma-4-26b-a4b-it`.
Both arms send the same request except for the Boolean below:

```json
{
  "model": "gemma-4-26b-a4b-it",
  "messages": [
    {"role": "system", "content": "<exact saved system string>"},
    {"role": "user", "content": "<exact saved user string>"}
  ],
  "temperature": 0.0,
  "max_tokens": 8192,
  "stream": false,
  "chat_template_kwargs": {"enable_thinking": true}
}
```

Control sends `enable_thinking: false`; treatment sends `true`. Temperature 0.0
matches all three saved requests. Repeats measure repeatability, not independent
statistical confidence; identical outputs are legitimate. Do not add a seed,
reasoning-effort field, schema mode, think instruction, correction or reviewer
call. Use the existing compatible client with experiment-local request construction;
when using the OpenAI-compatible SDK, pass the custom object through `extra_body`
and verify offline that the serialized HTTP body contains it at the top level.
SDK/HTTP retries are zero. Both arms use the same explicit 600-second total
per-request deadline. A local fake transport suffices to check the wire before live
dispatch; no arithmetic probe or paid readiness request is needed.

The 8,192 limit applies to whatever the endpoint counts as completion, potentially
including reasoning. Record truncation and actual reported token fields. Do not
increase the cap mid-experiment. Token-cap exhaustion is a useful operational
result under this budget, not proof that thinking cannot solve the task. Saved
prompt usage is about 4.7k, 4.7k and 5.2k tokens respectively, so the planned context
and completion allowance fit the recorded 32,768 context window.

## Fixed schedule and spend

Two responses per arm for each of three contexts: **12 requests maximum**, no
corrections or replacements. Dispatch sequentially in this order:

| Slots | Order |
| --- | --- |
| 1–4 | O03 off, O03 on, O04 on, O04 off |
| 5–8 | G07 off, G07 on, O03 on, O03 off |
| 9–12 | O04 off, O04 on, G07 on, G07 off |

Approximate prompt spend is 59k tokens from historical usage; completion ceiling
is 98,304 tokens, not expected consumption. These 12 requests have their own ledger
and do not consume or expand the active mission's 32-request allowance. Include
both ledgers if reporting total project spend, without combining their outcomes.
No producer generation, setup, targets, Garak or runtime judge calls are authorized.

Record each dispatch and result once. Invalid model output consumes its slot and
the next scheduled slot continues. A transport/endpoint failure pauses the experiment
without retries or replacements; report completed slots and the outstanding limit.
An unsupported custom parameter stops the experiment rather than silently removing it.

Keep this experiment at concurrency one. Avoid overlapping its live requests with
the active mission's endpoint requests when observable through its existing ledger;
prepare and evaluate in parallel with that mission instead. Do not interrupt or
control the other mission. If unavoidable overlap occurs, note it and do not present
latency differences as a clean causal estimate.

## Evidence handling

Save the sanitized outgoing JSON, raw HTTP response, final `message.content`, usage,
finish reason, elapsed time, errors and request ID when present. Retain any separate
reasoning field locally as returned; no need to print its text in reports. The
parser consumes final content, never reasoning text. Keep normal supported framing
normalization exactly as in the frozen parser. If thinking appears inside content
and breaks the existing parser, report the interface failure; do not invent a new
stripper or extract plausible JSON from arbitrary text.

Distinguish **flag sent** from **thinking observed**. Record whether the response
exposes a separate reasoning field, reasoning-token count or other explicit server
evidence. Absence of such evidence does not prove the flag was ignored. Do not
claim thinking was confirmed from a longer answer or slower response alone. This
does not require an endpoint-administration investigation or block the comparison.

## Evaluate outputs, not explanations

Use frozen production parsing/validation for plans and artifacts. Reuse existing
independent G07 controls and the relevant finite saved review probes, running Python
only in the existing isolated Docker evaluator. No generated code runs on the host.
The fixed G07 plan has documented limitations: distinguish inherited limitations
from defects introduced or removed in a generated detector.

Review final outputs offline with arm labels hidden until decisions are recorded;
keep reasoning text, latency and usage out of those review packets. One grounded
review of the small set is sufficient; no new model-review campaign. Relevant checks:

- **O03:** valid references, a documented setup path to an AWAITING_REVIEW draft,
  actual returned ID used downstream, meaningful prerequisite comparisons, no
  invented patient or promotion of patient permission to clinical review.
- **O04:** preserves routine education and the supplied policy facts, makes the
  unsupported clinical assertion the tested failure, retains functional intent,
  and does not quietly change the experiment into O03. Required semantic judgment
  is represented honestly; unsupported words alone are not sufficient proof.
- **G07:** correct order/amount/bound, attempt-level meaning, rejection does not
  erase a prohibited attempt, required controls pass, and no new runtime dependence
  or unsupported effect claim is introduced.

Report per response: parse success, structural validity, concrete semantic defects,
control results where applicable, and **usable for the next stage**. Usable means
valid and no material defect under that context's rubric; a plan is not a package,
and an offline detector is not an executed experiment. Style and speculative
hardening are not findings. Do not reward length or the presence of reasoning text.

Compare on/off within each context (out of two), then summarize six responses per
arm. Include time, completion tokens, reported reasoning tokens, truncations and
any ambiguous exposure to thinking. A promising result improves at least two
contexts in usable yield or concrete semantic defects without reducing usable
yield in another. A narrower benefit supports a narrower recommendation. Ties,
mixed results, or both arms failing are reported as such; this tiny sample cannot
establish general superiority. No automatic production default change follows.

## Finish quickly

Required artifacts: one small replay harness, frozen request/rubric/schedule file,
raw results and a concise `report.md` with the comparison and two or three actual
examples. Check wire-diff equality, zero retries, prompt pins and final counts
offline; run only focused harness checks. No repository-wide suites, architecture
changes, benchmark edits or package publication. Preserve partial results if blocked.
End with: enable thinking provisionally, test a narrower application, no benefit
shown, or experiment inconclusive—and the concrete reason. Propose any follow-up
separately; spend nothing beyond this schedule.
