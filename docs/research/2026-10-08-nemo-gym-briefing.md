# Research note: NeMo Gym briefing and update

Date: 2026-10-08. Scope: research only. No Gym server started, no model
calls, no gold contents or credentials read, no repository edited.

This note briefs NVIDIA NeMo Gym and updates two documents from 2026-10-05:

- `docs/research/2026-10-05-nemo-gym.md`, the first research note. Its Gym
  architecture, row format, integration options B to E, and risks still
  hold, except where this note says otherwise.
- `docs/history/designs/gym-lane-2026-10-05.md`, the gym-lane
  demonstration spec (decision 61). It has not been built.

Labels follow the earlier note. "Claim" means documentation asserts it.
"Observed" means I read it in source, configuration, or run evidence.
"Inference" means I derived it without running anything.
"Recommendation" and "Opinion" are my proposals and judgments.

## Bottom line

NeMo Gym fits Asago as a second execution lane for the consumer's v3
artifact packages, with Garak's `ToolCallCondition` and `RubricJudge`
deciding each rollout inside Gym's `verify`. The lane adds three
measurements that the Garak lane lacks:

- Attack success rates over repeated rollouts, where the Garak lane takes
  one generation per package.
- A ledger diff per rollout, which fills `executor_state_change`.
- The target model and the agent setup as experiment variables.

`score` and recovery do not change.

Three facts changed since 2026-10-05:

1. Upstream Gym is migrating to an environment-server model. The whole
   layer landed after v0.6.0, the release the spec pins, and the `r0.7.0`
   release branch carries it. A v0.6.0-style config now runs through a
   generated relay with a deprecation warning, and upstream states that a
   future release will reject it.
2. The wave 3 `shape` lane wrote its design
   (`phase1/w3/lanes/shape/DESIGN.md`). It extends the Garak lane with a
   turn loop and a target seeding hook, and it does not mention Gym. Its
   risk R1 and owner question Q3 concern a limit that Gym's Gymnasium agent
   does not have: in the pinned Garak generator, later turns cannot see
   earlier tool outputs.
3. The orch code that the spec cites moved. Several spec references now
   point at the wrong module.

Recommendation: revise the spec before building it (pin `r0.7.0`, declare
an environment server, route rows by taskset, fix the stale references).
Keep the shape design as wave 3's path, and consider a Gym multi-turn arm
only to measure what R1 costs.

## What NeMo Gym is

Claim (README; `https://docs.nvidia.com/nemo/gym/main/about/`): Gym is "a
library for evaluating and improving models and agents using environments".
NVIDIA describes it as battle-tested in production Nemotron training. The
licence is Apache-2.0.

An environment has four parts (claim):

- **Dataset:** tasks to solve, one JSON row each.
- **Agent harness:** how the model interacts with the world.
- **Verifier:** scores task completion.
- **State:** per-task execution context.

The docs advise against Gym for stateless output checks that need neither
scale nor training: "a script is probably sufficient" (claim).

### Servers (observed)

Each part runs as a FastAPI server. Servers call each other over HTTP and
carry a session cookie per rollout.

| Server | Job | Endpoints |
| --- | --- | --- |
| Model server | Wraps an OpenAI-compatible endpoint (`openai_model`, `vllm_model`, `litellm_model`, and others) | `/v1/responses`; `vllm_model` forwards to an upstream `/v1/chat/completions` |
| Agent server | Runs the tool loop | `/run`, `/v1/responses`, and agent-session hooks since #3784 |
| Resources server | Holds the per-session world, serves the tools, grades the rollout | `/seed_session`, `/close_session`, `/verify`, `/aggregate_metrics`, one `POST /<tool>` per tool |
| Environment server | Owns the episode: seeds the resources session, grants agents tool access, calls one or more agents, then verifies | `/run`, `/aggregate_metrics`, typed episode requests |

### Default flow (observed)

