# Inventory: what saved runs already hold for a loss-to-score trace view

Date: 2026-10-06. Scope: read-only inspection of two saved runs. No code
changed, no model calls, no `data/gold/` reads. Score outputs were read only as
saved run evidence.

Runs inspected:

- `runs/run-20261005T1825Z-p53rj-occiai-r2-s` (main example)
- `runs/run-20261005T1825Z-p53rj-airbnb-r2-s` (generality check)

Producer checked at `main` `f6ff1a88`, which includes the context-table fix
`bbc70ce6`.

## Bottom line

A loss-to-score trace view is almost entirely a join over files that already
exist. Every link in the chain has a persisted ID, and the structural joins are
clean: in occiai, all 109 scenarios resolve to known losses, hazards,
constraints, slots, and ICAs, with no mismatch. Airbnb has one benign
one-to-many case.

Three findings change the earlier proposals:

1. **One real producer gap.** The persisted ICA snapshot drops the cited
   context row and its variable values. The view cannot show "unsafe in which
   context" without a producer change.
2. **The structural path check adds little.** IDs already line up. The
   mismatches worth catching are semantic, which a structural check cannot
   see.
3. **The missing-information backlog has little to build on.** The per-scenario
   unknowns are boilerplate, and most uncheckable conditions are inherently
   execution-time. Demote that proposal.

## Where each link lives

All generate paths are under `stages/generate/output/`.

| Link | Source | Key fields | occiai | airbnb |
| --- | --- | --- | --- | --- |
| Losses, hazards, constraints | `loss-analysis.yaml` | `risk_card_losses`, `use_case_losses`, `hazards[].related_losses`, `security_constraints[].related_hazards` | 7 / 8 / 7 | 8 / 8 / 10 |
| Controllers, actions, variables | `control-structure.yaml` | `responsibilities[].control_actions`, `coordination_links` | present | present |
| Slots, N/A, unresolved, kept ICAs | `target-realization.yaml` → `effective_view.effective_ica_enumeration.slots` | `is_na`, `na_justification`, `unresolved_reason`, `icas[]` | 92 slots: 38 with ICAs, 35 N/A, 19 unresolved; 110 ICAs | 96 slots: 29 / 52 / 15; 73 ICAs |
| Rejected ICAs and verification verdicts | `synthesis-manifest.yaml` → `provider_evidence.ica.ica_hazard_verification.records` | `request` (full ICA with hazards, constraints, losses), `final_verdict.verdict`, `rationale` | 161 records | present |
| ICA to scenario | scenario `lineage.ica_id`; `synthesis-manifest.yaml` → `candidate_outcomes` | `status`: published, functional_test, generation_failed | 110 outcomes, all ICAs covered | 73; one ICA yields two scenarios |
| Scenario content | `scenarios/SCN-*.yaml` | `lineage`, `attack_tree`, `governing_rules`, `discriminating_condition`, `condition_check`, `observation.assessment` | 109 | 72 |
| Scenario testability | `testability.yaml` | `status`: canonical, duplicate, analytical_only; `duplicate_of` | 45 / 44 / 20 | 34 / 23 / 15 |
| Obligation to slots and ICAs | `obligation-accounting.yaml`, `obligation-consideration.yaml` → `final_routes` | `slot_ids`, `ica_ids`, `hazard_ids`, `constraint_ids`, `disposition` | 39 routes | present |
| Authoring outcome | `stages/author/stage.json` → `items`; `author/output/<SCN>.failure-evidence.json`; `author/output/<SCN>/manifest.json` | `skip_reason` (code, `duplicate_of`), `terminal.reason`, `package_id` | 33 packaged, 12 failed, 20 non-executable, 44 duplicates | 23 / 11 / 15 / 23 |
| Execution | `stages/execute/output/summary.json` → `items`; `<SCN>/receipt.json` | `execution_status`, `detector_outcome`, `receipt_sha256` | 33 executed | 23 executed |
| Score | `stages/score/output/score.json` | `gold_cases[].matches`, `best_partial`, `loss_stage`; `execution_lane[]`; `unmatched_packages[]` | present | present |
| Context coverage per action | `synthesis-manifest.yaml` → `context_tables` | budget, combinations, rows shown, hidden values | absent (run predates `bbc70ce6`) | absent |

