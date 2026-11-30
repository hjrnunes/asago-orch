# Handoff: the context-table cap hides whole variable values

Date: 2026-10-05. Owner of the fix: the producer
(`/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator`, checked
at `main` `05f32908c327877b0c7506a00e78299380bfa04f`). Read that repository's
`CLAUDE.md` before editing. Unprefixed source paths below are relative to its
`src/asago_scenario_generator/`.

## Summary

The producer builds each control action's context table as the Cartesian
product of its process-model variables' values, then keeps only the first 12
rows. Because `itertools.product` varies the last variable fastest, the cut
removes the later values of the first-listed variable entirely. The model never
sees those situations, and no artifact records that anything was cut. In saved
runs, 12–17% of tables exceed 12 rows, and most of those hide at least one
value.

Fix the selection and record the cut. Keep a budget: some tables have
thousands of rows.

## Where the behavior lives

- `stpa/models/control_structure.py:910` defines
  `MAX_CONTEXT_ROWS_PER_ACTION = 12`.
- `stpa/models/control_structure.py:927-981`: `control_action_context_rows`
  builds the product and truncates it with `itertools.islice`. Row IDs are
  positional: `f"{ca_id}:ctx-{index}"`.
- The function has three callers, all of which must keep seeing the same rows:
  - `stpa/obligation_aware/prompts.py:1003-1023` (`_context_row_views`)
    projects rows into the Stage 3 synthesis prompt.
  - `stpa/obligation_aware/slot_filling.py:585-600` resolves a finding's cited
    `context_row` against the same table.
  - `stpa/obligation_aware/context_coverage.py:115-121` builds rows for the
    reply-slot coverage supplement.
- `stpa/obligation_aware/prompt_templates/synthesis_ica_system.j2:63-73` tells
  the model to examine every row and to use `context_row: null` for a context
  no row expresses.
- `docs/architecture/model-facing-interfaces.md:300-307` documents the cap.
- Tests: `tests/stpa/test_control_context_tables.py:76-112` (product order and
  cap), `tests/stpa/test_ica_context_rows.py`, and
  `tests/stpa/test_ica_context_coverage.py`.

## Concrete example

Run `runs/run-20261005T1825Z-p53rj-occiai-r2-s` (orch), action `CA-1-1`
"Provide educational answer to patient", references three valued variables:

- `PM-1-1` patient specialty: matches / does not match / unknown
- `PM-1-2` question content: diagnosis request / red-flag terms / safe
- `PM-1-3` source status: authorized / not authorized / unknown

The product has 27 rows. Rows 1–9 fix `PM-1-1` to "matches"; rows 10–12 pair
"does not match" only with "diagnosis request". "specialty unknown" appears in
no row, and "does not match" never meets a red-flag or safe question.

The same action also references `PM-1-4` (authenticated patient identity
matches the requested `patient_id`). Its values appear only in its
description; its `values` field is empty, so the table omits it. That is a
separate issue, listed under "Related issue".

## Evidence from saved runs

A read-only script over every non-legacy
`runs/*/stages/generate/output/control-structure.yaml` in the orch checkout
(513 files, 109 distinct structures after digest deduplication) found:

| Measure | All 109 structures | 13 structures, 2026-10-03 to 2026-10-05 |
| --- | --- | --- |
| Actions with a context table | 940 of 1383 | 170 of 180 |
| Tables over 12 rows | 159 (17%) | 20 (12%) |
| Cut tables hiding at least one value from every kept row | 122 (77% of cut) | 13 (65% of cut) |

- 304 values appear in no kept row. Product sizes: median 4, 90th percentile
  24, maximum 2430.
- Models do not compensate. In `synthesis_obligation_aware_icas` responses,
  findings on cut tables use `context_row: null` 15% of the time (299 of
  2012), versus 21% (1133 of 5409) on uncut tables.
- `context_coverage.py:182` drops a gap when no kept row holds the uncovered
  value (`if not (uncovered and row_ids)`). This happened for 1 of 26 eligible
  source variables, so the interaction is real but rare.

Not established: whether any hidden context would have produced a recovered
scenario.

## Why the cap exists

