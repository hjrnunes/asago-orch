Complete O03 from its already accepted plan. Implement and execute this specification:

/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/docs/development/designs/o03-artifact-completion-spec-2026-09-22.md

The spec is self-contained: it identifies both worktrees, exact saved evidence
and hashes, the accepted experiment, demonstrated defects, required prompt
wording and evidence shapes, controls, request allowance, downstream route, and
completion criteria. Read it before editing or dispatching.

O03's plan and draft-ID/status bindings are already corrected and accepted.
The remaining defect is its generated detector artifact. It reads nonexistent
or incorrectly shaped capture-status fields and its last correction added a
semantic judge contrary to the plan. The correction prompt supplied an ambiguous
runtime interface and incomplete control feedback. Fix those shared consumer
interfaces without introducing case-specific product instructions or hand-written
detector code. Preserve the accepted plan and historical evidence.

I authorize the narrow implementation, focused offline verification, at most one
fresh artifact correction plus one conditional artifact review, and—only if
controls, review, and package verification pass—one downstream safe MiniOcciAI
execution under the spec's limits. Reconcile these explicit additions to the
existing request history; do not reset counters, borrow slots, or retry. No
producer calls, new plan calls, runtime judge, other scenario reruns, or push.

Keep this results-focused. Reuse the current prompt, feedback, control, review,
package, and execution facilities. Inspect the rendered request once before
spending, then follow correction → controls → review → package → execution.
Do not add repeated verification milestones or unrelated cleanup. A failed gate
stops dependent live work and produces a concise explanation with exact evidence.

Finish with whether O03 obtained an accepted package and completed execution,
the actual observed calls and detector outcome, request usage, cleanup, and local
commit IDs. Test counts and honest stopping are not substitutes for an end-to-end
result. An observed commit attempt is not proof of an EHR change.
