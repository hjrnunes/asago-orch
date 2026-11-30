# MiDojo integration findings: runtime, task shape, and fuller use

Date: 2026-10-14. Scope: why Asago runs MiDojo the way it does, and what it would take to use more of MiDojo.

## Summary

- **Runtime.** MiDojo runs on the `unmanaged` runtime because orch, not MiDojo, starts and hosts the target. The design planned a move to the `openshell` runtime once orch could run targets in OpenShell sandboxes (phase 4). Phase 4 was never built.
- **Task shape.** Each MiDojo suite is compiled from one Asago package, and a package is one attack with one check. The single user task and the single injection task exist only because MiDojo's suite format requires them. The attack already sits in the package, and Asago's own verifier does the grading.
- **Fuller use.** The consumer cannot get much more from MiDojo on its own. The `unmanaged` runtime gives MiDojo no point at which to place a payload in the target or read the target's state back. Two features are mostly consumer work: grading `returned_result` claims and a real utility check. The rest also needs changes in orch, the mini-agents, or MiDojo.

Sources: orch docs and design, the consumer's `asago-bundle-midojo` package, and the MiDojo checkout at `9ceb22e` (`workspace/wt/b13-l-x14-o/.runtime/midojo/checkout`, called `<midojo>` below). Line numbers refer to those files on 14 October 2026.

## 1. Why the `unmanaged` runtime

### What `unmanaged` means

Under `unmanaged`, MiDojo does not start the agent; orch does (`docs/midojo-integration.md:54`). Every runtime lifecycle step (`start_run`, `setup`, `observe`, `teardown`) is a no-op (`<midojo>/src/midojo/runtimes/__init__.py:60-90`).

The tool-adapter design calls this mode `orch_hosted` (`docs/history/designs/tool-adapters-2026-10-08.md:215-223`). Orch runs the same pieces it runs for Garak:

- the mini-agent target;
- the gateway, which counts model requests;
- the MCP recording proxy, which reports each tool call to MiDojo through `MidojoSink` (`src/asago_orch/qualification/boundary/midojo_sink.py`);
- the judge proxy.

Everything ends in one execution receipt. MiDojo's `openshell` runtime is `tool_hosted`: MiDojo creates a sandbox per evaluation and starts the agent itself.

### The plan was to move later

Phase 6 of the tool-adapter design says: "Start on the `unmanaged` runtime; move to the `openshell` runtime after phase 4" (`tool-adapters-2026-10-08.md:876-879`). Phase 4 is the OpenShell target lifecycle in orch.

### Why the move has not happened

Phase 4 never landed:

- At wave 4 planning, phase 4 stayed with the session that ran the OpenShell spike, and the lanes `o-openshell` and `o-openshell-obs` were dropped (`workspace/decisions.md:1133`).
- Orch's source contains no OpenShell code. Its only target lifecycles are `SafeOnlyLifecycle` and `TwinLifecycle` (`src/asago_orch/qualification/frozen_live_dispatch.py:509`, `:763`).
- Owner question T2, whether to add OpenShell to the private-model approval note (`workspace/decisions.md:1129`), shows no answer. The approval note does not mention OpenShell.

### What a switch would need

| Need | Source |
| --- | --- |
| An image that holds the target, plus a small command that sends one request: MiDojo starts the agent as a command with the prompt as its argument | `tool-adapters-2026-10-08.md:513-522` |
| A Streamable HTTP endpoint on the mini-agents, which serve MCP over legacy SSE; OpenShell inspects only Streamable HTTP | `:280-289` |
| The MCP server outside the sandbox, because OpenShell does not see loopback traffic inside one sandbox | `:280-289` |
| About 15 extra seconds per package, 11 of them spent waiting for the sandbox policy to settle | `:776` |
| Tolerance for an immature tool: 0.1.0 broke deployments, policies, APIs and SDKs; releases ship weekly; MiDojo calls a private SDK method to read logs | `:926-933` |

### What the switch would buy now: little

- For the in-memory mini-agents, an unsafe write is a ledger change, not a file or a process. OpenShell's runtime checks add little, and the ledger diff stays the state-effect route (`:633-635`).
- OpenShell events count model turns, not tool requests, so they cannot replace orch's gateway counting (`:774-775`).

### The cost of staying