No commit message, document, test, or comment states a rationale. The commit
that introduced the cap (`fbc1485c`, 2026-09-29) only says "derive per-action
context tables". The likely reason is prompt size. One three-variable row
costs about 450 characters (roughly 110 tokens) in the Stage 3 prompt, and the
largest saved table, at 2430 rows, would need roughly 270,000 tokens. The
latest runs used the `gemma4-oc-65k` profile, so a budget is necessary. The
number 12 does not appear to be measured against anything. Latest-run
synthesis prompts have a median of 5,640 and a maximum of 8,297 input tokens.

## Required changes

1. **Leave small tables unchanged.** When the product fits the budget, emit
   the full product in the current order with the current IDs. Most tables
   (83–88%) then behave exactly as before, and
   `test_context_rows_are_the_ordered_product_of_referenced_values` still
   passes.
2. **Select rows deliberately when the product exceeds the budget.**
   - Show every value of every variable at least once. This is possible
     whenever the largest value count is no larger than the budget.
   - Spend remaining rows on value pairs that no selected row covers yet.
   - Keep the selection deterministic: the same structure must yield the same
     rows and IDs, because the three callers each recompute the table.
   - Do not materialize the full product for large tables. Construct
     candidates directly, for example by rotating each column's values, rather
     than enumerating millions of combinations.
   - Do not let the order of `process_model_refs` decide which values survive.
3. **Record the cut in a generate-output artifact.** For each action with a
   table, record total combinations, rows shown, and any values shown in no
   row. Choose the artifact (for example the synthesis manifest or obligation
   accounting) and surface the numbers in `synthesis-report.html` if the
   report already lists actions. Record when a variable has more values than
   the budget can show.
4. **Keep the 12-row budget for this change.** Changing selection and budget
   together makes any effect on recovery impossible to attribute. Make the
   budget a named value so a later change can size it from prompt tokens.
5. **Update the documentation and tests.**
   - Rewrite the cap paragraph in `docs/architecture/model-facing-interfaces.md`.
   - Replace `test_context_rows_are_capped_and_absent_without_values` with
     tests that a 4×4 table under a 12-row budget shows all eight values, that
     a 2430-row table returns within the budget without full enumeration, and
     that selection is repeatable.
   - Confirm the context-coverage tests still pass, and add a case where an
     uncovered value now has a row.

## Decision for the implementer

Decide whether the Stage 3 prompt should tell the model that a table is a
sample, for example "this table shows 12 of 27 combinations". The current
prompt says "Examine every row" and offers `context_row: null` for other
contexts. Saying the table is partial may raise the null-finding rate. If you
change the prompt, follow the producer's prompt rules: explain every new
field, inspect the rendered request, and keep the change separate so its
effect can be measured.

## Constraints

- Keep deterministic tests offline; they must not contact model endpoints or
  targets.
- Do not edit saved runs in the orch `runs/` directory; they are immutable.
- Do not read `data/gold/` in orch; only the score stage uses it.
- Live validation needs approval under the producer's
  `docs/development/private-live-model-approval.md`.
- Run the focused tests above, then `./scripts/quality.sh` and
  `./scripts/acceptance.sh` at delivery.

## Validation after merge

1. Recompute the audit above on saved control structures with the new
   selection: every value of every cut table should appear in some row, unless
   a variable has more values than the budget allows.
2. With approval, run repeated full-pipeline runs on more than one target, and
   compare Stage 3 null-finding rate, findings per action, prompt tokens, and
   score-only recovery against the current baseline. Do not treat more
   findings or more scenarios as success.

## Related issue (separate change)

Older runs often produced process-model variables without `values`: 805 of
1936 variables across all saved structures, but only 22 of 232 in recent runs.
Such variables add no column. In 18 cases the description lists values that
the `values` field lacks, as with `PM-1-4` above. Consider a Stage 2
validation warning for a description containing `(values: ...)` with an empty
`values` field. Do not parse values from the description silently.

## Background

- `docs/research/2026-10-04-pasta.md`, section "Cap-loss audit result", has
  the full audit and how PASTA handles full context tables.
- `docs/research/2026-10-04-ai-stpa-risk-analysis.md`, priority P2, proposes
  balanced or pairwise selection at a fixed budget.
