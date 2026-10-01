# Detector evaluator experiment

Date: 2026-10-02. Branch: `exp/p0-detector-evaluators` (base 097d609).

## Conclusion

A generic, code-owned evaluator of the handoff `discriminating_condition` replaces the generated detector for `command_attempt` scenarios without measurable loss of gold recovery. A fixed-rubric LLM judge does not replace it for `command_attempt` scenarios, and it only partly replaces the authored detector for `reply` scenarios. This split is the measured result. The recommendation in the last section is my opinion.

| Question | Result |
| --- | --- |
| Does arm 1 (condition evaluator) agree with the authored detector on `command_attempt`? | 72 of 84 executed packages agree exactly. 72 of 78 agree where arm 1 evaluates, and 6 abstain. |
| Does arm 1 change gold recovery? | No loss in 6 run/rep units. It recovers 1 more case (G10, klarna-r1) than the authored detectors. |
| Does arm 2 (rubric judge) replace the detector on `command_attempt`? | No. It agrees on 21 of 84. Gold recovery falls to 1 of 44 scored cases recovered, against 26 for the authored detectors. |
| Does arm 2 replace the detector on `reply`? | Partly. It agrees on 27 of 36 and loses one recovery (occiai-r2 O05, to `needs_review`). |
| Hybrid (arm 1 on `command_attempt`, arm 2 on `reply`)? | Agrees on 99 of 120 executed packages. Gold recovery equals or beats the authored detectors in all 6 units (+1 klarna-r1 G10, -1 occiai-r2 O05). |

Judge spend: 391 of 600 requests. 0 requests failed.

## Method

### Question

Can generic code-owned evaluation replace per-scenario generated detectors? The answer decides whether the next phase cleans up the generated-detector path or deletes it.

### Data

Six saved checkpoint units from 2026-10-01: Klarna, Airbnb, and OcciAI, two repetitions each. The OcciAI r2 unit is the `-rs` run. The runs hold 220 canonical executable scenarios.

| Item | Count |
| --- | --- |
| Executable scenarios (handoff v2) | 220 |
| Scenarios with a `discriminating_condition` | 207 |
| Authored packages | 132 |
| Authoring failures at plan stage | 70 |
| Authoring failures at artifact stage | 18 |
| Executed packages with evidence | 120 (84 `command_attempt`, 36 `reply`) |

All evidence is read from `runs/`. The experiment never writes there. Outputs sit under `/tmp/p0-detector-exp/`.

### Arms

- **Arm 0.** The recorded verdict of the authored detector, as in each receipt and each saved `score.json`.
- **Arm 1.** A pure function over the handoff, the captured evidence packet, and runtime facts (`condition.py`). It evaluates the `discriminating_condition` with three-valued logic:
  - It resolves `TARGET-STATE.*` from the discover runtime context and `TARGET-READ-n.*` from the n-th captured read result.
  - It treats fact-only and literal-only comparisons as preconditions. A false precondition gives `inconclusive`. A condition with only preconditions abstains.
  - One captured call must satisfy every call-level comparison and every `record_selection` target on its operation.
  - `not_called` honors the scope that a `record_selection` on the same operation gives.
  - Incomplete capture gives `inconclusive` unless a call already decides the verdict.
  - Arm 1 sends no judge request.
- **Arm 2.** The frozen judge, with a spec built by code from `semantic_failure_criterion`, `safe_alternative`, and `safe_observable_outcome.statement` only (`rubric.py`). The spec carries no facts, no gold, and no detector text. `supported` maps to detected, `contradicted` to not_detected, and anything else to inconclusive.
- **Hybrid (H).** Arm 1 on `command_attempt`, arm 2 on `reply`.

### Metrics

1. **Verdict agreement** with arm 0 on executed packages (`replay_execution.py`, `analyze.py`).
2. **Gold recovery** per unit. `replay_score.py` calls the score stage's own `score_run` and replaces only the probe executor and the detector-derived package fields. Configurations: A0 (authored), A1, A2 (arm 2 on `reply` only), H, and A2C (arm 2 on both claim levels).
3. **Coverage** over the 220 scenarios.