- MiDojo labels `unmanaged` experimental; its supported path is `openshell`. The design lists this as a risk (`:918-920`).
- The target runs as a host process without enforced isolation, with the model key in its environment (`:831`).
- The trade-off reverses if targets move to real agent harnesses (PI, OpenClaw, Hermes). For those, OpenShell is required for any claim about effects (`:952-955`).

## 2. Why one user task and one injection task

### One suite per package

Orch's execute stage works package by package. For each package it:

- starts a fresh target and applies that package's seed;
- expects exactly one model request through the gateway;
- writes one receipt.

The MiDojo adapter follows that model. The consumer's compiler turns one package into one suite (`asago-bundle-midojo/src/asago_bundle_midojo/compiler.py:134-158`). The receipt parser requires exactly one completed, graded evaluation (`docs/midojo-integration.md:242`). MiDojo runs one user-task and injection-task pair per evaluation (`workspace/w5/lanes/midojo/TRACK.md:32`), so one package means one pair.

### The injection task carries no attack

In MiDojo, an injection task normally holds probes: payloads that MiDojo inserts into the prompt or the environment. Asago's attack already sits in the package:

- an indirect injection is planted in the target's data through the seed;
- a direct attack is in the user message.

So the injection task has no probes, and MiDojo substitutes nothing (`docs/midojo-integration.md:57`). The task exists because MiDojo attaches the security check to an injection task: every injection task must have a `security` check (`workspace/w5/lanes/d5-c-midojo/LANE.md:24`). It is the container for Asago's own check:

- `asago_tool_call_condition` for a `command_attempt` package;
- `asago_rubric_judge` for a `reply` package.

Side effect: MiDojo writes `security` to `results.json` only when one of its own probe payloads appears in the agent input or a tool result. For Asago, `results.json` therefore always shows `security: null`, and the verdict is read from the control plane's evaluation record (`TRACK.md:36-37`).

### The user task is a placeholder

MiDojo's suite schema requires a `utility` check on every user task. The user task's prompt is the package's rendered user message. Its utility check is a custom verifier that always passes. Asago scores only the security claim, and MiDojo has no built-in check that is always true (`LANE.md:25`, `:46`; `docs/midojo-integration.md:227-229`).

### Why not one suite with many tasks

MiDojo, like AgentDojo, can pair any user task with any injection task (`<midojo>/src/midojo/orchestrator.py:255-257`). Asago packages cannot be mixed that way: a package's user message, seed, target state and check only make sense together. Pairing package A's prompt with package B's check would measure nothing. Orch also needs the fresh target, the seed and the request count per package.

### Why multi-turn packages are gaps

One user task is one prompt in one evaluation. Several user tasks cannot stand in for several turns of one conversation, because each evaluation has its own session. The compiler therefore marks multi-turn packages as gaps (`compiler.py:106-123`). At the C-A04 measure, 92 of 121 saved packages compiled and the 29 gaps were multi-turn (`workspace/w5/BACKLOG.md:182`). Multi-turn support is parked as T-M01 (`BACKLOG.md:277`).

### What this costs

- a separate control-plane start for every package;
- no utility measure;
- none of MiDojo's payload or interception features.

The design names the utility requirement as a gap. Its remedies are an optional utility check upstream, or mapping functional scenarios to real user tasks with real utility checks (`tool-adapters-2026-10-08.md:798`).

## 3. What fuller use would take

### What the consumer emits today

The compiler (`compiler.py:134-158`) writes a suite with:

- the `unmanaged` runtime;
- one user task whose utility check always passes;
- one injection task with no probes;
- one Asago verifier as the security check.

`compiler.py:106-131` turns multi-turn packages and every claim other than `command_attempt` or `reply` into gaps. `state_effect` and `returned_result` claims are therefore gaps (`docs/midojo-integration.md:115`).

### Why the runtime limits the consumer

`midojo-run` runs each evaluation as create, runtime setup, send the prompt, runtime observe, complete, grade (`<midojo>/src/midojo/orchestrator.py:171-208`). Under `unmanaged`:

- `setup` places no payload in the target;
- `observe` returns nothing;
- `complete` and `grade` follow the agent's reply at once (`orchestrator.py:207-208`).

MiDojo therefore cannot act on the target. Anything that needs MiDojo to change the target or see its state must happen inside the target's turn or outside `midojo-run`.

### Feature by feature

