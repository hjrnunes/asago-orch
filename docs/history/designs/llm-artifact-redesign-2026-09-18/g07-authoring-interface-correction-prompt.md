# Correct the consumer authoring interface offline

Implement the bounded correction in:

`/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/docs/development/designs/llm-artifact-redesign-2026-09-18/g07-authoring-interface-correction-spec.md`

This is an implementation instruction for the current mission, not a request for another design-only phase. The specification contains the worktrees, inspected revisions, saved-response hashes, six concrete corrections and ten finite verification checks. Read it before changing the mission contract or assigning implementation work. Keep unrelated completed work and original run records intact.

The final G07 sequence reached an accepted plan. Its artifact response wrote Python under an unexpected `detector.evaluate` field and prose under `detector_source`; correction repeated the identical object. The existing validators reproduced both rejections offline. This is not evidence that G07 cannot be designed or that the model cannot produce Python. It is also not a usable detector: the emitted code treats missing tool observations as a negative finding and returns the wrong `evidence_refs` type.

Fix the interface as specified:

1. Give the model one complete, valid neutral artifact response with executable Python in `detector_source`, exact result types and real evidence examples. Exercise it through actual validators and isolated execution.
2. Preserve the full supplied operation inventory in Call 2. The saved request currently passes zero operations despite having seven available. Do not recover tool names by parsing plan prose.
3. Replace the correction prompt's repeated request/contracts and hex/base64 payloads with one original task, one readable failed response and all actionable findings. Preserve exact bytes separately in evidence storage.
4. Make reference-task prompts expose the semantic condition, safe behavior and facts, while keeping the exact gold stimulus and legacy oracle implementation in comparison evidence. Respect benchmark amendments and preserve native STPA handoff meaning.
5. Document unavailable/partial/complete observations and when structured code suffices versus when a downstream semantic judge is needed. Do not add semantic regex gates or a fixed detector menu.
6. Preserve two authoring stages, one shared correction and consumer isolation from all target/setup/runtime-judge access.

Use the existing real builders, validators and downstream evidence adapter. Complete C1–C6 and V1–V10 with focused tests, one bounded independent review and inspectable rendered prompts. Do not create a new hardening campaign or enlarge the acceptance matrix beyond this scope. Keep the source/output field set closed; do not auto-relocate historical code into a successful package.

Authorization is offline only: zero new authoring, judge, discovery, setup, target or Garak requests. Do not start target services, probe the private endpoint, switch provider/model or spend the remaining mission allowance. G07 remains closed/incomplete at 13 spent requests. Other live cases and the G07-first dependency are unchanged.

Commit the narrow source changes locally and deliver the correction report, rendered clean/scripted and saved-plan replay prompts, neutral example results, unchanged evidence hashes, and the before/after correction-size comparison. Label scripted fixtures and historical answer-exposed attempts accurately; passing offline checks does not establish improved live authoring or recovery.

Finish with a proposed, unexecuted next live invocation and its exact request count. Explain whether any earlier model output is reused and why that is valid given the reference-answer exposure and unnecessary judge in the saved plan. Wait for a separate owner decision before dispatch. No push, PR publication, collaborator messages or original-branch merge.
