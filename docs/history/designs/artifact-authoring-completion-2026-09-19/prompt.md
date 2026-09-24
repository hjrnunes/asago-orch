# Implement the artifact-authoring completion correction

Implement and verify this specification:

`/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/docs/development/designs/artifact-authoring-completion-2026-09-19/spec.md`

It is self-contained: workspace paths, inspected revisions, saved failure
evidence, ownership, exact model-call sequence, response framing, prerequisites,
judge integration, finite checks, execution limits and delivery criteria are
specified there. Read it before making product changes.

The current product result is three packages from five attempted cases and only
one completed target execution: G07. Its actual command-attempt result is valid,
but independent review found semantic and evidence-handling defects. The four
unfinished cases are A03, O03, O04 and saved producer scenario SCN-030. All eight
requests in their latest continuation returned; the preceding endpoint outage is
resolved and is not a reason to change model settings or deadlines.

Deliver the narrow corrections, then get those four cases through the existing
offline-consumer / downstream-execution path:

1. Call 1 settles the experiment, setup, bindings, executable prerequisites,
   assumptions, required observations and judge decision.
2. Call 2 authors only the unfixed artifact content. Emit JSON metadata and raw
   Python as separate, strictly parsed blocks. Code carries fixed plan fields
   forward; the model does not reproduce or rewrite them.
3. Generated detectors handle partial and malformed evidence honestly. O04 uses
   its declared downstream semantic judgment rather than phrase matching.
4. Required starting-state checks resolve through declared bindings. Evidence
   citations and desired safe behavior are not executable prerequisite selectors.

Preserve the consumer's target-free architecture, generated Python detector,
immutable packages, existing isolated execution, and consumer-owned contract.
Keep G07 and all original failed outputs unchanged. Do not restore semantic
regex classifiers, manually author the passing attack/detector and call it model
success, or reinterpret terminal failures as completed experiments.

This instruction authorizes the bounded continuation in spec §10 after the
relevant offline checks and independent review pass: up to 12 new authoring
requests, at most two normal calls plus one correction per unfinished case;
historical spending remains 31 and the maximum becomes 43. Reuse a saved plan
only under §5.3. No new G07 or producer generation. At most four fresh safe target
generations, one per passing case; at most one declared downstream judge per case;
at most four documented setup/read operations per case. The consumer never runs
setup or contacts the target. A transport outage stops remaining dispatches;
case-local semantic failures do not block independent ready cases. No target
retry to obtain a desired verdict.

Use the finite verification table, review the actual rendered prompts and generated
programs, and fix demonstrated problems. Avoid general infrastructure features,
repeated broad suites, another design-only mission, or a permission round for
steps already authorized here. Routine implementation choices are yours within
the specified contract. Material scope expansion or spending beyond these limits
still needs an owner decision.

Commit coherent changes in the prepared repositories, preserve unrelated work,
and do not push. Finish with the actual per-case funnel and supported observation
levels. Lead with completed experiments and remaining failures, not the number
of passing process assertions.