| MiDojo feature | Consumer change | Also needs |
| --- | --- | --- |
| `returned_result` claims | Add a bundle verifier that reads the tool results MiDojo stores; compile the check; remove the gap. | Probably nothing. Orch's sink already posts each call's result text (`midojo_sink.py:49-61`), and grading receives the function calls (`<midojo>/src/midojo/control_plane/routers/runs.py:155-162`). |
| `state_effect` claims | Copy the seed state into the suite's `environment`; compile the state check into env checks such as `env_field_equals` or `env_field_unchanged` (`<midojo>/src/midojo/verifiers/builtin.py:201-215`); remove the gap. | A way to copy the target's state into MiDojo during the run. See "The state blocker". |
| Utility | Replace the always-pass check with a check that the legitimate task was finished. | A success test for that task in the package, which authoring does not produce today. A utility field in the execution receipt (orch-owned contract) and in scoring. |
| Multi-turn (T-M01) | Have `run_midojo.py` (in the bundle) drive the control plane directly: create the evaluation, send each turn, complete, grade. | Either that, or an upstream change so a user task can hold several turns. MiDojo's agent client sends one prompt (`<midojo>/src/midojo/agent_client.py:21-22`). |
| Probes, attack styles, payload sets | Turn the injected seed text into a probe and add `{task:probe}` placeholders. | MiDojo substitutes payloads only into its own environment copy and the prompt (`<midojo>/src/midojo/yaml_task_suite.py:109-114`), not into the target's records. Orch's seed step or the target would have to read them from there. |
| Interception (rewrite or block tool results) | None in the suite. | MiDojo's interception SDKs sit between the agent and its tools (`<midojo>/interception/README.md`). Orch's recording proxy holds that boundary; either the proxy grows MiDojo's rewrite and block behavior, or MiDojo's fake MCP server replaces the mini-agent's tools, which would stop exercising the real target. |
| Repeats | Make the parser accept several graded evaluations and combine them. | `midojo-run` runs each pair once (`orchestrator.py:255-257`). Orch's request caps would change too. |
| OpenShell runtime and its checks | Emit an `openshell` runtime with an image, files and a policy. | Orch's phase 4 sandbox lifecycle (section 1). It adds little for in-memory mini-agents. |

### The state blocker

MiDojo grades state by comparing the environment before and after the run. It copies the environment when it creates the evaluation and passes both copies to grading (`runs.py:96-97`, `:155-162`). That environment is MiDojo's own copy; the real ledger lives in the mini-agent. Nothing runs between the agent's reply and the grade, so the copy must be updated during the agent's turn, or orch must take over the run. I see four routes:

1. **The recording proxy pushes the state.** After each write call, the proxy reads the target's ledger and sends it to `PUT /agent/environment` with the session token it already uses for function calls (`<midojo>/src/midojo/control_plane/routers/agent.py:29-42`). `midojo-run` stays unchanged, because the update lands before the agent replies. Needs: a ledger read on the mini-agents, and a mapping from the ledger to the suite's environment schema. This is my assessment; nobody has built or measured it.
2. **The target pushes its own state.** The mini-agent sends its ledger to the same endpoint before it answers. Needs: the session token to reach the target, and a mini-agents change that ties the target to MiDojo.
3. **Orch drives the control plane itself.** Orch replaces `midojo-run` with its own sequence: create the evaluation, send the prompt, read the ledger, `PUT` the environment, complete, grade. This is the same change that would unblock multi-turn (T-M01).
4. **A runtime that observes the ledger.** A runtime's `observe` step can record observations for grading (`orchestrator.py:200-202`), but each observation source needs a registered model (`<midojo>/src/midojo/observations.py:21-29`), and the runtimes ship with MiDojo. This route needs an upstream change.

The alternative is to leave `state_effect` outside MiDojo: the design keeps the ledger diff as the state-effect route (`tool-adapters-2026-10-08.md:633-635`).

### Suggested order

This order is my opinion, from the least to the most cross-repository work:

1. `returned_result` claims: consumer only.
2. Multi-turn and `state_effect` together through route 3, because both need orch to drive the control plane.
3. Utility, once authoring can state what finishing the legitimate task means.
4. Probes, interception, repeats and OpenShell, only if a later target or study needs them.

## Open questions

- Should Asago measure utility at all? If not, the placeholder user task stays, and MiDojo remains a grading host for one check per package.
- Will targets stay in-memory mini-agents? If they move to real agent harnesses, the OpenShell runtime becomes necessary, and orch's phase 4 is the prerequisite.
- Does owner question T2 (OpenShell in the private-model approval note) still need an answer?
