Run a small, isolated experiment to determine whether enabling thinking improves
our existing artifact-authoring outputs. This is a quick comparison, not a product
change or a hardening mission.

Follow:
`/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/docs/development/designs/thinking-comparison-2026-09-20/spec.md`

Authorize **12 new private-model requests**, separately counted from the active
correction/reviewer mission: O03 planning, O04 planning and G07 detector authoring;
two responses per context with thinking off and two with thinking on. Exact saved
request paths, frozen consumer revision and the interleaved schedule are in the spec.
Use the configured private endpoint and `gemma-4-26b-a4b-it`.

Send `chat_template_kwargs: {enable_thinking: false}` for control and the identical
body with `true` for treatment. Preserve saved message strings and use the same
temperature 0.0, 8,192 completion cap and 600-second total request deadline for both.
Verify the actual outbound body locally. No retries, correction calls, model-review
calls or paid readiness probe. Record whether thinking is observable; historical
requests omitted the setting, so historical thinking is unknown, not proven off.

The consumer worktree is being edited by another mission. Use a frozen scratch
checkout and separate evidence directory; do not edit its code, shared model profile,
saved packages or budget. Prepare/evaluate independently; avoid overlapping live
requests on the shared endpoint when its existing ledger makes that observable.
Do not interrupt the other mission or build coordination infrastructure.

Use existing code checks and isolated Docker controls. Review final outputs against
the small frozen rubric before revealing arm labels. Compare usable plans/detectors,
concrete semantic defects, latency, tokens and truncation. Preserve raw responses
and any separately returned reasoning locally; judge the final output, not the
apparent sophistication of its thinking. Consumer parsing uses final content only.

Make no producer generation, target/setup/Garak calls, runtime judgments, production
changes or benchmark claims. Stop on an endpoint/transport failure without retries;
preserve partial results. Invalid model outputs consume their slot and stay in the
comparison. No broad suites or new interface redesigns are needed.

Deliver the short comparison table, actual examples, costs and a recommendation:
whether thinking looks worth adopting, helps only a particular stage, shows no
benefit, or remains inconclusive. Do not implement adoption or expand the experiment.