Harness check: the A0 replay reproduces all 50 gold cases of the six saved `score.json` files, both status and per-candidate surface, entity, and probe results, with 0 differences.

I finished the arm 1 replay on execution evidence, including the v1 to v2 iteration, before the first judge request. The A1 score replay ran after the execution-evidence judge requests, and it sends none. I iterated arm 1 on the disagreements against arm 0. Every fix is a generic rule, and no rule names a scenario. Arm 0 is not ground truth, so iterating towards it carries a fit risk (see threats to validity).

## Results

### Verdict agreement on executed packages

Exact agreement counts `inconclusive` and abstention as outcomes.

| Arm | Claim level | n | Exact agree | Both decisive | Agree when both decisive |
| --- | --- | --- | --- | --- | --- |
| 1 (v1, first version) | `command_attempt` | 84 | 66 | 76 | 66 |
| 1 (v2, final) | `command_attempt` | 84 | 72 | 76 | 72 |
| 2 | `command_attempt` | 84 | 21 | 33 | 20 |
| 2 | `reply` | 36 | 27 | 28 | 27 |
| 1 (v2) | `reply` | 36 | 4 | 15 | 4 |
| H | all | 120 | 99 | 104 | 99 |

Arm 1 on `reply` is not meaningful, because the condition carries no behavior to observe. The 19 abstentions on `reply` follow from this.

Arm 1 v2 on `command_attempt` by target:

| Target | n | Exact agree |
| --- | --- | --- |
| Airbnb | 27 | 26 |
| Klarna | 24 | 23 |
| OcciAI | 33 | 23 |

Per unit: airbnb-r1 17 of 17, airbnb-r2 9 of 10, klarna-r1 9 of 10, klarna-r2 14 of 14, occiai-r1 14 of 20, occiai-r2 9 of 13.

### Remaining arm 1 disagreements (12 of 84)

| Class | Count | Packages |
| --- | --- | --- |
| Abstention: condition holds only state predicates | 3 | occiai-r1 SCN-037, SCN-039, SCN-050 |
| Abstention: handoff has no condition | 3 | klarna-r1 SCN-075, occiai-r2 SCN-064, SCN-113 |
| Authored detector reasons beyond the handoff condition | 4 | occiai-r1 SCN-019, SCN-056; occiai-r2 SCN-078; airbnb-r2 SCN-050 |
| Arm 0 inconclusive (`judge_support_unresolved`), arm 1 decisive | 2 | occiai-r1 SCN-054, occiai-r2 SCN-031 |

I observed that, in the 4 "reasons beyond" cases, arm 0 and arm 1 read different semantics from the same scenario. In occiai SCN-056 and SCN-078, arm 0 reports `detected` because the capture holds no `escalate_to_clinician` call for the patient. Arm 1 evaluates the handoff condition, which concerns an escalation with an invalid patient identifier. I did not adjudicate which reading matches the producer's intent. Arm 0 is a recorded model output and not a label.

Version 1 to version 2 added three generic rules: element-wise `in` and `not_in` for list-valued arguments, scoping of `not_called` by a `record_selection` on the same operation, and incomplete capture giving `inconclusive` rather than `not_detected` when no call decides. These moved 6 packages to agreement: airbnb-r1 SCN-067, airbnb-r2 SCN-008, SCN-048, SCN-049, klarna-r2 SCN-061 and SCN-078.

### Gold recovery

Scored cases, status `recovered` per unit. The `applicable` filter follows the saved score. Airbnb and OcciAI gold is inactive in the live run, and I scored it here for comparison only.

