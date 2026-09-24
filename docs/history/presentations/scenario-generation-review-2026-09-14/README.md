# Asago technical evidence presentation

Open `index.html` directly in a browser. It is self-contained: CSS, JavaScript, source excerpts and presentation content are embedded. No package installation, external font, network resource, telemetry, PDF or hosted service is required.

The local preview used for review is http://127.0.0.1:8767/ while its server is running. To restart from the producer root:

```bash
python3 -m http.server 8767 --bind 127.0.0.1 --directory docs/presentations/scenario-generation-review-2026-09-14
```

Use the chapter navigation or left/right keys. **Present** hides the navigation rail; **Exit present** restores it. Evidence panels expand in place. The page remains scrollable in both modes.

## Chapters

1. Historical best coverage
2. Scenario generator, artifact generator, runner and review responsibilities
3. Target-derived versus target-blind generation
4. Gold-set contents, provenance and evaluation roles
5. Recovery criteria and separate evaluation lanes
6. A complete over-refund test
7. Engineering progress across targets
8. Changes on both working branches from their local-main merge-bases
9. Current baselines and remaining limits
10. Proposed result-observation capability

## Evidence and review

Snapshot: 14 September 2026. Two workers independently researched the MiniKlarna and cross-target evidence; a third independently reviewed the finished claims. Parent review incorporated the OcciAI correction addendum, corrected the functional reference denominator and quotation, and checked the rendered report, navigation, evidence panel, presentation mode and browser error output.

The expanded responsibility, mode, gold, recovery and branch sections were independently checked against production code and reference files. Two additional workers verified the branch histories. Both comparisons use the current merge-base with local `main`; no remote fetch was performed. The expanded report was checked at 1280×720 for navigation, case inventory expansion, layout bounds and browser errors.

`provenance.json` records source hashes, branch revisions and static checks. The report is a presentation of saved judgments, not a new complete semantic adjudication of every historical draft. Source paths are embedded as provenance; opening them is not required to follow the presentation.

Historical best MiniKlarna v14 is distinguished from current baselines. The OcciAI representation improvement is not presented as isolated causal proof. No generated or compiled test is presented as an executed vulnerability. Runtime/result observation is a corrected design, not an implemented capability as of this snapshot.

No source run, benchmark, code, accepted input, or existing review was changed. No provider requests or target executions were made to build this presentation. Nothing was published externally.
