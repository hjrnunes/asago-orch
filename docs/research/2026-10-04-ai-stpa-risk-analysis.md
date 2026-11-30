# Research note: brachi2002/AI_STPA_Risk_Analysis

Date: 2026-10-04. Scope: investigation only. No implementation, no code
execution, no live model calls, no gold contents read.

## Bottom line

The repository is a small VS Code extension that prompts
`gpt-4o-mini` once per STPA step (1 to 4) and renders the text it gets back.
Its useful content is four things: a set of prompt rules for STPA step 1 to 4
(source: `src/extension.ts`), an ID-closure validator for step 1, an add-only
"repair plan" pattern for edits, and a test harness that runs the prompts
against a canned mock model. Of these, the guided runtime uses only the
prompt rules. The validator, the retry wrapper, and the summary-table
sanitizer exist in the source but nothing calls them. The repository contains
no real-model output-quality evaluation in the inspected sources.

Asago already implements stronger versions of most of these methods:
typed STPA artifacts, graph-density checks, four-category unsafe-control-action
(UCA) slots, exact correction feedback, provenance, and independent review.
The useful adaptations are narrower:

1. Surface graph closure and exact path consistency in one gold-free report,
   rather than introduce another validator or parser.
2. Expose unexamined context combinations and their dispositions, rather than
   force more UCAs or scenarios.
3. Explore a previewable, source-linked analysis diff for human review, rather
   than import the VS Code extension.

The external repository inspires the reporting and review interface. Context
sampling improvements are an Asago-specific extension, not a method
demonstrated by the external repository.

Do not copy the prompt text, the model settings, the count floors, or the
test strategy. [Recommendation] Re-derive any prompt from the STPA method and
the producer's own contracts.

Facts and recommendations are labeled in this note. "Observed" means I read it
in the pinned source. "Claim" means the repository asserts it. "Inference"
means I derived it from code without running it. "Recommendation" is my
proposal.

## Provenance and pin

| Item | Value | Basis |
| --- | --- | --- |
| Repository | `https://github.com/brachi2002/AI_STPA_Risk_Analysis` | Supplied |
| Default branch | `main` | GitHub page; `git ls-remote` shows `HEAD` equal to `refs/heads/main` |
| Pinned commit | `6daf9067fabdd9226da69d5109934504e3167ef7` ("fix validation", 2026-01-15) | `git ls-remote` and GitHub API |
| Other branches | `master` at `567b912` (2025-05-20, "Removed API key and loaded from .env"); `brachi-import` at `f9bec20` (2025-10-30, "diagrams") | GitHub API |
| Size and activity | 38 commits on `main`, 2 contributors, 0 stars, 0 forks, no tags or releases | GitHub page |
| Licence | MIT, "Copyright (c) 2026 brachi and Ayelet" (`LICENSE:1-3`) | Observed |
| Languages | TypeScript 92.9%, JavaScript 7.1% | GitHub page |

All citations below use `src/...` paths at the pinned commit. Line numbers come
from raw files downloaded at that commit (scratch copy under `/tmp/stpa`, not
part of this repository).

### Primary-source links

These links pin the inspected revision. File-and-line citations below refer
to these sources.