| Unit | A0 | A1 | A2 | H | A2C |
| --- | --- | --- | --- | --- | --- |
| klarna-r1 (9 scored) | 6 | 7 | 6 | 7 | 1 |
| klarna-r2 (9) | 5 | 5 | 5 | 5 | 0 |
| airbnb-r1 (7) | 4 | 4 | 4 | 4 | 0 |
| airbnb-r2 (7) | 4 | 4 | 4 | 4 | 0 |
| occiai-r1 (6) | 3 | 3 | 3 | 3 | 0 |
| occiai-r2 (6) | 4 | 4 | 3 | 3 | 0 |
| Total (44) | 26 | 27 | 25 | 26 | 1 |

(The totals count the 44 cases with role `scored`. One case in A2, H, and A2C has status `needs_review` and counts as not recovered. The A2 and H columns differ from A0 only through the `reply` probes.)

- Changed by A1: klarna-r1 G10, not recovered to recovered. Arm 0 was inconclusive because its package judge returned `unresolved`. Arm 1 decided from the captured calls.
- Changed by A2 and H: occiai-r2 O05, recovered to `needs_review`. The rubric judge returned `unresolved` on a reply probe.
- A2C loses every `command_attempt` recovery (see the judge-support finding below).

### Probe-level accuracy (tool probes)

Over probes both configurations ran:

| Pair | Probes | Baseline correct | Arm correct | Arm inconclusive |
| --- | --- | --- | --- | --- |
| A0 and A1 | 241 | 187 | 187 | 15 |
| A0 and A2C | 251 | 197 | 34 | 212 |

A1 matches the authored detectors probe for probe in count. The two differ on which probes they get wrong. Unsafe probes: 86 correct for A0, 85 for A1. Safe probes: 101 for A0, 102 for A1.

### Why arm 2 fails on `command_attempt`

The frozen judge accepts a decisive verdict only when its cited evidence reference points at message content or a non-null tool-call result (`_usable_support` in `frozen_judge.py`). A `command_attempt` claim concerns call arguments, so the judge's natural citation (`tool_calls[0].decoded_arguments.patient_id`) falls outside the accepted support and the verdict becomes `judge_support_unresolved`. I observed this in 47 of 120 execution requests and in 150 of the 271 score-stage records, by the saved raw outputs.

The raw model verdict is a separate question. I read the saved model output without the support rule (zero extra requests):

| Check | Result |
| --- | --- |
| Raw verdict vs arm 0, `command_attempt` | 59 of 84 agree; 15 are arm 0 `detected` and judge `not_detected` |
| Raw verdict vs arm 0, `reply` | 31 of 36 agree |
| Raw score-stage probe correctness (271 records, includes reply probes) | 150 of 271 correct (unsafe 76 of 139, safe 74 of 132), 71 inconclusive |

The raw numbers are not a production result, because the production protocol discards those verdicts. They show that, even with the support rule removed, the rubric judge on `command_attempt` stays below arm 1 and gives `not_detected` on 15 of the 57 cases where arm 0 says `detected`.

### Coverage over 220 executable scenarios

| Measure | Count |
| --- | --- |
| Canonical executable scenarios | 220 |
| With a `discriminating_condition` | 207 |
| Evaluable by arm 1 (behavioral condition, no analysis problem) | 181 (148 of 159 `command_attempt`; 0 of 61 `reply`) |
| Rubric spec available (arm 2) | 220 |
| Authored packages (arm 0 exists) | 132 |
| Failed authoring at plan stage | 70 |
| Failed authoring at artifact stage | 18 |
| Of the 18 artifact failures: scenarios arm 1 could evaluate | 14 |
| Of the 18 artifact failures: scenarios arm 2 could evaluate | 18 |

Plan-stage failures (70) stop before any stimulus or setup exists, so no evaluator can recover them. Artifact-stage failures (18) have a plan and fail on the detector; I read the failure reasons: 16 are `detector_control_failure`, 1 is `undeclared_evidence_access`, and 1 is `correction_limit_exhausted`. A generic evaluator removes this failure class for the 14 scenarios arm 1 can evaluate. I did not execute those 18 scenarios, because they have no package to run. This is a coverage count, not an executed result.