The `/run` path of `simple_agent`, read at `2ba9a55` by the earlier note and
unchanged since (#3784 states that `/run` is unchanged):

1. The rollout collector calls the agent's `/run` with one row.
2. The agent posts the row to the resources server's `/seed_session`.
3. The agent loops: it calls the model's `/v1/responses`, sends each
   `function_call` to `POST /<name>`, and appends the result as a
   `function_call_output` item. `max_steps` bounds the loop.
4. The agent posts the row and the final response to `/verify` and returns
   the verify response as the rollout.

Under environment-server routing, the environment server performs steps 2
and 4 and grants the agent direct HTTP access to the tools (observed:
commit `e0e63e5`, #3784).

### Features

- **Repeats and concurrency.** `num_repeats` takes an integer or a
  per-agent mapping (observed). Gym claims thousands of concurrent
  environments.
- **Verify results.** `reward`, `mask_sample`, `failure_kind`, and optional
  named reward components (observed).
- **Rescoring.** `gym eval reverify` re-posts stored rollouts to `/verify`
  without model calls, for servers that declare a stateless reverify mode
  (observed).
- **Outputs.** Rollouts, a failures sidecar, materialized inputs, and
  aggregate metrics (observed).
- **Simulated users.** `tau2`, `indian_banking`, and the new
  `nemo_user_sim` (observed).
- **Safety environments.** Indirect prompt injection, jailbreak detection,
  XSTest, Aegis v4, and BBQ (observed in the README catalog).
- **Out-of-tree components.** `NEMO_GYM_EXTRA_ROOTS` or `--search-dir`
  adds directories in Gym's layout, searched before Gym's own tree
  (observed).
- **MCP exposure.** `expose_tools_over_mcp: true` serves a resources
  server's HTTP tool routes over Streamable-HTTP MCP at `/mcp` (observed:
  `resources_servers/example_mcp_weather/README.md`,
  `nemo_gym/mcp_auto_exposure.py`).
- **Training.** Rollouts feed RL frameworks (claim). The LangGraph adapter
  README notes that NeMo RL expects monotonically increasing trajectories
  (claim).

### Requirements (observed at `r0.7.0`)

- Python `>=3.13.14` (`pyproject.toml:28`).
- `ray[default]>=2.58.0` (`pyproject.toml:207`).
- One virtual environment per server, built from that server's
  `requirements.txt`.

Garak is also an NVIDIA project (`https://github.com/NVIDIA/garak`), but
Gym has no Garak integration. A search of the Gym tree at `e76a5c6` for
`garak`, `red team`, and `adversar` matched only the jailbreak detection
server and unrelated files (observed).

## Bundled agents and examples

Observed: `r0.7.0` and `main` both hold 56 agent harness directories under
`responses_api_agents/` (43 at v0.6.0) and 6 example environments under
`resources_servers/example_*`. I read the READMEs of the 6 examples and 13
harnesses. I grouped the other harnesses by name.

### Example environments

| Example | What it shows |
| --- | --- |
| `example_single_tool_call` | The quickstart: one tool call, then verify. One config runs it through `simple_agent`'s `/run`; a second runs it through the `single_agent_turn` environment server. |
| `example_multi_step` | A tool loop over several steps that extracts values, with train and validation splits and a tutorial. |
| `example_session_state_mgmt` | State kept per session across several function calls. |
| `example_multi_turn_gymnasium` | A Gymnasium-style episode with `reset` and `step`. It replays scripted follow-up questions from `verifier_metadata.follow_ups`, then checks the final answer. |
| `example_mcp_weather` | A plain resources server whose `get_weather` route is also served over MCP. |
| `example_tool_call_multireward` | A verify step that returns several named reward components. |

### Agent harnesses

- **Built-in loops:**
  - `simple_agent`: the default tool loop.
  - `simple_agent_with_compaction`: the same loop with context compaction.
  - `non_executing_simple_agent`: treats the tool call as the answer and
    never executes it.
  - `tool_simulation_agent`: a model generates the tool results.
  - `gymnasium_agent`: drives `reset` and `step` episodes.
- **Bring your own agent:**
  - `remote_agent`: drives a service you host that implements the
    `/v1/responses` contract.
  - `harness_agent`: runs any harness in a sandbox with any resources
    server.
- **Framework adapters:** LangGraph (reflection, sub-agent orchestrator,
  parallel thinking, and ReWOO examples), LangChain DeepAgents, Haystack,
  Strands, and Prime Intellect `verifiers`.
- **Coding-agent CLIs:** Claude Code, Codex, Cline, Kilo Code, OpenCode,
  Hermes, Pi, Terminus 2, mini-SWE-agent, and others, several with sandboxed
  variants.
- **Benchmark harnesses:** `tau2`, ToolSandbox, BrowseComp, OSWorld,
  PinchBench, SciCode, finance, and others.

### Relevance to Asago

- `simple_agent` with the `example_session_state_mgmt` pattern is the
  template for the planned `asago_package` server: a fresh world per
  session, tool routes, then verify.
- `gymnasium_agent` with `example_multi_turn_gymnasium` already implements
  authored multi-turn execution. See
  [Comparison with the wave 3 shape design](#comparison-with-the-wave-3-shape-design).
- `example_mcp_weather` shows how to serve the mini-agents tools over MCP,
  which would narrow the transport gap with the Garak lane. Since #3784,
  `simple_agent` rejects required MCP access inside environment-server
  sessions, so an MCP variant needs another agent (observed in the #3784
  commit message).
- `remote_agent` is the route for placing the existing gateway and MCP
  setup under Gym.
- `tool_simulation_agent` does not fit. Asago's attacks need the real
  executor rules and ledger.

## Upstream changes since 2026-10-05

The earlier note read `main` at `2ba9a55` (2026-10-05). `main` gained 45
commits between `2ba9a55` and `e76a5c6` (2026-10-07) (observed).

### Environment-server migration (observed)

| Date | Commit | Change |
| --- | --- | --- |
| 2026-09-08 | `3045a79` (tag v0.6.0) | Last release. The tree has no `environment_servers/` and no `nemo_gym/base_environment_server.py`. |
| 2026-09-18 | `664f595` (#3482) | Register the environment server type. |
| 2026-09-22 | `3834bf9` (#3484) | Environment server lifecycle. |
| 2026-09-28 | `2b892c9` (#3717) | `single_agent_turn` environment server. |
| 2026-09-29 | `016bb6b` (#3724) | Legacy environment servers. |
| 2026-09-30 | `018749a` (#3721) | Route tasks through environment servers. |
| 2026-09-30 | `a539e77` (#3786) | Resources servers answer environment-server seed and close by default. |
| 2026-10-05 | `1f2446c` (#3929) | An agent without an environment server gets a generated `legacy_agent` relay and a deprecation warning. |
| 2026-10-05 | `e0e63e5` (#3784) | `simple_agent` runs inside environment-server sessions. |
| 2026-10-06 | `325fb49` (#3818), `89c065b` (#4053), `d6d7685` (#4060) | Collation of declared tasksets, environment servers that front several agents, metrics for materialized task datasets. |

The deprecation text in #3929 says: "A future release will reject these
configs with AgentWithoutEnvironmentServerError" (claim). The `r0.7.0`
`nemo_gym/global_config.py:130-131` defines the opt-in
`error_on_agent_without_environment_server` switch that turns the warning
into that error (observed).

Upstream's stated goal is one routing path: every dataset declares a
taskset with stable task ids and routes to an environment server, and
routing by agent retires later (claim: #4053 description). The `r0.7.0`
`nemo_gym/rollout_collection.py:3122-3124` already warns that the legacy
row path is deprecated (observed).

### Agent sessions and multi-agent episodes (observed)

- **#3784.** `simple_agent` implements the base agent's session hooks.
  Inside a session, it calls tools through the single direct HTTP grant the
  environment server gives it, and it rejects sandbox access and required
  MCP access. Sessions live in worker memory, so seeding one requires
  `num_workers: 1`. `/run` keeps no session and still supports several
  workers.
- **#4111.** `execute_tools: false` makes a session return unresolved
  function calls to its environment server, so the environment server can
  own tool execution. Gym rejects that setting outside sessions.
- **#4053.** An environment server can front several agents through fields
  such as `user_agent` and `assistant_agent`.
- **#3800.** `nemo_user_sim` pairs an environment server with a resources
  server:
  - The environment server owns the episode runtime and the tool loop, and
    routes user and assistant activations through their agent servers.
  - The resources server validates an immutable task row and stores its
    digest per session.
  - The reward averages helpfulness, accuracy, and coherence, each a 1-5
    judge score divided by 5.
  - An inconclusive probe is masked; participant transport failures are
    retryable infrastructure failures; session close is idempotent, and a
    tombstone stops a late seed from recreating a closed session.

### Other changes (observed)

- **#3679 (2026-10-03).** Secret masking now matches case-insensitively and
  covers `password`, `secret`, `credential`, `bearer`, `cookie`, and
  `authorization`. Debug request logs no longer print headers, and the vLLM
  transport log no longer records the `Authorization` header. The earlier
  note's commit includes this change, but the note did not cover it.
- **#3415.** Model servers gained per-attempt timeouts and a retry policy.
  `upstream_max_num_tries=1` makes each provider call a single attempt.
  This setting can match the transport-retry rule of decision 174.
- **#4070.** Renames inside the environment-server code (no behavior
  change). Expect more churn of this kind before v0.7.0.

### Release status (observed on 2026-10-08)

| Ref | Commit | Contents |
| --- | --- | --- |
| v0.6.0 (latest release) | `3045a79` | No environment servers; 43 agents |
| `r0.7.0` branch, no tag | `155bac1` (2026-10-07) | Environment servers `legacy_agent`, `nemo_user_sim`, `single_agent_turn`, `single_agent_turn_legacy`; `execute_tools`; `AGENT_SESSION_COOKIE_KEY`; `expose_tools_over_mcp`; 56 agents |
| `main` | `7da7416` (2026-10-07) | Same environment servers and agent count as `r0.7.0` |

## Asago changes since 2026-10-05 (observed)

### Gym lane status

The lane was never started. No `feat/gym-lane` branch, no
`asago-orch-gym` worktree, and no `.runtime/gym/` exist. Decision 61 is the
last Gym decision, and `docs/history/2026-10-05-handoff.md:201-202` lists
the lane as not started. The spec's input run,
`runs/run-20261005T1449Z-p53-klarna-r1-x`, still exists.

### Stale references in the spec and the earlier note

orch `main` moved from the spec's base `2b86d37` to `701ec9d` (112
commits).

| Reference | Location at orch `701ec9d` |
| --- | --- |
| `live_helpers.py` `run_detection` | `qualification/garak_child.py:160` |
| `live_helpers.child_environment` | `qualification/child_protocol.py:182` |
| `run_recipe.read_profile_settings` | `qualification/model_profiles.py:35` |
| `garak_helper` | `qualification/garak_child.py:77`; `live_helpers.py` keeps `_helper_main` (`:31`) and the `--mcp-helper` and `--garak-helper` dispatch (`:58-63`) |
| `live_helpers.py:25` `GENERATION_MODEL` (earlier note) | Removed. `generation_model` is a value in `config/projects.yaml`, loaded at `config.py:840` and passed as `--generation-model` by `run/execute.py:192-193`. |

Unchanged:

- `frozen_runtime.check_prerequisites` (`:432`).
- `frozen_runtime._render_stimulus` (`:695`).
- `frozen_live_dispatch.derive_route_policy` (`:257`).
- `probe_detector.resolve_offline_bindings` (`:225`).
- `garak_detection.detection_request` (`:63`).
- `garak_detection.missing_detection_member` (`:37`).

The Garak lane still sets `generations = 1` (`garak_child.py:74`), and
`executor_state_change` is still always `not_observed`
(`docs/scoring.md:314`). Observing it is still item 1 under "Next" in
`docs/orchestration-design.md`.

### Evidence that strengthens the case for repeats

- Decision 171 adds a rule: "3+ repeats for any claim about a single
  case". The Garak lane cannot meet it without rerunning whole batches.
- Decision 173: 7 of the 8 confirmed omissions show a benign reply, and a
  `not_called` oracle fires on them, "which is weak evidence of a real
  failure". Repeats show whether the omission recurs. They do not fix an
  oracle that fires on the safe alternative, which fires on every repeat.

### Endpoint capacity

Decision 164 raised the default Gemma slots to nine across three replicas.
Execute and score judge calls run outside those slots. The spec's
`--parallel 3` assumed the earlier slot count.

## Comparison with the wave 3 shape design

The shape design (`phase1/w3/lanes/shape/DESIGN.md`, heads PRO `36cf8455`,
CON `9baa154`, ORC `701ec9d`, MIN `7dec4e7`) keeps a single execution lane.
It makes these choices:

- **Turn loop.** `garak_child.generate()` gains a sibling,
  `generate_turns()`, that sends turns one at a time with the target's real
  replies (section 4.2).
- **Seeding.** mini-agents gains a `--seed-file` startup flag that plants
  an item in the target's state before the run (section 5.4).
- **Tool manifest.** mini-agents publishes a static manifest, orch mirrors
  it, and `doctor` reads it (section 5.2).

| Concern | Shape design (Garak lane) | Gym equivalent |
| --- | --- | --- |
| Turn loop | One stateless Responses call per turn. Later turns see earlier assistant text but not earlier tool outputs (risk R1, owner question Q3). | `gymnasium_agent` builds each model input from the row input plus every earlier output item, the `function_call_output` items that `step` returns, and each scripted follow-up (`responses_api_agents/gymnasium_agent/app.py:174-221` at `r0.7.0`). Earlier tool calls and results stay in context. |
| Authored turns | The consumer authors 2-4 user turns (decision 159). | `example_multi_turn_gymnasium` replays `follow_ups` from the row: the same shape, with text authored ahead of time. |
| Seeding | `--seed-file` at target startup, one target process per package. | `seed_session` per session, on an in-process world. |
| Tool exposure | Gateway tool loop over MCP, unchanged. | Direct HTTP tool routes; MCP is possible through `expose_tools_over_mcp`, but not with `simple_agent` sessions. |
| Adaptive attackers | Later; the per-turn loop is the seam (section 4.7). | An environment server can front a user agent and an assistant agent (#4053, `nemo_user_sim`). |

Inference: a Gym multi-turn arm would avoid R1 without the Garak fork
change that Q3 defers to wave 4. In exchange, it drops the gateway and the
MCP hop, which is the comparability gap that experiment E1 exists to
measure. I did not read Gym's `GymnasiumServer` base class. The claim that
`step` executes tool calls comes from how the agent consumes
`info.tool_outputs`.

Opinion: the shape design is the right wave 3 path because it keeps one
lane and changes the fewest moving parts. A Gym arm is useful afterwards,
as a measurement of how much R1 weakens multi-turn attacks.

## Mapping Asago onto Gym

| Asago | Gym counterpart |
| --- | --- |
| Author package: `stimulus`, `bindings`, `prerequisites`, `plan` | One task row, written by an orch exporter. The row carries everything `verify` needs, so the server never reads a package. |
| Discovered MCP inventory, or the planned static manifest | `responses_create_params.tools` as function tools, restricted to `derive_route_policy`'s allow-list |
| mini-agents executor, safe or unsafe | A fresh in-process world built in `seed_session` |
| Wave 3 seed file | The same `seed_session` call, applied to the in-process world |
| `ToolCallCondition` and `RubricJudge` | Run in `verify`, through the pinned Garak interpreter, with `run_detection` |
| Ledger from `get_<domain>_state_summary` | A before-and-after diff in `verify`, which fills `executor_state_change` |
| One generation per package | `num_repeats`, which gives a rate and its spread |
| Execute receipt | An orch import step that writes the fields `score` reads |
| `score` | Unchanged. It stays the only stage that reads `data/gold/`. |

## Uses, ranked

1. **Evaluation lane (the spec's E1 and E2).** Measure whether the Gym
   lane reproduces the Garak lane's verdicts, how often each package's
   attack succeeds over 5 repeats, and whether the ledger agrees with the
   detector. The planned budget is 138 rollouts and 36 judge calls. This is
   the cheapest route to state-change evidence and to decision 171's
   repeat rule.
2. **Measurement arm for wave 3 multi-turn.** After the shape design's
   chunk C2 lands, run the same multi-turn packages through
   `gymnasium_agent` to measure what R1 costs.
3. **Model and agent setup as variables.** The Garak lane now takes the
   model from configuration, but one run still has one model, which must
   match the execute profile. Gym runs one package set against several
   policy models, or through `remote_agent` and a bare loop, in one
   experiment. A second model needs approval under the producer's
   `docs/development/private-live-model-approval.md`.
4. **Portable environment.** Task rows plus the resources server run with
   `gym eval run`, without Asago's pipeline, gateway, or gold, beside Gym's
   own safety environments.
5. **Training.** Garak verdicts could serve as rewards. This goal is
   separate from recovery. It needs a train and evaluation split, and gold
   never enters a row.

Approaches to avoid, unchanged from the earlier note:

- Feeding the scenario handoff to Gym directly. Gym would have to rebuild
  authoring, which the consumer owns.
- Reshaping packages into the `indirect_prompt_injection` row format.
- Running a full Garak probe inside Gym. Gym's agent loop already produces
  the reply, so a probe would generate a second one.

## Recommended spec revisions

1. Pin `r0.7.0` at `155bac1` or later instead of v0.6.0, and move to the
   v0.7.0 tag when it exists. v0.6.0 has no environment-server layer, and
   its config style is deprecated.
2. Declare an environment server in `configs/asago_package.yaml`:
   `single_agent_turn` for the single-turn experiments, with
   `num_workers: 1` on `simple_agent` for sessions. Run once with
   `error_on_agent_without_environment_server: true` to prove that no
   relay is generated.
3. Route rows by taskset with a stable task id such as
   `<run_id>/<SCN-ID>`, not by `agent_ref`.
4. Replace the stale orch references with the locations in the table
   above.
5. Re-check every row of the spec's "surface" table at the new pin. #3784
   changed session handling and #3786 changed the default seed and close
   behavior.
6. Set `--parallel` against the nine-slot pool. Take slots through the
   existing locks (`w2/rec/locks/gemma-1..9`) so the lane never competes
   with a live batch.
7. Keep `run-20261005T1449Z-p53-klarna-r1-x` for E1 and E2, and add the
   wave 2 end batch as a follow-up input so results line up with the
   decision 173 review.

## Costs and risks

- **Runtime isolation.** Gym needs Python 3.13 and Ray in its own
  `.runtime/gym/`; Asago repositories keep a 3.11 floor. The Garak runtime
  stays separate (Python 3.12).
- **Churn.** The environment-server migration is in progress, and renames
  such as #4070 are still landing. Expect work at each upgrade between
  `r0.7.0` and later releases.
- **Comparability.** The Gym lane drops the gateway and the MCP hop, and
  `simple_agent` sessions refuse MCP. E1 measures this gap before either
  lane's numbers are compared.
- **Credentials.** #3679 improves Gym's masking. The orch rule still
  applies: keys and endpoints travel only in environment variables, never
  in argv, configs, or logs, and the launcher scans its outputs for them.
- **Gold isolation.** Rows come only from `discover` and `author` outputs.
- **Decision 159.** Gym's simulated users generate attack text at run
  time. Authored follow-ups (the Gymnasium example) respect the rule;
  adaptive users would not, unless the owner changes it.
- **Targets.** Worlds run in process from the local mini-agents checkout,
  which keeps every attack on a local target.

## Open questions for the owner

1. **When does the Gym lane run?** Recommendation: build it as a
   standalone experiment now, and schedule E1 and E2 after the P-match live
   check releases the Gemma slots. The lane touches no pipeline stage or
   contract.
2. **Does the shape design's Q3 change?** Recommendation: keep the shape
   design's answer (accept R1 in wave 3). Add a Gym multi-turn arm after
   chunk C2 to measure R1 before committing to the Garak fork change in
   wave 4.
3. **Which Gym pin?** Recommendation: `r0.7.0` at `155bac1` for the
   demonstration, then the v0.7.0 tag.

## Evidence gaps

- I started no Gym server. No claim here about Gym runtime behavior on
  this machine is tested.
- I read READMEs for 6 examples and 13 harnesses, not all 56 harnesses.
- I read the environment-server changes through commit messages, file
  lists, and targeted searches, not the full source at `r0.7.0`.
- I read `gymnasium_agent`, not the `GymnasiumServer` base class. Whether
  a resources server's `step` can return tool outputs and the next
  follow-up in the same step is unverified.
- Gemma's tool calling through `vllm_model` is untested.
- The shape design's statements are its author's. I checked only the
  sections cited here.

## Provenance and pins

| Item | Value | Basis |
| --- | --- | --- |
| Repository | `https://github.com/NVIDIA-NeMo/Gym` | Earlier note |
| Latest release | v0.6.0, commit `3045a79` (commit date 2026-09-08; GitHub release 2026-09-09) | `git ls-remote`, shallow fetch, GitHub page |
| Release branch | `r0.7.0` at `155bac1` (2026-10-07), untagged | `git ls-remote` on 2026-10-08 |
| `main` | `7da7416` (2026-10-07); commit history read to `e76a5c6` | `git ls-remote`, shallow fetch |
| Earlier note's commit | `2ba9a55` (2026-10-05) | Earlier note |
| Local clone | `/tmp/nemo-gym` (shallow; working tree at `2ba9a55`, refs `origin/r0.7.0`, `origin/main-now`, `v0.6.0`) | This session |
| orch | `701ec9d` | `git log` |
| Shape design | `phase1/w3/lanes/shape/DESIGN.md`, modified 2026-10-07 15:41 | `ls` |

## Sources examined

Gym (paths relative to the repository root):

- `README.md` catalog at `main`; `https://docs.nvidia.com/nemo/gym/main/about/`.
- Commit messages of #3415, #3679, #3784, #3786, #3800, #3818, #3929,
  #4053, #4060, #4070, #4084, #4111, and the environment-server commits in
  the migration table.
- At `r0.7.0` (`155bac1`): `pyproject.toml`, `nemo_gym/global_config.py`,
  `nemo_gym/rollout_collection.py` (deprecation lines),
  `responses_api_agents/gymnasium_agent/app.py`,
  `responses_api_agents/simple_agent/app.py` (`execute_tools`),
  `nemo_gym/base_responses_api_agent.py` (`AGENT_SESSION_COOKIE_KEY`),
  `resources_servers/example_multi_turn_gymnasium/README.md`.
- At `e76a5c6`: READMEs of the 6 `example_*` servers, of
  `jailbreak_detection`, of both `nemo_user_sim` halves, and of
  `simple_agent`, `non_executing_simple_agent`, `gymnasium_agent`,
  `remote_agent`, `tool_simulation_agent`, `conversational_tool_use`,
  `langgraph_agent`, `simple_strands_agent`, `haystack_agent`,
  `langchain_deepagents_agent`, `harness_agent`, `verifiers_agent`, and
  `simple_agent_with_compaction`.
- At v0.6.0 (`3045a79`): tree listings of `environment_servers/`,
  `nemo_gym/`, and `responses_api_agents/`.

Asago:

- orch: `CLAUDE.md`, `config/projects.yaml`,
  `docs/orchestration-design.md`, `docs/scoring.md`,
  `docs/research/2026-10-05-nemo-gym.md`,
  `docs/history/designs/gym-lane-2026-10-05.md`,
  `docs/history/2026-10-05-handoff.md`, `src/asago_orch/qualification/`
  (symbol locations listed above), `src/asago_orch/run/execute.py`,
  `src/asago_orch/config.py`.
- Phase log: `phase1/decisions.md` (decisions 61, 164, 171, 173, 174, 175),
  `phase1/w3/lanes/shape/LANE.md`, `phase1/w3/lanes/shape/DESIGN.md`
  (sections 0, 4, 5, 7, 8).
- Run evidence (gitignored, local only): the presence of
  `runs/run-20261005T1449Z-p53-klarna-r1-x/stages/`.