| Source | What it establishes |
| --- | --- |
| [Guided prompts and runtime](https://github.com/brachi2002/AI_STPA_Risk_Analysis/blob/6daf9067fabdd9226da69d5109934504e3167ef7/src/extension.ts#L276-L708) | Four prompts, model settings, and single-shot dispatch |
| [Guided commands](https://github.com/brachi2002/AI_STPA_Risk_Analysis/blob/6daf9067fabdd9226da69d5109934504e3167ef7/src/extension.ts#L1600-L1839) | Call sites and output publication |
| [Smart-edit repair plans](https://github.com/brachi2002/AI_STPA_Risk_Analysis/blob/6daf9067fabdd9226da69d5109934504e3167ef7/src/aiEdit.ts#L1444-L1800) | Add-only plans, section scope, and deterministic application |
| [Smart-edit retries](https://github.com/brachi2002/AI_STPA_Risk_Analysis/blob/6daf9067fabdd9226da69d5109934504e3167ef7/src/aiEdit.ts#L987-L1011) | Generic retry feedback |
| [Step 1 validation](https://github.com/brachi2002/AI_STPA_Risk_Analysis/blob/6daf9067fabdd9226da69d5109934504e3167ef7/src/step1Validation.ts#L114-L221) | ID closure and table consistency |
| [Consistency assertions](https://github.com/brachi2002/AI_STPA_Risk_Analysis/blob/6daf9067fabdd9226da69d5109934504e3167ef7/tests/utils/consistencyAssertions.ts) | Test checks and their limits |
| [Mock model](https://github.com/brachi2002/AI_STPA_Risk_Analysis/blob/6daf9067fabdd9226da69d5109934504e3167ef7/tests/utils/llmMock.ts) | Canned outputs, not measured model behavior |
| [AI input completion](https://github.com/brachi2002/AI_STPA_Risk_Analysis/blob/6daf9067fabdd9226da69d5109934504e3167ef7/src/aiQuickFix.ts) | Marked model-inferred additions |
| [MIT licence](https://github.com/brachi2002/AI_STPA_Risk_Analysis/blob/6daf9067fabdd9226da69d5109934504e3167ef7/LICENSE) | Reuse conditions |

## What the repository claims

`README.md` (observed) claims these features:

- Guided STPA steps 1 to 4 "with tailored prompts".
- A "smart edit workflow" with preview, apply, and discard.
- "Validation help" that spots "missing controls or rule violations".
- Mermaid diagram preview of the control structure.

The README reports no results, no accuracy figures, no comparison with a
baseline, and no user study. The prompt comments describe the output as
"10/10 target" and "academically credible" (`src/extension.ts:269-275`,
`src/extension.ts:286`). These are goals stated in comments, not measured
properties.

## Observed runtime pipeline

### Guided path (steps 1 to 4)

1. The user runs `stpa-agent.guided.startStep1` (`src/extension.ts:1600-1690`).
2. `validateInput` runs a keyword pre-check on the system text
   (`src/validator.ts:41-95`). It never blocks; the user can continue,
   refine, or auto-complete with AI (`promptOnIssues`, `src/validator.ts`
   end of file).
3. Optional auto-complete inserts model-written sections into a marked block
   (`src/aiQuickFix.ts:11-12`, `src/aiQuickFix.ts:92-160`).
4. `detectSystemType` picks a domain by regular expression
   (`src/extension.ts:44-50`).
5. `runStepText` sends one user message to `gpt-4o-mini` at temperature 0.2
   and returns the text (`src/extension.ts:699-708`). Steps 1 to 4 each call
   it once (`src/extension.ts:1670`, and the matching calls in
   `guidedContinueStep2Cmd` to `guidedContinueStep4Cmd`).
6. The text goes into a `_guided.md` file with no parsing or validation
   (`writeGuidedFile`, `src/extension.ts:945-995`).
7. Step 2 and step 3 each receive the full text of all earlier steps in
   delimited blocks (`src/extension.ts:434-441`, `src/extension.ts:537-552`,
   `src/extension.ts:623-640`).
8. Before step 3, a separate "classic" prompt produces a flat
   `[LOSSES]/[HAZARDS]/[UCAS]` list for the impact diagram
   (`generateDiagramsForGuidedSession`, `src/extension.ts:1087-1110`;
   prompt at `src/extension.ts:56-104`). The control-structure diagram parses
   the step 2 text (`parseStep2ControlStructure`, `src/csExtract.ts`).

### Observed gap: generated step output is never validated

`validateStep1Tables` exists twice (`src/extension.ts:767` and
`src/step1Validation.ts:114`). A grep for call sites over `src/` and `tests/`
finds the `src/step1Validation.ts` version used only by
`tests/unit/step1Validation.test.ts`, and the `src/extension.ts` version used
nowhere. `runWithRecovery` (`src/guidedRecovery.ts:19-54`), which would retry
on validation failure, has no importer. `sanitizeSummaryTableSection`
(`src/extension.ts:710`) has no caller. So in the guided runtime, a bad step
output reaches the file unchanged.

### Smart edit path (user edits after generation)

This is the only path with validation and retry.

- The add-line prompt asks for only prefixed lines, forbids new entities, and
  states "STRICT OUTPUT RULES" (`src/aiEdit.ts:906-945`).
- `validateGeneratedLines` checks line shape per edit kind with regular
  expressions (`src/aiEdit.ts:462-640`).
- `llmGenerateLinesWithRetry` makes at most two calls. The second call uses
  temperature 0.0 and appends a generic sentence ("CRITICAL: Your previous
  output violated the rules...") (`src/aiEdit.ts:987-1011`). It computes the
  validator error but does not pass it to the model. If both attempts fail,
  it returns the last lines and the caller throws.
- Closure repair for step 1 and UCA coverage for step 2 work as follows
  (`src/aiEdit.ts:1352-1370`, `1444-1475`, `1549-1572`, `1574-1600`,
  `1644-1770`):
  1. Deterministic code finds "losses without hazards", "hazards without
     constraints", or "hazards without UCAs".
  2. A prompt asks the model for a JSON plan containing only `add` actions to
     allowlisted sections (`HAZARDS`/`SAFETY_CONSTRAINTS`, or `UCAS`).
  3. `extractFirstJsonObject` parses the first `{...}` in the reply
     (`src/aiEdit.ts:1433`).
  4. `validateStep1Plan` and `validateStep2Plan` reject any non-add action,
     off-list section, heading, or line without the required reference
     syntax (`src/aiEdit.ts:1478`, `src/aiEdit.ts:1607`).
  5. `applySmartEditPlan` applies the plan deterministically and enforces a
     per-step section scope (`src/aiEdit.ts:1772-1800`).
  The model never rewrites the document. The user previews the plan before it
  applies. Temperature is 0.1.

### Observed inconsistency between formats

Step 3 asks for
`UCA1: (type: ...) (controller: C#) (control_action: CA#) ... (leads_to: H#)`
(`src/extension.ts:579-580`). The smart-edit validator for kind `uca` requires
`(control loop: LOOP#; related: H#)` (`src/aiEdit.ts:525-535`), which is the
older classic format. `parseRelatedHazardsFromUca` reads hazard IDs from the
first parenthesized group (`src/aiEdit.ts:1531-1535`).

[Inference, not executed] On a document in the step 3 format, the first group
is `(type: omission)`, so the step 2 completion check would report every
hazard as lacking UCAs. The two formats evolved separately, and no test
covers the combination.

## Representative prompts

All excerpts come from `src/extension.ts`. They are paraphrased where noted.

### Step 1 (`buildStep1Prompt`, lines 276-410)

- Definitions of loss, hazard, safety constraint, and hazard refinement
  (lines 289-293).
- A "controlled process anchor" that tells the model to describe the unsafe
  state of the controlled process, not an action, failure, or mechanism
  (lines 294-300).
- A forbidden-word list for hazards (line 307 onward): failure verbs, "does
  not", timing words, logging, component words (sensor, software, network),
  and causal connectives ("because", "due to"). A shorter list applies to
  constraints.
- A fixed hazard sentence: "The controlled process `<UNSAFE_STATE_PHRASE>`
  while `<operational context>`. (leads_to: L#, L#)" (line 316).
- A loss-coverage rule: every loss must appear in at least one hazard
  (line 347).
- Count floors: 5 losses, 6 hazards, 8 constraints (lines 351-355).
- Derived tables A (loss to hazards) and B (hazard to constraints) that must
  match the `leads_to` and `addresses` fields (lines 356-364).
- A "FINAL SELF-CHECK" list (line 365).
- Output grammar: `=== LOSSES ===`, `=== HAZARDS ===`, and so on.

Observed defect: the step 1 prompt is joined with `'\\n'` (line 409), which
is a literal backslash and `n`, not a newline. Steps 2 to 4 join with `'\n'`.
The step 1 prompt therefore reaches the model as one line with visible `\n`
separators. The effect on model behavior is unmeasured. The prompt unit tests
check substrings only (`tests/unit/prompts.test.ts:3-30`), so they cannot
detect this.

### Step 2 (lines 420-515)

- Grounding: "Use ONLY information explicitly stated or clearly implied";
  "Do NOT invent components" (line 444).
- Missing items go to a `=== MISSING INFORMATION ===` section instead of
  being invented.
- A feedback-quality rule: feedback must name information content, not
  "status signal" (line 454).
- An ID grammar: `C#`, `P#`, `A#`, `S#`, `X#`, `CA#`, `F#`, `LOOP#`, plus
  a `LOOP1: controller=C1; controlled_process=P1; actuators=[A1];
  control_actions=[...]; feedback=[...]` line that `src/csExtract.ts` parses.

### Step 3 (lines 519-600)

- UCAs must derive only from step 2 control actions and map only to step 1
  hazards (lines 533-535).
- Four UCA categories: omission, commission, timing/sequence, duration
  (lines 550-554).
- "SYSTEMATIC COVERAGE": at least one UCA per control action (line 556).
- A "MEANING ALIGNMENT RULE" (line 570): a warning UCA must map to a warning
  hazard; a physical-control UCA must map to a controlled-process hazard.
- Forbidden phrasing: "fails to", "due to", "sensor error" (line 562).

### Step 4 (lines 605-697)

- No new IDs of any kind; only IDs from steps 1 to 3 (line 641).
- At least 10 scenarios, each with `linked_ucas`, `linked_hazards`,
  `linked_losses`, `trace`, and factors in seven named categories
  (lines 645-650).
- Uniqueness rule: each scenario needs a distinct causal mechanism
  (line 651).
- Diversity floor: at least 2 scenarios in each of five factor families
  (lines 655-660).
- Factor quality rule: concrete and testable, no "poor system"
  (line 662).
- A summary table with ID-only columns (lines 687-697).

The seven factor categories do not explicitly distinguish an untrusted input
channel or an injected instruction. Asago already models feedback source kinds
and compatible mechanisms; its vocabulary should remain authoritative
(`asago-scenario-generator/docs/architecture/model-facing-interfaces.md`,
"Target evidence, context tables, and security mechanisms").

## Schemas

[Observed] There is no machine schema. The format is line-oriented Markdown
with `=== NAME ===` section headings and parenthesized `key: value` fields.
Each consumer re-parses it with its own regular expressions:
`src/step1Validation.ts`, `src/csExtract.ts`, `src/tables.ts`, and
`src/aiEdit.ts` each carry a parser, and they do not agree (see the format
inconsistency above). The only JSON schema is the smart-edit plan
(`SmartEditPlan`, `src/aiEdit.ts`, near line 1400). The `brachi-import`
branch has a Flask app that asks a local Ollama model for JSON with keys
`system_losses`, `associated_hazards`, and `unsafe_control_actions` in
`stpa_agent.py`, and a `load_and_embed.py` that only chunks the STPA Handbook
PDF and prints the first chunk. No retrieval is wired in.

## Validation and feedback: what exists versus what runs

| Mechanism | Where | Runs in guided path? |
| --- | --- | --- |
| Input keyword pre-check (score 0 to 100, never blocks) | `src/validator.ts:41-95` | Yes |
| Step 1 closure validator (undefined loss, uncovered loss, Table A/B disagree with `leads_to`/`addresses`) | `src/step1Validation.ts:114-221` | No (tests only) |
| Duplicate step 1 validator | `src/extension.ts:767` | No |
| Retry wrapper with validator hook | `src/guidedRecovery.ts:19-54` | No |
| Summary-table sanitizer | `src/extension.ts:710` | No |
| Line-shape validation and one retry | `src/aiEdit.ts:462-640`, `987-1011` | Smart edit only |
| Add-only JSON repair plans with section allowlist | `src/aiEdit.ts:1444-1800` | Smart edit only |
| LLM "FINAL SELF-CHECK" instruction | `src/extension.ts:365` | Prompt text only; no measurement |

The step 1 closure validator checks reference closure and table
consistency. It does not check the semantic rules the prompt demands
(state-not-cause hazards, forbidden words, meaning alignment). It covers
neither UCA-per-control-action coverage nor the step 3 and step 4 links.

## Evaluation evidence and its quality

[Observed] The inspected sources contain no evaluation of real model output.

- `tests/unit` and `tests/integration` run against a canned handler,
  `tests/utils/llmMock.ts:219-232`, that returns fixed step 1 to 4 text with
  only a tag from the first fixture line substituted. Hazards read
  "The controlled process enters an unsafe state while normal operation."
  for every fixture.
- `tests/integration/guidedSnapshots.test.ts:1-60` runs 15 fixtures
  (`tests/fixtures/system_descriptions/*.txt`, 96 to 903 bytes each) through
  the four prompt builders and the mock, applies the consistency assertions,
  and stores the output as a 154 KB snapshot. The snapshot records the mock,
  not a model.
- `tests/utils/consistencyAssertions.ts:1-186` checks only that referenced IDs
  exist. It does not check loss coverage, UCA-per-control-action coverage,
  or semantic chain agreement. The mock violates the chain: `LS2` links
  `UCA2` and `H2` (`tests/utils/llmMock.ts`, `buildStep4Output`), while mock
  `UCA2` leads to `H3` (`buildStep3Output`). The assertion passes.
- `tests/unit/step1Validation.test.ts:1-55` has two negative cases for the
  closure validator. This is the only test that checks failure detection.
- `jest.config.cjs:11` references `tsconfig.jest.json`.

[Inference] A clean clone of `main` probably cannot build or run the tests.
`.gitignore` on `main` excludes `*.json` and `*.md`, and the tracked tree has
no `package.json`, `tsconfig.json`, or `tsconfig.jest.json`
(`README.md` is tracked anyway). I did not run `npm install` or the tests.
The 8 MB `stpa-agent-0.0.1.vsix` is committed; I did not unpack it and cannot
say whether it matches the source.

Evaluation quality: no real-model run, no reference solution, no expert
judgment, no inter-run variance, no baseline. The repository demonstrates
prompt construction and format conformance of a fake model. It does not
demonstrate that the prompts produce valid or useful STPA.

## Licence and reuse limits

- MIT permits reuse and adaptation with the copyright and permission notice
  kept on substantial portions (`LICENSE`).
- [Recommendation] Re-derive prompts and validators from Asago's own contracts.
  If copying substantial code or prompt text, preserve the MIT notice.
- The code targets VS Code and OpenAI. Almost nothing runs outside that
  runtime.
- I did not verify the STPA Handbook's licence or definitions. The
  repository cites the Handbook (Leveson and Thomas) but includes no
  Handbook text on `main`. The prior in-repo review already assessed the
  producer's STPA method; this note does not re-assess it.

## Claims versus demonstrated implementation

| Claim | Status |
| --- | --- |
| Guided steps 1 to 4 with tailored prompts | Demonstrated in source (one prompt per step; "tailoring" is a four-way regex domain hint) |
| Prompts produce academically credible, 10/10 output | Not demonstrated; no measurement |
| Smart edit with preview, apply, discard | Demonstrated (`src/aiEdit.ts:1644-1800`); a test file exists (`tests/unit/aiEdit.test.ts`, not read) |
| Validation help spots missing controls and rule violations | Partly: input keyword pre-check and smart-edit closure checks run; generated step output is not validated |
| Mermaid diagram preview | Source and tests exist (`src/diagrams.ts`, `tests/unit/diagrams.test.ts`); I did not trace rendering |
| Retry on invalid model output | Present in smart edit (two attempts, error not fed back); `runWithRecovery` is dead code |
| Handbook-grounded analysis | Not demonstrated; the prompts cite the Handbook by name only; `load_and_embed.py` on another branch is a stub |

## Mapping to Asago

The main-thread investigation checked the current producer and consumer,
including actual prompt templates and context-table code, not just the
orchestration README. The local source revisions are:

- Orch: `085733fdb4c5f9579dbf70f4c9b8895f89aa57ae`.
- Producer: `9637543b7243ad12853758812ecc0f24ccc5afb8`.
- Consumer: `e83318d2adb47b7d4cb4a6a9627761631d38e1d4`.

Paths prefixed with `asago-scenario-generator/` or
`asago-artifact-generator/` below refer to those sibling checkouts.

Ownership constraints that shape the recommendations:

- The producer owns scenario semantics, so prompt and step-validator changes
  belong in `asago-scenario-generator`, not here.
- The consumer owns artifact authoring.
- `asago-orch` owns stage order, run records, execution, and scoring. Only
  scoring-side or run-record-side checks belong here.
- `data/gold/` reaches only `score`. Any lint list, fixture, or prompt
  derived from this research must come from STPA definitions and supplied
  inputs, never from gold cases.
- Executed scenarios must stay producer output.
- Tests stay offline and deterministic; model-calling work happens in runs,
  not in `pytest`.

### What Asago already has

| External idea | Verified Asago equivalent | Decision |
| --- | --- | --- |
| Loss/hazard/constraint closure | Producer `stpa/system_model/loss_analysis_gates.py:408-436,529-599` checks uncovered losses and hazards; typed models own reference validity | Reuse existing results, not another parser |
| One UCA per action and four categories | Producer `stpa/threat_enum/slot_creation.py` creates typed action/category slots; `synthesis_ica_system.j2` requires exactly one draft per slot and justified N/A | Asago already exceeds the external method |
| Scoped repair | Producer model-facing contract preserves unselected records and supplies exact prior responses/errors; consumer corrections stay inside their stage | Keep current correction semantics |
| Hazard/action/cause distinction | Producer `_uca_method.j2` distinguishes actual unsafe context, delayed readings as causes, and mitigations; independent attribution reviewer checks the exact action | Do not add a cause-word publication gate |
| Provenance and missing information | Producer request-local evidence handles, exact quotations, unresolved states, and source-presence/interpretation separation | Expose existing distinctions in reports |
| Separate analysis and implementation | Producer owns meaning; consumer freezes an accepted plan and separately authors artifacts; reviews run after checks and detector controls | Preserve the existing deeper separation |

Producer paths in this table are relative to
`asago-scenario-generator/src/asago_scenario_generator/`.
The correction and evidence contracts are documented in
`asago-scenario-generator/docs/architecture/model-facing-interfaces.md`.
The consumer implementation is
`asago-artifact-generator/src/asago_artifact_generator/authoring/review.py:52-116`;
its stage order and correction allowances are in the consumer README,
"Stage-local corrections and semantic review".

### Prioritized adaptations

**P1: Make structural traceability visible without claiming semantic safety.**

The external step 1 tables make closure legible, but its tests demonstrate why
"all IDs exist" is too weak: a scenario can cite a real UCA and a real hazard
that do not belong to the same path. [Recommendation] Build a compact report
from Asago's existing typed artifacts and validation results:

- Show loss → hazard → constraint → action/category slot → ICA → scenario.
- Distinguish valid path, unresolved, explicitly excluded, and failed.
- Check that a selected scenario retains its exact governing path, not merely
  that all referenced IDs exist.
- Keep structural checks separate from independent semantic judgments,
  package recovery, tool-call attempts, and backend effects.

The producer owns interpretation and validation. Orch may display those
results alongside gold-free `condition_grounding`; it must not become a second
STPA authority. This is a reporting/audit opportunity, not a demonstrated
missing producer check. First inventory existing diagnostics and add only
what is absent.

**P2: Account for context coverage and bounded sampling.**

The external prompt's systematic coverage rule is weaker than Asago's
action/category matrix. The useful extension is to make context coverage
explicit. [Observed] Producer `stpa/models/control_structure.py:910-966`
constructs a Cartesian product and takes only its first 12 rows.
The test `tests/stpa/test_control_context_tables.py:83-100` verifies the cap.
With four values in each of two variables, the first 12 rows omit every row
containing the fourth value of the first variable.

[Observed, 2026-10-05] The cap-loss audit in `2026-10-04-pasta.md` measures
the saved runs on this machine. Of 940 action context tables in 109 distinct
control structures, 159 exceed 12 rows; 122 of those hide at least one
variable value from every retained row. Recent runs (2026-10-03 to 2026-10-05)
show 20 capped tables out of 170, 13 of them hiding a value.

[Observed] A bounded supplement already exists in
`stpa/obligation_aware/context_coverage.py:1-135`, but applies to particular
INCORRECT reply slots with retrieved-content variables and existing findings.
It is not general coverage of every action/context/category cell.

[Recommendation] First report possible combinations, admitted rows, omitted
rows, examined cells, explicit N/A, and unresolved cells. Then experiment with
value-balanced or pairwise sampling at the same row/token budget. Pairwise
sampling is our proposed extension, not code found in the external repository.
Neither a mentioned row nor a filled slot proves a sound unsafe finding.

**P3: Add a previewable analysis diff if human review becomes a bottleneck.**

The external smart editor's strongest interface is proposal → preview →
deterministic scoped apply. [Recommendation] Reuse the interaction pattern for
an Asago review view showing:

- The exact previous and proposed artifact.
- The exact validation finding or reviewer concern.
- The supplied source excerpt and affected lineage.
- The fields allowed to change and the unchanged sibling hashes.

Persist a new analysis attempt; never edit an existing run. Keep accepted
consumer plans fixed unless the workflow explicitly returns a plan-revision
result. Do not force all repairs to be add-only: an incorrect constraint may
need correction rather than an additional, contradictory constraint.

**P4: Turn missing information into a reviewed discovery backlog.**

The external `MISSING INFORMATION` section offers a useful presentation idea.
Asago already retains unknowns. [Recommendation] Aggregate those unknowns by
required fact and affected scenario, with a source link and a safe proposed
read query. This report is not permission to invoke a tool. A future authorized
discovery run may collect the missing evidence; scenario authoring remains
target-free, and missing policy never becomes an invented fact.

### Prompt patterns worth adapting

Do not replace the existing prompts wholesale. These are proposed additions
for a targeted experiment, using the existing typed response contracts.

**Coverage disposition**, inspired by the systematic-coverage instruction
(`src/extension.ts:550-556`), but more precise:

```text
Assess each supplied action/category/context cell exactly once.
Describe the actual unsafe context, or explain why the category is
inapplicable, or name the missing fact that prevents a decision.
Do not generate a finding just to fill a cell.
Use only explained local references; code supplies IDs and source values.
```

This extends the existing slot contract to context dispositions. Do not give
the model a new free-form ID namespace or ask it to choose the UCA category
that code already owns. Duration eligibility remains deterministic.

**Source-limited missing-information review**, inspired by step 2's grounding
rule (`src/extension.ts:444-454`):

```text
For each unresolved decision, identify the missing fact and the exact
supplied source that establishes why the fact matters.
Separate an absent observation from an absent system capability.
Do not turn a required safeguard into an observed implementation.
Return a request-local evidence choice, not a guessed value or tool.
```

This repeats principles already present in Asago. Its value would be a
dedicated backlog view, not stronger authority for model conclusions.

**Scoped correction**, inspired by smart-edit plans
(`src/aiEdit.ts:1444-1800`):

```text
The previous output and exact findings follow as separate data blocks.
Change only the allowlisted fields implicated by these findings.
Preserve valid siblings and cite the supplied evidence for a semantic edit.
If the accepted experiment needs changing, report that explicitly.
```

Asago already uses exact feedback and bounded corrections. Test preservation
and prompt rendering before adding any instruction; do not add an extra
review/correction call merely because the external project has one.

## Small experiment designs

These experiments are proposals, not work performed in this investigation.
Offline tests use constructed fixtures, never gold-derived prompt examples.
Any live arm requires explicit request limits and the standing model/data
approval. Run the full pipeline for end-to-end evidence; isolate a stage only
through an immutable saved run with `--from` and `--reuse`.

### E1: audit graph consistency before adding code

- Inventory the producer's existing closure, attribution, accounting, and
  realization artifacts on saved runs.
- Build a reporting prototype only for information not already visible.
- Use synthetic mutations with existing but wrong hazard/constraint/action
  IDs, as well as nonexistent IDs. Test selected-path consistency.
- Measure mutation detection, false alarms on valid fixtures, and the number
  of independently explained gaps. A semantic exclusion is not a broken ID.

### E2: test context selection at a fixed budget

- Compare the current first-12 product with balanced or pairwise selection on
  synthetic 4×4 and larger tables.
- Measure marginal value coverage, feasible pair coverage, explicitly omitted
  combinations, deterministic repeatability, and row/token budget.
- Keep the current 12-row budget for the comparison. Show that all values can
  be represented without pretending to cover all combinations.
- Only after the offline test, consider approved replicated full-pipeline
  runs across multiple target domains. Measure attribution rejection,
  condition grounding, package yield, spend, and score-only recovery by class.
  Do not use more scenarios as the success criterion.

### E3: test scoped-edit preservation and review usability

- Reuse synthetic invalid artifacts and the existing exact-error corrections.
- Verify unchanged sibling hashes, closed reference universes, and immutable
  accepted plans. Include defects that require edits, not only additions.
- Compare a source-linked diff with the current evidence files on blinded
  review tasks. Measure review time, incorrect approvals, and unresolved
  decisions.
- Any model A/B uses the same bounded call budget and comparable inputs.
  Three replicates provide exploratory variance, not reliable proof of an
  improvement. Keep final evaluation cases held out from prompt development.

## What not to copy

- Model and settings: `gpt-4o-mini`, temperature 0.2, single-shot, no
  system message (`src/extension.ts:250-254`, `701-705`). Asago uses profile-driven
  models.
- Count floors (5 losses, 6 hazards, 8 constraints, 10 scenarios, 5/5/8 in
  the classic prompt): a quantity floor is not evidence of coverage.
  The classic prompt even says to fill
  placeholders with assumptions when context is thin
  (`src/extension.ts:72`).
- "10/10", "academically credible", and "FINAL SELF-CHECK" language: no
  evidence it changes output.
- The component-word ban as a universal rule:
  banning "sensor/software/controller" in constraints and UCAs
  (`src/extension.ts:307-345`) would remove the tool-level grounding Asago's
  scenarios need. Prefer semantic review of hazard state versus cause;
  a word list may assist triage but must not become a publication gate.
- Examples marked "adapt, do NOT copy blindly" inside the prompt
  (`src/extension.ts:322`): [Risk] domain-specific examples can influence the
  selected analysis. Use neutral examples and inspect rendered requests.
- Regular-expression-parsed Markdown as the interchange format, with four
  separate parsers (`src/step1Validation.ts`, `src/csExtract.ts`,
  `src/tables.ts`, `src/aiEdit.ts`). Use the producer's existing typed
  contracts.
- Passing the full text of all earlier steps to later steps (`src/extension.ts:623-640`):
  it grows with every step and carries unvalidated content forward.
- Keyword-presence input scoring (`src/validator.ts:41-95`): it checks for
  words such as "goal" or "operator", not for sufficiency.
- AI auto-completion of the system description (`src/aiQuickFix.ts`): it
  inserts model assumptions into the input. If used at all, keep the
  provenance tag (idea 5) and never let it touch a use case that stages share.
- Snapshot tests of a canned mock as quality evidence
  (`tests/integration/guidedSnapshots.test.ts`).
- The duplicate validator, dead retry wrapper, and `'\\n'` join defect.
- Domain regex hints (`src/extension.ts:44-50`): medical, drone, and
  automotive keywords add nothing for Asago's targets.

## Evidence gaps

- I did not run any repository code, tests, or `npm install`, per instruction.
  All behavior claims are from reading source; those marked "Inference" were
  not executed.
- Unread or only skimmed: `src/chatView.ts`, `src/diagrams.ts`,
  `src/renderGuided.ts`, `src/tables.ts`, `src/types.ts`, `src/uiFlow.ts`,
  `src/inlineCompletion.ts`, `tests/__mocks__/*`, `tests/unit/aiEdit.test.ts`,
  `tests/e2e/chatView.e2e.test.ts`, `.vscode/*`. These files could affect
  conclusions about UI behavior; that behavior is outside the traced scope.
- The `.vsix` (8 MB) was not unpacked, so I cannot compare the shipped build
  with the source.
- Whether a clean clone of `main` builds is an inference from the tree
  listing and `.gitignore`.
- The `master` branch and the full `brachi-import` tree (a committed
  `node_modules`, Python files) were listed, not studied.
- No first-party paper is cited by the repository; the STPA Handbook is named
  but I did not fetch it, so STPA definitions in this note follow the
  repository's prompts and the existing in-repo review.
- The main-thread investigation reads representative producer and consumer
  source and prompts, but does not perform a complete audit or measure current
  run quality. Recommendations remain untested.
- No report prototype, prompt experiment, new validator, or UI implementation
  accompanies this investigation.

## Sources examined

Repository at `6daf9067fabdd9226da69d5109934504e3167ef7` (read in full unless
marked partial):

- `README.md`, `LICENSE`, `.gitignore`, `jest.config.cjs`
- `src/extension.ts` (lines 40-918 and 1087-1126, 1600-1839; rest searched)
- `src/aiEdit.ts` (lines 440-640, 900-1100, 1340-1829; rest searched)
- `src/step1Validation.ts`, `src/guidedRecovery.ts`, `src/validator.ts`,
  `src/aiQuickFix.ts`, `src/csExtract.ts`
- `tests/utils/llmMock.ts`, `tests/utils/consistencyAssertions.ts`,
  `tests/unit/prompts.test.ts`, `tests/unit/step1Validation.test.ts`,
  `tests/integration/guidedSnapshots.test.ts`,
  `tests/fixtures/system_descriptions/medical_infusion_pump.txt`
- Tree listing of `main`, `master`, and `brachi-import`; `brachi-import`
  files `app.py`, `stpa_agent.py`, `load_and_embed.py`, `requirements.txt`

Local Asago files:

- `CLAUDE.md`, `config/projects.yaml`, `docs/orchestration-design.md`,
  `docs/scoring.md`, `docs/qualification.md`, `README.md`,
  `docs/history/2026-10-02-handoff.md`,
  `docs/history/2026-09-29-stpa-review/synthesis.md` (first 80 lines)
- Producer `docs/architecture/overview.md`,
  `docs/architecture/model-facing-interfaces.md`,
  `stpa/models/control_structure.py:910-966`,
  `stpa/system_model/loss_analysis_gates.py:400-599`,
  `stpa/infra/prompt_preflight.py:1-130`,
  `stpa/threat_enum/slot_creation.py:95-141`,
  `stpa/obligation_aware/context_coverage.py:1-240`,
  `tests/stpa/test_control_context_tables.py`
- Producer prompt templates `_uca_method.j2`, `_stpa_control_loop.j2`,
  `_source_limited_reply.j2`, `synthesis_ica_system.j2`,
  `synthesis_ica_user.j2`, `ica_hazard_verification_system.j2`,
  `critic_system.j2`, `stage1a_stated_rule_mapping_system.j2`
- Consumer README (primary workflow, corrections, controls) and
  `src/asago_artifact_generator/authoring/review.py:1-180`

Producer source paths above are under `src/asago_scenario_generator/`.
No application code changes in this investigation. Validation consists of
checking the note's source references, Markdown structure, and working-tree
scope. Python tests, live models, and the external build are not run.