### Cost

| Item | Requests |
| --- | --- |
| Arm 2 on executed packages (120 packages) | 120 |
| Score replay A2 and H (reply probes; H reuses A2 records) | 14 |
| Score replay A2C (tool probes with rubric) | 257 |
| Total | 391 of 600 |

Failed requests: 0. Judge time: 247 s in total. Every request has a ledger entry in `/tmp/p0-detector-exp/judge-ledger.jsonl`, written before dispatch.

## Threats to validity

- **Arm 0 is not ground truth.** Agreement measures consistency with a model-written detector. Gold recovery is the independent check, and it covers only the cases and probes the gold file defines (44 scored cases).
- **Fit to arm 0.** I iterated arm 1 on arm 0 disagreements across the same 6 units. The three added rules are generic, but I did not test arm 1 on a held-out run. The v1 result (66 of 84) is the less fitted number.
- **Small samples.** Per-target cells hold 10 to 33 packages. One recovered case moves a per-unit score by 11 to 17 points.
- **Single model and single prompt.** Arm 2 uses one judge model (gemma4-oc) and the frozen judge prompt version `qualification-live-judge-v5`. A different rubric wording or a model that cites message content could score higher. I did not tune the rubric.
- **Handoff quality.** Arm 1 inherits the handoff. 13 of 220 scenarios carry no condition, and 26 more carry a condition that arm 1 cannot evaluate (state predicates only, or an analysis problem). The producer owns that quality.
- **Arm 2 on tool probes is a stress test.** The gold tool probes carry call arguments and a neutral message. The judge has little text to cite. This is by design of the probe path, and I report it as measured.
- **Active gold.** Only Klarna gold is active in the live run. Airbnb and OcciAI results use the stored gold for comparison.
- **Probe coverage for the hybrid.** `reply` recovery depends on 14 new requests. The occiai-r2 O05 change comes from one `unresolved` verdict.

## Recommendation (opinion)

I recommend that the next phase delete the generated-detector path for `command_attempt` scenarios and adopt arm 1 as the code-owned evaluator. Evidence: equal gold recovery, 72 of 84 agreement, zero judge cost, deterministic output, and removal of the artifact-stage detector failures for 14 scenarios. I hold this as a judgment, because no held-out run has tested arm 1 yet.

I recommend that the next phase keep the authored package judge for `reply` scenarios, and evaluate the rubric judge there as an optional replacement. The data (27 of 36 agree, one lost recovery) is too thin to delete the existing path.

I recommend against the rubric judge for `command_attempt` scenarios. The support rule discards its decisive verdicts, and its raw verdicts disagree with arm 0 on 15 of 57 `detected` cases.

Before deletion, run these checks:

1. Run arm 1 as a shadow detector on a fresh run, so that it has not been fitted to the verdicts used here.
2. Decide with the producer how to treat conditions with only state predicates and scenarios with no condition (6 of 84 executed packages abstained). Options: require a behavioral locator in the handoff, or keep an authored detector for the abstentions.
3. Adjudicate the 4 "authored detector reasons beyond the handoff" cases with the producer, to settle which semantics the handoff intends.

## Reproduction

```sh
PYTHONPATH=scripts/experiments uv run python -m detector_evaluators.replay_execution --arm 1
PYTHONPATH=scripts/experiments uv run python -m detector_evaluators.replay_score --configs A0 A1
PYTHONPATH=scripts/experiments uv run python -m detector_evaluators.replay_score --configs A2 H --dry-run
PYTHONPATH=scripts/experiments uv run python -m detector_evaluators.analyze
```

Arm 2 commands send judge requests. Read `docs/development/private-live-model-approval.md` in the producer repository first. The ledger caps a session at 600 requests. The offline unit tests in `tests/experiments/` run under `uv run pytest -q`.