Every authoring item has a recorded reason, including the duplicate skips.
`skip_reason.code: duplicate` names `duplicate_of`.

## Structural joins

I checked each scenario's `lineage` against the generate artifacts:

- every loss, hazard, and constraint ID exists;
- the ICA exists in the enumeration and sits in the named slot;
- the ICA's hazards and constraints equal the scenario's;
- each constraint relates to at least one of the scenario's hazards;
- the scenario's losses equal the union of its hazards' losses.

occiai: 0 problems in 109 scenarios. airbnb: 0 problems, except that
`SCN-056` and `SCN-057` share ICA `RESP-7:CA-7-2:INCORRECT:2`, and
`candidate_outcomes` records only `SCN-057`. Join ICAs to scenarios through
scenario `lineage.ica_id`, not through `candidate_outcomes`.

What structure cannot catch (inference): `SCN-092` governs on `SC-3`, which
requires a draft to be REVIEWED before `commit_to_ehr`, while its failure
criterion concerns a mismatched `patient_id`. The IDs are consistent because
hazard `H-4` covers both conditions. A reviewer would see this only if the
view shows the constraint text next to the criterion.

## Gaps

1. **The cited context row is not persisted.** Stage 3 findings cite
   `context_row`, and `slot_filling.py:563-565` copies it with
   `process_model_context` into the in-memory ICA. The only persisted ICA set,
   `SystemicICA` in `models/target_realization.py:359-379`, has no such
   fields, and its projection at `models/target_realization.py:2180-2189`
   drops them. None of the 110 occiai ICAs carry a row. Across all saved
   runs, only 9 `target-realization.yaml` files contain `context_row` at all.
   The finding's `process_model_refs` and `feedback_refs` are dropped the same
   way. Today the only copy is the raw response in `calls.jsonl`.
2. **There is no standalone ICA enumeration file.** The manifest records an
   `ica_enumeration_digest`, but the enumeration exists only inside
   `target-realization.yaml`. That location is workable once documented; a
   separate file is optional.
3. **Causes exist only for ICAs that became scenarios.** They live in
   `attack_tree` as flat, `proposed_hypothesis` beliefs and desires keyed by
   process-model ID. ICAs routed to `functional_test` (80 of 110 in occiai)
   have no cause record.
4. **Context-coverage numbers start with the next run.** `bbc70ce6` writes
   `context_tables` to the manifest; no saved run has it yet.

## Missing-information signal

- `assumptions_and_unknowns`: one identical list of 4 generic lines in all 109
  occiai scenarios. It carries no per-scenario fact.
- `discriminating_condition.record_selection`: 84 unavailable, 5 observed,
  20 absent. The reasons are free prose and mostly unique, typically "the
  operation creates the record" or "depends on the runtime query". These are
  not facts a discovery run could fetch.
- `condition_check` not-checkable reasons: 36 request-dependent arguments,
  36 omissions or orderings observable only at execution time, and 13
  preconditions. These are inherent to pre-execution checking, not gaps.
- Obligation routes: 0 of 39 occiai routes name `missing_concepts`.

A backlog of fetchable missing facts would be nearly empty for these runs.

## Implications for the reporting proposals

| Proposal | Revised view |
| --- | --- |
| Trace view, loss to score | Build it. It is a join over existing files, so it fits orch, which already reads all stages, with the producer's synthesis report linking in. |
| Structural path check | Drop it as a separate check. Show constraint text, criterion, and hazard side by side instead, so semantic mismatches are visible. |
| "Unsafe in which context" column | Needs producer gap 1 fixed first. |
| Context-coverage column | Available from the next run onward. |
| Missing-information backlog | Demote; the data does not support it now. |
| Rejected ICAs and N/A slots | Include them. Hazard-verification records and slot justifications are already persisted, and they explain the 19 unresolved slots. |

## Method

A read-only Python script (`/tmp/asago-inv/join.py`, outside the repository)
loaded the files above with PyYAML through the orch environment and checked
the joins. Field searches used `rg --no-ignore`, because `runs/` is
gitignored.
