# LLM-designed artifacts: clean restart from shared main

Prepared 2026-09-18. This package supplies a bounded closeout for the paused work and one implementation mission. It does not require another design-only mission. Product code has not been changed by this planning task.

## What to launch

1. Give the paused orchestrator [current-mission-closeout-prompt.md](current-mission-closeout-prompt.md). It closes records, not the unresolved product requirements; no live run or semantic-parser work remains authorized there.
2. Launch [implementation-prompt.md](implementation-prompt.md) against [implementation-spec.md](implementation-spec.md). It builds on current shared consumer main, gets generated detector code running on a gold case first, then covers the other targets and a functional case. Work can begin in the isolated worktrees while administrative closeout finishes; neither edits the other's checkout.

[Branch reconciliation and deletion decisions](branch-reconciliation.md) specify what to retain, replace and leave behind. [Coordination note](coordination-note.md) is a draft for the owner to share with the other contributor; nothing was sent externally.

## G07 authoring failure: bounded offline correction

When continuing the current mission after the 13-request G07 stop, use [the correction prompt](g07-authoring-interface-correction-prompt.md) and [its detailed specification](g07-authoring-interface-correction-spec.md). They address the inspected response-envelope, context-loss, correction-prompt, evidence-interface and gold-answer exposure defects. This correction authorizes no live calls and does not reopen G07 or change the mission's execution budget.

## Accepted consumer/execution separation

The consumer generates artifacts offline relative to the target. It uses two LLM authoring calls (experiment plan, then artifact/code), with one shared correction allowance. It receives supplied environment information and writes setup recipes/runtime bindings; it never accesses the target or runs attacks. Downstream tooling executes setup, resolves bindings, runs Garak and evaluates observations, including any declared runtime semantic judge. Spec sections 4–6 define the exact calls, prompt inputs/outputs and execution responsibilities; section 9 verifies generation without target access and execution without authoring access. The launch prompt carries the same requirements. The aggregate 16-call authoring budget is unchanged.

## Repository preparation already completed

Both consumer remotes were fetched. Shared `upstream/main` advanced from `28e3e04cec2fa006a939d0ad011d02721b31db7b` to `336bd2a04dd4d34e13b77f7f7932f66bf428fd6e`; fork `origin/main` remains at `28e3e04`. The unoccupied local `main` was fast-forwarded to shared main. No adaptive branch was merged or rebased.

Fresh implementation worktrees exist under:

`/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/.worktrees/llm-designed-artifacts/`

| Repository | Branch | Starting revision |
| --- | --- | --- |
| `asago-artifact-generator` | `codex/llm-designed-artifacts` | `336bd2a04dd4d34e13b77f7f7932f66bf428fd6e` |
| `asago-scenario-generator` | `codex/llm-artifact-integration` | `e3217d90c535a419944b2918256f985c133bb61a` |

The original checkouts, adaptive worktrees, branches and run evidence remain intact. Consumer shared main adds PR #5's dictionary-shaped `behavior_spec` extraction and native Gherkin preservation. That change is included automatically in the new base.

The inspected adaptive consumer has approximately 60,000 added file lines compared with its common base, including tests, contracts and documentation. Rebuilding on main avoids importing that stack merely to delete it later. This is a deliberate product cutover; preserving historical evidence does not require preserving historical execution APIs in the new implementation.

## Independent inspection records

- [Paused mission, remaining work and cleanup](evidence/mission-closeout-inspection.md)
- [Consumer branch inventory and dependency traps](evidence/consumer-cleanup-inspection.md)
- [Runtime observations and gold-case inputs](evidence/runtime-gold-inspection.md)

These are dated inspection snapshots, not additional acceptance contracts. Where they offer broader suggestions, the implementation specification's bounded scope controls.
