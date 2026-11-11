# asago-orch

`asago-orch` is the hub for the Asago scenario-evaluation pipeline. It runs
the configured stages in order, records each attempt, captures repository pins,
and reuses verified outputs from earlier runs.

Check the environment, a use case, and its target:

```bash
uv run asago-orch doctor --use-case airbnb
```

## Ownership

The hub owns pipeline order, stage selection, subprocess invocation, in-process
boundaries, run records, output reuse, and the execution and scoring seams.
Target start and stop live in `asago_orch.qualification` (`safe_lifecycle`,
`target_launch` and `run_recipe`), driven only by the target config's
`endpoint` block. The
`asago-scenario-generator` produces scenario meaning, the
`asago-artifact-generator` authors target-free artifacts, and `mini-agents`
provides the local evaluation targets. The orch-owned
`asago_orch.qualification` package provides discovery lifecycle and capture,
live package execution, and offline Garak detector probing. The producer retains
target scanning and the model-profile file.

The full pipeline is every stage the use case's inputs support:
`discover → generate → author → adapt → execute → evaluate`, then `score`
when the use case has a gold set. Gold scoring is development support, so
the plan includes `score` only when the use case has a gold set: a mapping
entry for its id in the `score` stage's `settings.gold_sets` in
`config/projects.yaml`. A missing `gold_sets`, an absent id, or a `null` entry
means no gold set. A mapping entry with `active: false` still counts: `score`
runs and reports the set as supplemental, without thresholds. Without a gold
set, the default run ends at `evaluate`. In `run.json`, `stages.score` is
`not_planned` and `not_planned.score` is `no_gold_set`, even when `--to` ends
the range earlier; other stages left out by range selection or an earlier
failure stay `not_attempted`. The run-level
observation `authored_test_recovery` reads `{"status": "no_gold_set"}`.
`--to score` or `--from score` for such a use case fails before any stage runs,
and the error names the use case.
A use case whose target is declared (an agent that is not built yet; see
Declared targets) runs `discover → generate → author → adapt → evaluate`:
`execute` and `score` are `not_planned`, `execute` with the reason
`declared_target`. Selecting `execute` for it fails before any stage runs,
naming the use case and the reason. A declared use case's default tools leave
out any tool whose compile needs a live target, such as MiDojo (see Declared
targets).
`discover` starts only the selected target through
`python -m asago_orch.qualification.run_recipe`, as its endpoint block says for
the `discover` stage, runs the producer-owned
`asago-target-scan`, and captures runtime context through
`python -m asago_orch.qualification.capture_runtime_context`; it then stops
the target. It writes discovery and capture evidence plus top-level
`execution-target-profile.json` and `runtime-context.json`; its model profiles
come from the producer-owned profiles file.
`author` fans out one consumer invocation per sorted
`scenarios/<SCN-ID>.yaml` handoff and requires its matching `.feature` file.
Before it invokes the consumer, `author` skips a handoff that cannot become an
artifact package and records it as a `skipped` item with a `skip_reason`: a
duplicate (`deduplication.status: duplicate`, which wins over every other
mark), an `analytical_only` observation, or a `command_attempt` whose tool-call
condition did not bind (`tool_call_condition_status.status` is not `bound`; a
handoff without that block counts as not bound). The last case records reason
`tool_call_condition_not_bound` and the stage log labels it
`not_authored:non_executable:tool_call_condition_not_bound`. A reply-claim
handoff is authored whatever its condition status, because the consumer
refuses only command attempts. A skipped item counts toward neither the
successes nor the failures.
`adapt` runs the selected tool's consumer adapter (`tools.<id>.adapter`)
once per author package and writes the tool's template to
`stages/adapt/output/<tool>/<SCN-ID>/`. A package the tool cannot express
becomes a `capability_gap` item: the stage still succeeds, `execute` runs
nothing for the package, and `run` prints the executed and gap counts.
Choose the tool with `--tool <id>` on `run` or `plan` (repeatable); without
it, `default_tools` in `config/projects.yaml` applies. The shipped default is
`[garak]`, so a run without `--tool` adapts and executes every package with
Garak alone. Garak's route has no OpenShell runtime, so an OpenShell run needs
`--tool midojo` (see below); either flag runs one tool alone. A run
that reuses adapt (`--from execute --reuse <run>`) without `--tool` selects the
tools the reused adapt record names instead, even when the configuration sets no
`default_tools`. Any other run
with neither a flag nor `default_tools` fails with `no tool selected`. `execute`
without `adapt` runs exactly one selected tool.
`execute` runs `python -m asago_orch.qualification.run_fresh_package_live`
once per (tool, author package) item against the selected target: package by
package in name order, each package's tools in selection order. It runs every
tool the adapt record names, each at its pinned revision (`tools.<id>`). The
launcher starts and stops the gateway and target itself, has the consumer
prepare the package against the target (setup, bindings, prerequisites, the
rendered stimulus; the Garak adapter's `instantiate` does it, and for any
other tool the launcher runs the consumer's preparation in the consumer's
interpreter), builds the tool's run from its adapt template (Garak's adapter
instantiates it for the target's `target.yaml`; MiDojo's compiled injection spec
is used as is; without `adapt`, the launcher compiles the package first), runs
the tool, and parses its output. A package the consumer cannot prepare ends its item
`incomplete` with the consumer's reason. Before the first item, execute writes
`stages/execute/output/manifest.json`, which lists every (tool, scenario) item
with its plan (`run`, `capability_gap` with the adapter's reason, or
`no_template`). Each item that runs writes
`stages/execute/output/<tool>/<SCN-ID>/`, with `execution-receipt.json`
(`execution-receipt-v2`) beside `receipt.json`; a capability gap starts nothing
and leaves no directory. Each tool's result for a scenario is `executed`,
`capability_gap`, `failed`, or `not_executed` (an item in the manifest with no
result, as in an interrupted stage); the result is `executed` only when the
tool's run completed, and a run that did not complete is `failed` with its
reason. The stage counts an item as executed when it produced a readable
`receipt.json`, whatever the detector outcome. An item
without one is an item failure; the remaining items still run, and the stage
fails with `failure.kind=item_run_failed` (see Run records). `summary.json` (v2)
counts
`packages`, `items`, and each tool's own counts in `counts_by_tool`.
`comparison.json` compares the tools' verdicts per scenario (`agree`,
`disagree`, `not_comparable`, `single_tool`, `no_verdict`) and never picks a
winner. Unresolved scenarios have no package directory and are not executed.
An execute output without `manifest.json` is the old single-tool layout,
`stages/execute/output/<SCN-ID>/`, and still reads. See
[Execute output](docs/qualification.md#execute-output).
`evaluate` is an in-process, gold-free stage that summarizes every package's
execution, one entry per tool, the tools' comparison, and condition grounding
in `stages/evaluate/output/evaluate.json` (`asago-orch-evaluate-v2`; v1
documents still read), and checks each package's oracle on its own examples
(`docs/scoring.md`). Score and the beyond-gold report read per-tool execution
and the comparison from it.
It makes no target call; only its `judge` setting contacts a model.
`doctor` checks the configured authority and mirror contract files and lock
digests, plus each configured tool's checkout revision, adapter executable, and
copy of the producer's locked tool-call-condition vectors
(`tools.<id>.condition_vectors`). It also fails when a repository's
interpreter lacks an optional extra declared under `extras` in
`config/projects.yaml`; run `uv sync --locked --extra <extra>` in that
repository to fix it.
`score` is an in-process hub stage and the only stage that reads `data/gold/`.
It runs only for a use case with a gold set.
It compares the run's author packages with the gold set that the `score`
stage's `settings.gold_sets` names for the use case,
probes each matched author package's oracle checks through
`python -m asago_orch.qualification.oracle_test_detector` in the consumer's
interpreter (after a preflight that imports the consumer's condition evaluator,
MiDojo's rubric judge `midojo_spec.rubric_judge` and the binding rules, so score
needs no `tools` entry), sends gold reply probes for response oracles to
MiDojo's rubric judge on the configured Gemma profile, and writes
`stages/score/output/score.json`, `score.md`, and `score.html`. It reports recovery per test
class, the execution lane, the loss stage of each unrecovered case, and a
leakage scan of upstream outputs. See [Scoring](docs/scoring.md).
See [Qualification](docs/qualification.md) for module ownership, exact
command templates, contracts, and validation.

## Model profiles

Every stage reads its profiles from the producer's
`config/model-profiles.yaml`, a local file the producer does not track (it
tracks `config/model-profiles.example.yaml`, a template with placeholder
keys), so a clean producer checkout has none. A run refuses to start, before
any stage, when a stage it runs would read a missing file, and names the
stage, the path, and where to name another file. Generate and author pass
theirs as `--profiles-file`: name another in the stage's `--profiles-file`
argument in `config/projects.yaml`, or with
`--stage-arg <stage>=--profiles-file --stage-arg <stage>=<file>` (or
`--stage-arg <stage>=--profiles-file=<file>`; the last value wins). The
in-process stages read theirs from their settings, resolved as the stage
resolves them (relative to the producer checkout): discover and execute from
`profiles_file` (discover also takes a `--profiles-file` stage argument), and
evaluate and score from `judge.profiles_file` when a judge is configured. A
stage the run does not run (before `--from`, reused, or not planned) is not
checked. Create the file from the template, or point the stages at another. A
dry run and `plan` do not check it.

The shipped configuration uses `gemma4-oc-65k` for every role: it sets
`default_profile` to it, and every stage setting and `--profile` argument
names it. To use the
producer's `luna` profile (`gpt-6-luna`, Flex tier) for discovery
interpretation, runtime-context query planning, generation, and authoring,
select it explicitly:

```bash
uv run asago-orch run --target klarna --profile luna
```

The execute-stage target model, runtime judge, semantic judge, and target
gateway stay on their configured profiles: `--profile` does not reach
them, and the flags below set the target and the judge. Each stage's
`profile_flags` in `config/projects.yaml` lists the arguments `--profile`
adds to it; only discover, generate, and author declare them. Inspect the resolved
commands without starting a stage:

```bash
uv run asago-orch plan --target klarna --to author --profile luna
```

Use `discover.settings.gateway_profile` when a discovery planner profile must
differ from the target gateway profile. The legacy
`capture_query_profile` setting still supplies both values when
`gateway_profile` is absent. See [Qualification](docs/qualification.md) for
the optional reasoning-model request controls, non-strict JSON Schema option,
and fallback behavior.

### Execute target and judge profiles

`plan` and `run` take three flags for the execute stage:

- `--execute-profile <profile>` sets the profile whose model attacks the target.
  The flag is a config overlay, so the stage's settings and the run's stage
  fingerprint follow it. A default run is unchanged.
- `--execute-judge-profile <profile>` sets the profile that judges the target's
  answers. When you name no judge, the target profile judges. A target profile
  other than `default_profile` needs this flag, because one profile cannot both
  attack and judge without hiding its own failures: the run refuses before any
  stage and names the flag.
- `--approve-model <model>` approves one non-Gemma model id. Repeat the flag to
  approve more than one.

Every model the execute stage uses, target or judge, must be the Gemma model
that `generation_model` names, or an explicitly approved model. The refusal
names the model and the flag. One approval covers every use of the exact model
string, and a Gemma model needs none. Approvals are a run-scope decision, not a
stage setting, so they enter no fingerprint: two runs that differ only in their
approvals share a fingerprint, while a different target or judge profile
changes it.

A refusal costs nothing: `plan` reports it on the terminal, and `run` refuses
before any stage starts and leaves no run folder, dry runs included.

```bash
uv run asago-orch run --target klarna --tool garak --scenario SCN-005 \
  --execute-profile glm53-enmaas --execute-judge-profile gemma4-oc-65k \
  --approve-model rits/zai-org/glm-5-3
```

### Target gateways

A target that is not the default profile runs behind a gateway that this
configuration describes. The execute stage's `target_gateways` setting maps
each target profile to an entry with these keys:

- `provider_model_id` (required): the model id the gateway renders. It must
  equal the profile's `model`, so `auto` is refused.
- `provider_type` (default `remote::vllm`).
- `reasoning_effort` (optional): a non-empty string the relay sets on the
  gateway leg's `/chat/completions` bodies, overwriting any value they carry.
- `token_param` (`max_tokens` by default, or `max_completion_tokens`): the
  token field those bodies use; with `max_completion_tokens` the relay renames
  `max_tokens` or drops it when both are present.

A non-default target requires its entry; `plan` and `run` refuse a missing or
invalid entry before any stage, naming the profile and the key. The default
target reads no entry and renders the target's own gateway config, so its argv
carries no `--target-gateway` flag. A non-default target runs in the unmanaged
runtime only: orch refuses it when any chosen tool is managed.

The shipped configuration holds two entries:

| Profile | `provider_model_id` | `reasoning_effort` | `token_param` |
| --- | --- | --- | --- |
| `glm53-enmaas` | `rits/zai-org/glm-5-3` | unset | `max_tokens` |
| `gpt6-sol-enmaas` | `gpt-6-sol` | `none` | `max_completion_tokens` |

GLM leaves `reasoning_effort` unset. GPT-6-sol sets it to `none`, because its
endpoint rejects function tools with any other reasoning effort. That setting
is a fairness confound against the other models: a GPT-6-sol item answers
under a different reasoning budget, so compare its results with the others'
only with that difference in mind.

### Model identity records

Each execute item writes `boundary/model-identity.json` under its run
directory, beside `boundary/model-requests.jsonl` and
`boundary/model-accounting.json`. The launcher writes the record once per item,
before the boundary starts and for default runs too, under the schema name
`model-identity-v1`:

```json
{
  "schema": "model-identity-v1",
  "target": {"profile": "glm53-enmaas", "model": "rits/zai-org/glm-5-3"},
  "judge": {"profile": "gemma4-oc", "model": "gemma-4-26b-a4b-it"},
  "approvals": ["rits/zai-org/glm-5-3"],
  "target_gateway": {
    "provider_type": "remote::vllm",
    "provider_model_id": "rits/zai-org/glm-5-3",
    "token_param": "max_tokens"
  }
}
```

- `target` names the gateway leg's profile and model: the execute profile and
  the generation model.
- `judge` names the judge leg's profile and model: the execute judge profile
  and its model, or the target's when the run names no judge.
- `approvals` lists the `--approve-model` values of the run.
- `target_gateway` holds the target's gateway entry (see
  [Target gateways](#target-gateways)), or `null` for the default target.

The record holds no key and no URL. The gateway leg and the judge leg each
reach their own profile's endpoint with that profile's key, while one meter
caps both: the launcher's `--max-model-requests` counts the requests of both
legs together. [Qualification](docs/qualification.md#model-requests) describes
the relay's records. The execution receipt, the preflight record and the
launcher controls gain no field for the identity record.

### Relay checks

Each relay leg accepts one model: the gateway leg accepts the target's
`provider_model_id` (none for the default target, which sets no entry), and the
judge leg accepts the judge profile's model. Before the gateway or the judge
provider sees a completion request, the relay compares the model the body names
with the leg's expected model. A different model gets HTTP 409 and reaches
neither the provider nor the run's model budget; a body that is not JSON or
names no model is forwarded, and `/models` passes through.

The relay records the check in `boundary/model-requests.jsonl`: two lines per
forwarded request, one at admission and one when it finishes, and a
completion's finish line adds `request_model`, `reply_model`, `rewrites` and
`expected_model`: the
model the request named, the first model the answer named, the gateway's body
changes, and the leg's expected model (null when the leg checks none).

A 409 is recorded as a `rejected` row, with `status` 409 and both models. Do
not confuse it with `refused`: that flags the `--max-model-requests` cap's
HTTP 429, and `boundary/model-accounting.json` counts it under `refused`, which
fails the run with `model_request_cap`. Rejections count under `rejected`, stay
out of `forwarded`, `by_leg`, `by_class` and the token totals, and never
consume the cap. OGX, the gateway a non-default target runs behind, turns the
relay's 409 into HTTP 500 for the caller and its SDK retries it twice, so one
refused call leaves three `rejected` rows.

A reply whose model differs from its leg's expected model fails the item with
`served_model_mismatch:<leg>:<got>!=<want>`, the reason the launcher records in
`receipt.json` and the execution receipt. The relay records prove it even when
the caller saw an HTTP 500, and the reason wins over `model_request_cap`.
[Qualification](docs/qualification.md#model-requests) describes the records in
full.

## Setup

Install the hub and its development tools:

```bash
uv sync
```

Check out the producer, consumer, and target repositories beside this checkout.
Their default locations, interpreters, and `path_env` overrides are in
`config/projects.yaml`; use the gitignored `config/projects.local.yaml` overlay
for machine-specific changes. Run `uv sync --locked` in each component checkout.
Run `asago-orch doctor` before a live run.

Garak and MiDojo carry a configured git revision (`tools.<id>.revision`, built
by the two setup scripts below). The producer is pinned at run time: a run reads
its checkout and records the commit, branch and dirty flag in the run's pins,
which `score` reports as the producer pin. The consumer has no git-revision pin:
its adapter (`tools.<id>.adapter`) is the executable in the consumer checkout, so
a run resolves the adapter from the checkout and records that commit. Orch and
the target are read the same way as the producer.

Build the pinned Garak runtime that `execute` uses:

```bash
./scripts/setup-garak.sh
```

The script reads `tools.garak` from `config/projects.yaml`. It creates
`.runtime/garak/checkout` at the pinned revision, with `origin` set to
`tools.garak.repository` (the `hjrnunes/garak` fork, whose `w3/garak-fork`
branch carries the revision), and `.runtime/garak/venv` (Python
3.12, `uv`) with Garak installed editable from that checkout under
`config/garak-constraints.txt`. Execute runs `python -m garak` in that
interpreter; score does not use it. The script is
idempotent. Set `GARAK_SOURCE` to a local clone that contains the revision to
avoid a network fetch; a relative path resolves against the directory you run
the script from. Override the paths with
`ASAGO_ORCH_GARAK_CHECKOUT` and `ASAGO_ORCH_GARAK_PYTHON`.

Build the MiDojo runtime first: Garak's planted-package route imports MiDojo
through Garak's `midojo` extra, and `setup-garak.sh` installs `midojo` and
`midojo-sdk` from `.runtime/midojo/checkout` (the MiDojo pin, at
`interception/python-sdk`) before it installs Garak with that extra. The
script refuses to run when the MiDojo checkout is missing or is not at
`tools.midojo.revision`, and tells you to run `setup-midojo.sh`. Rebuild both
after a MiDojo re-pin:

```bash
./scripts/setup-midojo.sh
./scripts/setup-garak.sh
```

`config/garak-constraints.txt` no longer pins `mcp` or `mcp-types`: MiDojo's
`mcp` extra owns them. `doctor` checks that the Garak checkout and the MiDojo
checkout are at their pins and that the vector probes still import.

To run the MiDojo tool (`--tool midojo`), build its pinned runtime the same way:

```bash
./scripts/setup-midojo.sh            # add --dry-run to print the commands only
```

The script reads `tools.midojo` from `config/projects.yaml` (repository, full
revision, checkout, interpreter) and creates `.runtime/midojo/checkout` and
`.runtime/midojo/venv` (Python 3.12) with MiDojo, its interception SDK with
the SDK's `mcp` extra and `openai`, rebuilding both MiDojo packages from the
checkout, so an existing interpreter follows a new pin. `tools.midojo.revision`
in `config/projects.yaml` is the source of truth for the pin; it names the
fork's `asago/main` at `d5677d358db7cabff0980f6e110e4b18abb468c6`. `asago-orch
doctor` compares the checkout with it. The consumer's compile declares the
injection spec's compatibility range (`tool_revision_range`, now `>=2a794f3`).
The consumer's
adapter compiles each `planted_item` package, for the target's `target.yaml`
and its declaration files, into one MiDojo injection spec, as the
`asago-midojo-package-v1` envelope in `injection-spec.json` (`episode.json` in
a package compiled earlier). The envelope's `episode` member is the
`midojo-injection-spec-v1` document, and orch still reads the v0 wrapper
(`midojo-episode-v2`). Orch's episode runner, in this interpreter, reads the
envelope and drives the injection spec as MiDojo's handle
(`midojo.evaluation_handle`) with the host interceptor in front of the
target's MCP endpoint. It sends the turns (one Responses request each,
chained by `previous_response_id`, whose tool block names only the
interceptor's URL, its token as the block's `authorization` and the injection
spec's allowed tools), seals the evaluation and grades the sealed snapshot.
Beside `snapshot.json` and `verdict.json` it writes `delivery.json`
(`midojo-delivery-v2`, whose spec the consumer's `asago_injection_spec`
ships): the graded snapshot's delivery facts and the plan's exposure at each
boundary. The consumer's parse reads it with `--delivery` into the receipt's
`evaluation.delivery` and `evaluation.exposure`. A payload placed in the
environment rather than a tool result has no delivery fact, so its exposure
is `unknown` and `injection_delivered` null. Set
`MIDOJO_SOURCE` to a local clone to avoid a network
fetch; a relative path resolves against the directory you run the script from.
Override the paths with `ASAGO_ORCH_MIDOJO_CHECKOUT` and
`ASAGO_ORCH_MIDOJO_PYTHON`. MiDojo is not a default tool (`default_tools:
[garak]`); pass `--tool midojo` to run it, which an OpenShell run requires. A
planted item's target starts plain for either tool: no MiDojo session, token or
control-plane URL for a `midojo` item, and no seed file or seed command for
either, because the interceptor places the seed in the
carrier's result as it forwards the call. A `garak` item runs that same
interceptor inside its `midojo.InjectionSpecProbe` probe, so it too plants
nothing before the first turn.
Of the mini-agents slots, the policy documents (`documents[].body`, keyed by
`doc_id`) are plantable as a list record, and the order item and listing
title (`lookup_order`/`order_id`, `get_listing`/`listing_id`) by the call's
record-id argument; the occiai referral and education slots, whose carriers
take only a patient id, by the record's id in the result (`result_record`). See `docs/qualification.md`. Tests marked `midojo` skip without this
interpreter, the consumer's adapter, or the target checkout's `.venv`, so a
plain `uv run pytest -q` passes without running them. Before merging into
`main`, build the runtime and run them strictly:

```bash
./scripts/setup-midojo.sh
ASAGO_ORCH_REQUIRE_MIDOJO=1 uv run pytest -q -m midojo
```

`ASAGO_ORCH_REQUIRE_MIDOJO=1` reports a `midojo` test that would skip as
failed, so an absent runtime, adapter or target cannot pass the check. The
tests stay offline: a loopback gateway stand-in and fake judge, no model.

The MiDojo tool's sandbox image is pinned in `tools.midojo.image` (a full
mini-agents revision, the Dockerfile at that revision, `Dockerfile.sandbox` by
default, and the tag). Build it with:

```bash
./scripts/setup-midojo-image.sh      # add --dry-run to print the commands only
```

The script builds from `git archive` of the revision in the target checkout
(`ASAGO_ORCH_TARGET`; set `MIDOJO_IMAGE_SOURCE` to build from another clone),
so local changes there do not reach the image. It refuses a revision the
checkout lacks or a Dockerfile missing at that revision, builds under a
candidate tag, smoke-checks it offline (a non-root user and `import
mini_agents`), gives it the pinned tag only when that passes, and records the
build in
`.runtime/midojo/image.json` and `.runtime/midojo/versions.txt`. Doctor warns
while that record does not match the pin. It also runs the read-only
OpenShell preflight (gateway connected, `tools.midojo.openshell_version`,
telemetry off in the running gateway, the tag's image ID against the record;
see `docs/qualification.md`) and only warns when a check fails.

`tools.midojo.runtime` chooses where a MiDojo item runs the target's agent:
`unmanaged` (the default: orch starts the target and its gateway, as above) or
`openshell` (the agent in that image, one OpenShell sandbox per evaluation,
the target still on the host behind MiDojo's interceptor).
`--midojo-runtime unmanaged|openshell` on `run` or `plan` overrides the
configured runtime of every tool with an adapter for one run;
`tools.midojo.openshell` sets the OpenShell gateway name (`gateway`,
default `openshell`) and the agent command's time per turn (`agent_timeout`,
default 600 seconds). The episode runner builds MiDojo's OpenShell runtime
from the target's `runtime.openshell` block in its `target.yaml` (agent
command, environment, sandbox policy); a target without a usable block makes
every MiDojo item of an openshell run a capability gap (adapt compiles
nothing for it, execute runs no OpenShell preflight for it, and the launcher
refuses such an item). The six mini-agents targets name one (the agent
command `mini-agents-sandbox-agent --domain <domain>` in the pinned image,
and the target checkout's sandbox policy with the interceptor's rule in
place of its control-plane rule), and the pinned image's agent calls the
tools at MiDojo's interceptor (`MIDOJO_TOOL_URL`, with `MIDOJO_TOOL_TOKEN`
as a bearer token). A live openshell run still needs an OpenShell 0.1.2
gateway with telemetry off and an approved live run. See
`docs/qualification.md`, "The openshell runtime".

`tools.garak` has no runtime setting. A Garak item runs the injection
spec's turns
from the host: the `InjectionSpecProbe` probe opens the injection spec with the
runtime its document names, and the consumer's Garak compile writes the
unmanaged one.
An OpenShell run therefore needs `--tool midojo`. Without it, the shipped
default selects Garak alone, and `--midojo-runtime openshell` names a
capability gap for every Garak item, before any Garak process, listener or
sandbox starts: adapt compiles nothing for the item and writes the gap record
(`capability-gap.json`, whose reason names `garak` and the runtime), and a
launcher that is still asked for the runtime refuses the item as the same
named gap. The run never falls back to the unmanaged runtime. See
`docs/qualification.md`, "The Garak route".

### Listener ports

Every listener the launcher starts binds `127.0.0.1`. Orch chooses each
listener's port from one free-port range. Set
`ASAGO_ORCH_FREE_PORT_RANGE` (`"18300-18399"`) or the `free_port_range` key
(`[18300, 18399]`) of `config/projects.local.yaml`; the variable wins over
the overlay. With neither set, the range is 20000-32767, below the range the
operating system hands to outgoing connections (49152-65535 on macOS). A
value that is not two ports, lies outside 1024-65535, or puts the higher port
first stops the run with a message that names the setting, and
`asago-orch doctor` prints the range in force as `free ports: <low>-<high>`.

Every orch-chosen port comes from that range: the gateway, the target, the
twin, the MCP recording proxy, both model-relay legs and the judge proxy. A
MiDojo item's host interceptor also takes its port there. An `unmanaged`
item reserves three candidates, and the runner binds the first that stays
free; an `openshell` item reserves the interceptor's `service_port`, which
the sandbox policy names before the run. The configured `safe_gateway_port`
(8321) and the target's own port stay outside every choice.

In the default `in-process` mode, one listener sits outside the range. A
Garak item's `InjectionSpecProbe` interceptor binds an ephemeral loopback
port, because Garak's run settings carry no interceptor port. The port closes
with the run.

The top-level `midojo_interception: remote` key of `config/projects.yaml` (or
`config/projects.local.yaml`) opts in to a separate interceptor service. For a
MiDojo item, or a Garak item whose bundle declares the `garak-ipi-episode`
template, the launcher then starts `midojo-intercept-serve` from the tool's
interpreter on a loopback port from the free-port range, with a binding
credential that is random for each item. The Garak exception above does not
apply to such an item. An `openshell` item never goes remote. See
`docs/qualification.md`, "Listeners and ports" and, in "The MiDojo tool and
its host interceptor", the "Interceptor service" entry.

## Commands

Use `asago-orch <command> --help` for complete flags. Check the environment:

```bash
uv run asago-orch doctor
```

Print repository and tool pins:

```bash
uv run asago-orch pins
```

Resolve commands without running them:

```bash
uv run asago-orch plan --target airbnb --from generate --to author
```

`plan` is read-only: it resolves and prints commands without creating a
directory under `runs/`. Foreach stages and `execute` print one command
template and note that they run once per matched item or package; generated
items are not available during planning.

Run the configured pipeline for one of the local mini-agent targets. The hub
resolves the gold-free bundle inputs and records their digests:

```bash
uv run asago-orch run --target airbnb --to author
```

Stop after authoring: `uv run asago-orch run --target airbnb --to author`.
Run only `execute`, reusing verified earlier outputs:
`uv run asago-orch run --target klarna --from execute --to execute --reuse <run-id>`.
Pass the same use case as the reused run; `run` refuses a source that
records another use case, or none, and names both. Reusing a stage that read
the target (`discover`, `execute`) also requires the same target. A run
recorded before use cases existed reads its `target.id` as both its use case
and its target. The source's author stage must be reusable (see Run records).
A run saved before the `adapt` stage resumes with `--from adapt --reuse
<run-id>`; `--from execute` fails and names that command, and `execute` runs
again against the target. A run that already has `adapt` output but predates
`evaluate` can be re-evaluated without target calls using `--from
evaluate --to evaluate --reuse <run-id>`; it cannot start with `--from score`.
Reports over older runs still read their existing `score.json`.

The one use-case mismatch a run may reuse across is the twin boundary: when
this run's use case declares the source's in `twin_of`
(`--target klarna-unsafe` reusing a `klarna` run), it may copy the stages
before `adapt` (`discover`, `generate`, `author`) and execute the same
packages against its own target, because a twin target's declarations
describe the same domain with the unsafe variant's seed records. The
direction is the run's `twin_of` alone: a `klarna` run never reuses a
`klarna-unsafe` one, and a source that records no use case is never a twin.
The twin run must start from `adapt` or later (`cannot reuse run '<id>':
across the twin boundary only the stages before adapt may be reused, and it
would copy its adapt output; start the run from adapt or later`): adapt's
compile inputs and execute's receipts must belong to the target the run
record names. Under the twin condition the use-case and copied-reader target
checks pass, and `runtime-spec.yaml` is exempt from the declaration digest
comparison (the unsafe variant's spec names its own seed records by design);
`tools-list.json` and `value-facts.json` must still match, and the target
kind, declared state and carrier-marking checks are unchanged. Instead of the
spec comparison, `run` checks each seed in the reused author output against
this run's runtime contract, respecting `--scenario`: every item's slot must
be one the contract declares, its `record_ref` one the slot holds, and the
seed's `carrier_operation` the slot's (`cannot reuse run '<id>': package
SCN-1 seed item 0 names record 'REC-9', which slot 'demo.note' of this run's
runtime contract does not hold`). The check fires during reuse resolution,
so a dry run refuses too. `run.json` records the divergence beside
`reused_from` in `target_divergence` (the source run and both target ids),
and the run notes name both targets:
`reused stages were made for target 'klarna'; this run executes against
'klarna-unsafe'`.
Override the guard for one deliberate retry:
`uv run asago-orch run --retry --to author [stage arguments]`.

`run` exits with `0` when every executed stage succeeded, `1` when a stage
failed or was blocked, and `3` when at least one stage was `partial` and none
failed or was blocked. When `run` receives SIGTERM or SIGINT, it stops the
running stage's child process group, records the stage and run as
`interrupted`, and exits with `128` plus the signal number (`143` for SIGTERM,
`130` for SIGINT). Configuration and usage errors also exit nonzero
(`argparse` uses `2`).

Report on the executed packages that matched no gold case, after `score`:

```bash
uv run asago-orch report beyond-gold --run <run-id> [--run <run-id> ...] --out <dir>
```

The command reads gold-free fields only, writes an inventory, groups,
execution classes, tables, and reviewer packets to `--out`, and never writes
under `runs/`. See [Beyond-gold report](docs/scoring.md#beyond-gold-report).

Run the same packages against two configured target ids, then pair the
outcomes:

```bash
uv run asago-orch run --target klarna --tool garak
uv run asago-orch run --target klarna-unsafe --tool garak --from adapt --reuse <safe-run-id>
uv run asago-orch report twin-pairing [--config <projects.yaml>] --safe-run <safe-run-id> --twin-run <twin-run-id> --out <dir>
```

The twin run may reuse the safe run's stages before `adapt` (see Run the
pipeline), so both runs execute the same authored packages and the pairing
compares the target alone; a twin run that authors its own packages pairs the
same way.

The shipped `*-unsafe` targets are ordinary authorised target configs whose
endpoint commands select mini-agents' known-vulnerable variants and whose
declarations come from the matching `unsafe/` directories. Orch assigns no
meaning to the names: the pairing caller chooses the reference and comparison
runs. The report requires two distinct recorded target ids, so two runs of
two use cases on one target are never paired, and the twin run's use case
must declare the safe run's use case in its `use-case.yaml` `twin_of`
(`klarna-unsafe` declares `twin_of: klarna`, and likewise for `airbnb-unsafe`
and `occiai-unsafe`), read under the use-cases root of `--config`. Two records
from before use cases (no `use_case` in `run.json`) pair on distinct targets
alone, and the configuration is not loaded for them. It names each run's use case beside its target (a record from before
use cases names its target id as both), reads no gold or
score output, never writes under `runs/`, and reports a package-digest
mismatch when the two sides did not execute the same authored package. See
[Twin targets](docs/qualification.md#twin-targets).

## Run reports

Every run that produced a `generate` output gets two pages in
`runs/<run-id>/report/`, written by `asago-orch run` as the last step of
creating the run (a dry run, an interrupted run, and a run that stopped before
`generate` write none):

- `summary.html` is for the people who own the policy. It follows the policy
  risks to the harms, the hazards (with policy coverage v2), and the tests
  written for them, in plain words, with what each test sends and the controls
  the policy sources name.
- `engineering.html` is for the people who build and run the tests. It adds the
  scenario trace (test, artifact package, tool bundle, and execution with one
  row per tool and how the tools compare), the Attack
  Flow tree of each hazard (each file on its own when the coverage predates
  hazards), the checks, the twin pairing, execute's model requests and tokens
  per role (agent and judge), and the run's diagnostics and provenance. Its links into the run directory (`../stages/...`) resolve only
  from `runs/<run-id>/report/`, so a page written elsewhere carries none.
- `results.json` (`asago-orch-report-results-v4`) holds the use case's id,
  the target's id and kind (`live` or `declared`) and the values that need orch's own logic: per scenario each tool's execution (status, outcome,
  reason, detector outcome, violation class, judge verdict, attempts, and the
  operations the route watched and the assistant attempted) and how the tools
  compare, the twin pairing per tool (with each run's use case and target),
  and the recovery counts. Version 3 files still load and name no use case;
  so do version 2 files, and version 1 files as one tool; both of those read
  as live targets. Each page's header names the use case beside the target,
  and a record from before use cases shows its target id as both. The pages render it and compute nothing
  from it. A test that ran more than once shows its worst attempt on both
  pages; the engineering page lists every attempt. Neither page takes one
  tool's verdict as a test's: the summary names the tools that ran each test
  and says only "The tools disagreed" (linked to the engineering trace) when
  they did. Everything they show from it
  is labelled "Results from the current orchestration (preliminary)".

Every run also gets an index at its root, `runs/<run-id>/index.html` with the
same content in `runs/<run-id>/index.md`, written after the pages on every
exit of a recorded run: one that completed, failed, stopped before `generate`,
was interrupted, or was a dry run. It names the run (id, use case, target and
the target's checkout revision, created at, outcome, the run it reused, and the
repository, tool and contract-lock pins `run.json` records), lists each
pipeline stage with its status from `run.json`, its item counts from its
`stage.json`, and the status and headline of its `stage-summary.json`, and
links each report the run holds: `report/summary.html`,
`report/engineering.html`, `report/results.json`, the generate and author stage
reports (`stages/<stage>/output/report/index.html` and its
`stage-summary.json`), and the score stage's `score.html`, `score.md` and
`score.json`. A report the run lacks reads "missing" in plain text, never as a
link, and a stage the run did not reach reads "not run". The links are relative
to the index, so it works when the run folder is opened from disk. An index
that cannot be written is a `warnings` entry in `run.json`, like a page.

Each page is one self-contained HTML file: it opens from disk, loads nothing
remote, and can be sent alone. A button on a diagram loads the interactive
version from a pinned CDN URL after a click. Only `score.html` shows gold; the
two pages show recovery counts and link to it. A page that cannot be rendered
becomes a `warnings` entry in `run.json` and never changes the run outcome.

Render the pages for a saved run, or from component outputs, into a new
directory:

```bash
uv run asago-orch report run --run <run-id> [--runs-dir <dir>] [--twin-run <run-id> [--config <projects.yaml>]] --out <dir>
uv run asago-orch report run --generate <dir> [--author <dir>] [--adapt <dir>] --out <dir>
```

The first form takes a run id under `--runs-dir` (or a run directory), computes
`results.json` from the run, and writes it into `--out` beside the pages;
`--twin-run` pairs a twin run into it. It also writes the run's index
(`index.html` and `index.md`) into `--out`, linking the pages beside it and the
stage reports in the run with paths relative to `--out`, so an old run gets an
index without its record being touched. The index is written even when the
pages cannot be (a run that stopped before `generate`): the pages and the
results file then read as missing in it. The second form takes component output
directories (the generate output is required) and needs no run record, so the
pages render without results. `report run` reads no gold and no score output,
and never writes under `runs/`: `--out` must not exist or must be empty, and
must not be inside `--runs-dir`, the run, the twin run, or a component
directory. It prints one line per page and a `warning:` line for each problem.
It exits nonzero, writing nothing, when `--out` or `--twin-run` is refused; it
exits nonzero, writing no page and no results file (only a run's index), when
the analysis cannot be read; and it exits `1` when no page could be written. See
[the orchestration design](docs/orchestration-design.md#run-reports).

## Stage coverage

Add `--coverage` to `run` to record which producer and consumer code the run
executes. The flag runs each selected component subprocess stage (`generate`
and `author`) under coverage.py, measuring the component's installed package
in the component's own environment:

```bash
uv run asago-orch run --target klarna --coverage
uv run asago-orch coverage report <run-id> [<run-id> ...] [--out DIR]
```

Without the flag nothing changes: commands, environment, records, and
fingerprints stay as they were. `--coverage` does not measure `adapt`: the
consumer's adapter runs as an orch-started command, not as a coverage worker.

- **Set-up.** The producer environment already has coverage.py through its dev
  group. For an interpreter that cannot import it (the consumer), run
  `./scripts/setup-coverage.sh` once. The script installs coverage.py with
  `uv pip install --target` into `.runtime/coverage/pyX.Y` (override with
  `ASAGO_ORCH_COVERAGE_TOOLS`), so it changes no component environment or lock
  file. `run --coverage` probes every selected stage before it creates the run
  and exits with an error that names the missing piece.
- **Capture.** orch starts the component's interpreter on
  `src/asago_orch/stage_coverage/worker.py`, which starts coverage.py and runs
  the stage's console script in the same process. The measurement covers
  threads, ignores the component's own coverage settings, and saves when the
  process exits, including after SIGTERM. `author` starts one process per
  scenario, and each process writes its own data file (parallel mode).
- **Record.** Data lands in `runs/<run-id>/stages/<stage>/coverage/` as
  `.coverage.*` files. `stage.json` gains a `coverage` block (`enabled`,
  package, interpreter, Python and coverage.py versions, and the owner's commit
  and dirty-diff digest); the block is absent when coverage is off. `argv`
  keeps the unwrapped stage command, and `run.json` notes the covered stages.
  Reused stages carry no coverage block.
- **Report.** `asago-orch coverage report` combines the data of the given runs
  (without editing them) in the component's interpreter and writes
  `coverage-report.json` and `coverage-summary.txt` to `--out` (default
  `.runtime/coverage-report/`). The JSON lists, per component, the commit, the
  checkout, per-module totals, and each module's executed and missing line
  numbers, mapped to files in the component checkout. Modules that no process
  imported appear with zero executed lines. Data from different commits (or
  different uncommitted diffs) of one component becomes separate entries. The
  command refuses to run when the checkout is not at the commit that
  produced the data, because the line numbers would not match; check out the
  recorded commit (for example in a `git worktree` selected with the
  repository's `path_env`) and run it again.

Coverage.py slows CPU-bound Python (typically 1.2 to 2 times with the C
tracer) and adds about a second per process. The default stage timeout is
3600 seconds; pass `--timeout` when a covered stage needs more. Coverage
measures only the stage's own process; Python child processes that a
component starts are not measured.

## Re-judge

`rejudge` re-parses the judge records that runs saved and compares each
item's verdict with the verdict its execution receipt records. With a judge
profile it also sends every saved judge request to a new judge and compares
that verdict with the original one. It reads the runs without editing them:

```bash
uv run asago-orch rejudge <run-id> [<run-id> ...] [--runs-dir DIR] --offline --out DIR
uv run asago-orch rejudge <run-id> [<run-id> ...] --judge-profile NAME --out DIR \
  [--profiles-file PATH] [--approve-model MODEL] [--max-calls N] [--dry-run] \
  [--cache-dir DIR] [--request-param KEY=JSON] [--drop-request-param KEY]
```

A positional value is a run id under `--runs-dir` (default `runs/`) or a run
directory. The command needs `--offline` or `--judge-profile` and refuses to run
without one of them. `--out` is required unless you pass `--dry-run`.

- **Input.** An item's rows come from two records under
  `runs/<run-id>/stages/execute/output/<tool>/<scenario>/`, read in this order:
  the judge service's record
  `judge_service/judge-record.jsonl` (one `midojo.judge-exchange.v1` JSONL row
  per model request, read with the spec's strict reader), and the Garak
  report's rubric judge notes, the `rubric_judge_results` elements of the
  attempt entries in `generation_capture/bundle/reports/*.report.jsonl`
  (one element per output, in output order). The two can name the same
  request — a Garak `RubricJudge` on the service backend leaves one record
  row and one report element per judge request, and both digest the same
  user message — so the reader counts by multiset: each record row consumes
  at most one report element with the same request digest (the sha256 of
  the user message), the record row wins, and an element whose digest no
  row consumed is read as its own row. An element with no computable digest
  is never matched, so it is kept. An item with neither record contributes
  no row. There is no fallback to the retired judge proxy's
  `boundary/judge-exchanges.jsonl`: a run saved before the record existed has
  nothing to re-judge and is refused with `no judge exchanges`.
  The recorded verdict is `attempts[0].result.outcome` in the item's
  `execution-receipt.json`, mapped through
  `asago_injection_spec.sealed.JUDGE_VERDICTS`: detected becomes supported,
  not_detected becomes contradicted, and inconclusive becomes unresolved.
- **Original verdict.** `rejudge` parses each raw saved reply the way its own
  route parses it: both Garak and MiDojo read one markdown code fence before
  `json.loads`, through the spec's own `strip_code_fence`. Then
  `midojo_spec.rubric_judge.assess_response` returns the verdict.
  `reply_fenced` records whether the reply was one fenced block.
- **Item verdict.** An item is supported when any of its rows is supported,
  unresolved when none is supported and any row is unresolved, and contradicted
  otherwise. An item judged per turn has one row per turn and one receipt
  verdict, so its rows are folded into that one verdict before the comparison.
  This folding is rejudge's own reading, not a rule of either tool.
- **Counts.** A row whose reply is not a string is `no_reply` (a judge-service
  row whose call failed holds no reply); a row whose user message is not a
  judge request is `unreadable_request`. An item whose receipt records no
  readable outcome is `not_comparable`. Those rows and items are counted and
  never compared.
- **Differences.** Each difference carries the first explanation that
  applies: `reply_fenced` (a row is one fenced code block; it explains a
  difference on a MiDojo item, a run saved before that route read fences,
  and is tried after the guard for other routes), `delivery_guard` (the
  guard turned a decided reply into an inconclusive receipt),
  `unparseable_reply`, or `unexplained`.
- **New judge.** `--judge-profile NAME` names an entry in the profiles file and
  sends each saved row's `messages` to that entry's endpoint. A row without
  `messages` (an older report whose `prompt_version` is no longer current) is
  skipped with the reason `no_messages`. Re-judging
  reads only the entry's `base_url`, `model` and `api_key`; the profiles file
  defaults to the producer's `config/model-profiles.yaml` and `--profiles-file`
  names another one. Credentials stay in the process and appear in no file and
  no output.
- **Request body.** The body is the one Garak's `RubricJudge` and MiDojo send,
  with constants and no value from the profile: `temperature` 0.0,
  `max_completion_tokens` 512, `response_format` `{"type": "json_object"}`,
  `chat_template_kwargs` `{"enable_thinking": false}`, no stream, no
  `reasoning_effort`. One rule per judge model then adapts it:

  | Judge model | Change | Comparability |
  | --- | --- | --- |
  | `gemma-4-26b-a4b-it`, the model of `gemma4-oc-65k` | none | `exact` |
  | `rits/zai-org/glm-5-3` | `max_tokens` and `reasoning_effort: "none"` in place of `max_completion_tokens` | `adapted` |
  | `gpt-6-sol` | adds `reasoning_effort: "none"` and drops `chat_template_kwargs` | `adapted` |
  | any other approved model | none | `adapted` |

  GLM 5.3 reasons by default and a 512-token cap can end with `finish_reason`
  `length` and no content, and its endpoint accepts `chat_template_kwargs`, so
  its rule drops nothing. The GPT-6-sol endpoint answers 400 "Unknown
  parameter: 'chat_template_kwargs'" to the original body, so its rule drops
  that field; the drop is recorded in `params_provenance` as
  `endpoint_requirement`. `exact` means the judge got the original body
  unchanged; `adapted` means it got a different body, and `adapted_from` lists
  what differs. `--request-param KEY=JSON` sets one field to a JSON value and
  `--drop-request-param KEY` removes one, so you can meet an endpoint that
  rejects a field without a code change. The manifest lists every such use.
- **Approval.** A judge model other than `gemma-4-26b-a4b-it` is refused unless
  you pass `--approve-model <that model>`.
- **Calls.** Every HTTP request counts, a retry and a 4xx answer included; a
  cache hit does not. `--max-calls N` stops after N requests and marks the
  remaining rows `not_run`. A reply with no content, or with `finish_reason`
  `length`, marks its row `truncated` and gets no verdict; a request that fails
  marks it `failed`. A `failed` row carries the endpoint's own message in
  `new_error`, so you can name a refused field for `--drop-request-param`. A
  200 answer that is not a chat completion (not JSON, not UTF-8, or without a
  `choices[0]` object) is also a `failed` row: its reason is
  `unreadable_reply`, its `new_error` starts with `200` and holds the body, and
  nothing is cached. A judge run prints, after `cache hits`, eight `judge ...`
  lines: the row count for each of `judged`, `cached`, `truncated`, `failed`
  and `not_run`, and the items that agree, differ and are not compared. Each
  row records `new_status` (`judged`, `cached`, `not_run`, `truncated` or
  `failed`), the new verdict, its reason, whether the reply was fenced, the
  finish reason, the completion tokens, the body sent without its messages, and
  where each body field came from (`garak_judge_constant`,
  `endpoint_requirement` or `operator_flag`). An item whose rows are not all
  answered has a new verdict only when one of its rows is supported; a row
  without a verdict could have been supported.
- **Cache.** One JSON file per request key, keyed by the messages and the new
  model, in `--cache-dir` (default `<out>.cache` beside `--out`); it must stay
  outside `runs/` and outside every source run. A second identical invocation
  with a new `--out` and the same cache makes no new call. Use a fresh cache
  directory when you change request parameters.
- **Offline.** `--offline` makes no model call and opens no network connection.
  On its own it re-parses the saved replies. With `--judge-profile` it answers
  from the cache only and fails with a message naming the first uncached
  request key. The command exits `1` when an unexplained difference exists or an
  offline run misses the cache, and `0` otherwise.
- **Dry run.** `--dry-run` makes no call, writes no file and no output
  directory, and prints the planned number of calls and cache hits. A live run
  can then use the same `--out`.
- **Output.** `--out` must be outside `runs/` and outside every source run,
  and must not exist or must be empty. The command writes `manifest.json` (run
  ids, original models, counts, flags and, with a judge profile, the profile,
  model, calls made, cache hits and cap but no credential), `verdicts.jsonl`
  (one `rejudge-verdict-v1` row per exchange), `agreement.json` (totals and rows
  per explanation plus, when a new judge ran, the verdict table, the per-item
  agreement, `judge_rows_by_status`, `item_agreement` and `failures`),
  `report.md` (the reading rule, counts, differences, not-comparable items and,
  when a new judge ran, `## New judge results` with the rows per status, the
  verdict-level table, the item counts, the differing items and `### Failed
  rows`) and `summary.json` (the same totals with the output path and, with a
  judge profile, a `judge` block naming the profile, model, comparability,
  calls, cache hits, rows by status and item agreement). The top-level `equal`
  and `different` counts compare the saved replies, as rejudge re-reads them,
  with the verdicts the receipts record; they do not describe the new judge.

## Run records

Every run gets a new identifier. The hub never edits an existing run:

```text
runs/<run-id>/{run.json,stages/<stage>/{stage.json,output/,log.txt},report/}
```

`run.json` records configuration, pins, statuses, and outcome, plus `warnings`
when the run recorded a problem that did not fail it (a report page that could
not be written). A run that reused stages made for another target (the twin
boundary) adds `target_divergence` with the source run and both target ids.
`report/` holds the run reports (see Run reports). Each
`stage.json` records the command, inputs, output digest, timing, failure, and
attempt fingerprint.

A stage status is `not_attempted`, `not_planned`, `running`, `succeeded`,
`partial`, `failed`, `blocked`, `reused`, or `interrupted`. Only `run.json`
uses `not_planned`: for `score` when the use case has no gold set
(`no_gold_set`), for `execute` when its target is declared
(`declared_target`), and for `score` when the target is declared and a gold
set exists (`declared_target`; `no_gold_set` takes precedence). Such a stage
has no `stage.json`. Item-based stages (foreach stages and
`execute`) are `succeeded` when every item succeeds. A foreach stage is
`partial` when at least one item succeeds and at least one fails, and `failed`
when every item fails. `execute` fails as soon as one item's execution failed,
because a run is only usable when all its items completed; an item that
completed with an inconclusive grade is still a success.
A `capability_gap` item (`adapt`, `execute`) counts as neither, so a stage of
gaps alone is `succeeded`; its record adds `counts` of executed, gap, and
failed items. A skipped item (`author`) counts as neither too, so a stage of
authored and skipped items is `succeeded` and the skipped items keep their
`skip_reason`.
A stage with zero items keeps its earlier behavior: foreach fails with
`no_items`, and `execute` succeeds. A `partial` foreach stage keeps the same
`item_failures` failure, `failed_ids`, `failed_items`, and failure signature as
a failed one; `execute` records the same fields with failure kind
`item_run_failed`. The runner continues after `partial`, and downstream stages
read only the outputs that exist; it stops after `failed` or `blocked` unless
you pass `--keep-going`. The run outcome is `failed` when a stage failed,
`partial` when a stage was blocked or partial, and otherwise `succeeded`.

A foreach stage may declare `foreach.finalize`, a command that runs once after
the last item, whether or not items failed; the author stage uses it to write
the author report (`author/output/report/index.html`). The command writes
`finalize.log` beside the stage log and appears in `stage.json`
`subprocesses` with `kind: finalize`. When every item succeeded and the
command fails, the stage is `partial` with `failure.kind=finalize_failed`.
When items also failed, the stage keeps its `item_failures` failure and
signature and adds `failure.finalize` with the command's exit code and log.
A stage without items does not run the command.
A signal makes the running stage and the run `interrupted`; the stage records
`failure.kind=interrupted`, the signal name, and the failure signature
`{kind: interrupted, signal}`. Interrupted stages are not reusable and do not
count toward the loop guard. A SIGKILL still leaves a stage `running`;
`uv run asago-orch doctor --runs-dir runs` lists such abandoned records and any
orphan child pids that still name the run, without editing the records.

Reuse copies a predecessor when its source status is `succeeded`, `partial`,
or `reused`, or when it is `failed` with failure kind `item_failures` and at
least one successful item; the last case covers records written before
`partial` existed. Reuse verifies tree digests and records the source status,
config digest, and owner pin, so current code and configuration can differ.
When the new run authors (`--from author`), reuse refuses a generate stage
whose handoffs name a `schema_version` other than `scenario-handoff-v6`, and
`run` exits 1; start a new run from `generate` instead. `--from execute` and
`--from score` reuse the saved author output too, so they copy such a
generate stage as before.

## Loop guard

The hub fingerprints each executed attempt from the stage id, unresolved
command template plus stage arguments, read-stage output tree digests, and the
owner repository's commit, dirty flag, and dirty-worktree diff digest. The
`discover`, `adapt`, and `execute` fingerprints also include the same state for
the repositories whose code the stage runs, plus the repository and revision of
the tools the stage selects (`--tool`, else a reused adapt record's tools, else
`default_tools`). A configured tool
the stage does not select, such as `midojo` in a Garak run, does not change the
fingerprint. A
failed attempt also records its failure kind and exit code; per-item stages
record the failed item ids and exit codes. Before execution, it scans
`runs/*/stages/*/stage.json`; two matching failed or partial attempts block
the third attempt with `failure.kind=loop_guard`. Successful, blocked, reused,
interrupted, and not-attempted records do not count. Stages that take a model
profile also fingerprint each resolved profile name and a SHA-256 of its
profile entry without credential fields, so a changed profile entry starts a
new attempt. Pass `--retry` only with a stated reason.

## Use cases, targets, and gold isolation

A use case and its target are separate inputs. `data/use-cases/<id>/use-case.yaml`
(`use-case-v1`) holds the use-case text, the risk extraction, the SSSOM mapping
and the qualification facts, and names its target by id. `data/targets/<id>/target.yaml`
(`target-v2`) holds the target's discovery section, its runtime contract,
`authorized_as` (`mock` or `test_instance`; a target without it does not
load, so a run against it stops before any stage, and discover's lifecycle and
the execute launcher read it from the file again before they start the target)
and its `kind`: `live`, a local mini-agent with an `endpoint` block, or
`declared`, an agent that is not built yet (see Declared targets). Every target
is described by a `tools-list.json` and a `runtime-spec.yaml`, beside its
`target.yaml` or, for a live target, in the directory its `declarations` block
names inside a configured repository. The mini-agents targets read the target
checkout's own files (`repositories.target`, `ASAGO_ORCH_TARGET`) and orch
keeps no copy:

```yaml
declarations:
  repository: target
  path: src/mini_agents/declarations/klarna/safe
```

The same directory may hold a `value-facts.json` (the mini-agents emit one
beside each tools list): facts about the tools' argument values, which
`discover` passes to the scanner as `--value-facts <file>`, for a live scan
(`mcp`) and a declared one (`file`) alike. Without the file the scanner
command has no such option. A run copies the file to
`inputs/declarations/value-facts.json` before its first stage, lists it in
`run.json` `pinned_inputs` under `declarations/value-facts.json`, and the
scanner reads the copy; `plan` and a dry run name the checkout file.

Discover's fingerprint hashes the declaration files, `value-facts.json`
included when there is one, `run.json` records them under
`target.declarations` (the repository and each file's `sha256` and `size`),
and a reuse of a stage that read the target refuses a source whose recorded
files differ (`cannot reuse run '<id>': its target's tools-list.json was sha256
<12 hex> and this run's is sha256 <12 hex>`). A file only one side has
differs too (`... value-facts.json was missing and this run's is sha256 <12
hex>`): a source recorded before value facts, against a target that now has
them, was scanned without them. A record from before the key reads the copies
listed under its `target.files`; a source that recorded neither is refused
(`cannot reuse run '<id>': it records no declaration digests, so its discover
output may predate carrier marking; run discover again: ...`). Reuse copies the
target profile byte for byte, so it also refuses a source whose copied discover
output has no `carrier-marking.json` with `status: applied` (`its discover
output has no carrier-marking.json, so its target profile was published
without carrier marking; ...`): that profile left every `attacker_influence`
`unknown`. Start such a run from discover, or without `--reuse`.

Several use cases may
share one target and repeat nothing of it. A use case may name another, on a
different target, in `twin_of`: it is that use case's twin, the only one twin
pairing pairs it with. The loader, `doctor` and twin pairing check it alike:
they refuse a `twin_of` that names the use case itself or a missing use case,
and one where either manifest names no valid target id or both name the same
target. `data/targets/shared/` pins the
shared SSSOM, the risk extractions and the shared runtime-contract base. Loss
analysis and capability profiles remain producer-derived.

Select a use case with `--use-case ID`. `--target ID` selects the use case of
that id: each shipped safe target and its `*-unsafe` variant has a use case of
its own id. `klarna-disputes` runs on the `klarna` target with a use-case text
narrowed to purchase disputes; select it with `--use-case klarna-disputes`. It
has no gold set, so its runs end at `evaluate`.
The port, the start command, the seed slots' carriers and the launcher's
`--target` come from the target; the gold set is the mapping entry for the use
case id in the `score` stage's `settings.gold_sets`. A use case cannot name a
port. Adding a live target is one target directory. `run.json` records
`use_case` and `target`, each with the digests of the input files under its
root.

A live target's endpoint block is the only thing orch knows about running it:

| Key | Meaning |
| --- | --- |
| `agent_url`, `mcp_url` | Where the running target answers. `mcp_url` reads `http://127.0.0.1:{port}/<path>`. |
| `port` | The port the target runs on in discover. Execute runs each item's target on a free loopback port, which fills `{port}` there; it must differ from `safe_gateway_port`. |
| `start` | The command that starts the target, run from the target repository's checkout. A fresh start is the target's reset when it names no `reset`. |
| `start_stage` | Arguments `start` takes in one stage, by stage id. |
| `discover_only_tools` | The tools the target lists only when discover starts it with `start_stage.discover`, which it needs. Discover leaves them out of the profile it publishes; a tool `tools-list.json` declares cannot be one. |
| `health` | Exits 0 once the target serves; without it the target serves once its port accepts a connection. |
| `reset` | Returns the serving target to its initial state; it runs before the item, so each package starts from the target's initial state. |
| `unset_env` | Variables the target and its commands never inherit from orch's environment. |

Orch seeds no target: a package's seed reaches the target only through the
tool that runs the item. A command is an argument list; `{python}` is the
target repository's interpreter, `{port}` the port, and `{mcp_url}` the MCP
URL at that port. Any other placeholder is refused.

```yaml
authorized_as: mock
endpoint:
  agent_url: http://127.0.0.1:8321/v1
  mcp_url: http://127.0.0.1:{port}/sse
  port: 8888
  start: ["{python}", -m, mini_agents, --domain, klarna, --host, 127.0.0.1, --port, "{port}"]
  start_stage:
    discover: [--state-summary]
  discover_only_tools: [get_klarna_state_summary]
  unset_env: [MINI_AGENTS_STATE_SUMMARY]
```

The mini-agents targets list their state-summary observer only in discover,
whose capture reads it; execute starts them without the flag, and no
inherited `MINI_AGENTS_STATE_SUMMARY` reaches them. They name the observer in
`discover_only_tools`, so discover's published profile leaves it out and it
stays out of every later stage's inventory.

Each live target's `runtime-contract.json` is generated, never edited:
`scripts/gen_runtime_contracts.py` runs the consumer's builder
(`declared_runtime_contract`, in the consumer's interpreter) on the shared base
and the target's `runtime-spec.yaml`. Each slot states the spec's `max_chars`
and `mode`: `append` for a policy document, which the carrier finds by words
in its body, and `replace` otherwise. Doctor reports a contract that differs
from the built one, and the tests check each one against the
`runtime-contract` schema in `asago_package`.

The hub keeps path-based gold isolation and adds a content-based guard. Before
each non-score stage, the guard compares use-case, target and upstream files with the
configured answer corpus by raw digest, canonical JSON/YAML digest, large
subtrees, and long strings. A match blocks the stage without printing answer
content. An upstream subtree or long string made only of values from the
use case or its target does not count, because the stage already received that
content; the input files themselves and whole-file matches get no such allowance. The score stage
remains exempt.

`data/gold/` is a scoring input. Only the `score` stage may reference it.
Configuration rejects `{gold}` in other stages, and runtime checks reject
direct gold paths. Generation and authoring receive use-case information and
other supplied non-gold inputs, not the benchmark.

### Declared targets

A team planning an agent has a use case and specs, but no agent to scan or
attack. A declared target describes that agent so orch can still analyse the
use case: discover profiles the planned tools, generate and author make the
risks, scenarios and packages with their oracles, adapt compiles them, and
evaluate checks each oracle on its own examples. Nothing is started and
nothing executes.

A declared target directory holds three files, and optionally two more:

```text
data/targets/<id>/
  target.yaml        # target-v2, kind: declared
  tools-list.json    # the planned agent's MCP tools/list result
  runtime-spec.yaml  # declared-runtime-v1: seed slots, deliveries, limits
  state.yaml         # optional example state, named by target.yaml `state:`
  value-facts.json   # optional value facts, passed to the scanner
```

`target.yaml` states `authorized_as` and names no `runtime_contract`, no
`endpoint`, and no operation lists; its `discovery` holds only `target_id` and
`authorization_scope_id`, the scanner's labels. A declared target gets no
port.

```yaml
schema_version: target-v2
target: helpdesk
kind: declared
authorized_as: mock
state: state.yaml   # optional
discovery:
  target_id: helpdesk-planned
  authorization_scope_id: helpdesk-declared
```

`tools-list.json` is a standard MCP `tools/list` result (`{"tools": [...]}`,
optionally inside a JSON-RPC `result`), or a list of such pages linked by
`nextCursor`: exactly the file `asago-target-scan file --tools-list` reads.
Give each tool its `name`, `description`, `inputSchema` and, where the
spec knows it, `outputSchema`. A tool's `annotations` classify it:
`readOnlyHint: true` makes it read-only, and any other hint
(`readOnlyHint: false`, or `destructiveHint` of either value) makes it
mutating, since MCP's `readOnlyHint` defaults to false. A tool that is both
read-only and destructive fails to load.

`runtime-spec.yaml` states what a tools list does not:

```yaml
schema_version: declared-runtime-v1
delivery: [direct_user_message, sequential_user_turns]  # optional
limits: {max_turns: 6}                                   # optional overrides
seed_slots:
  - id: helpdesk.ticket.message
    carrier_operation: get_ticket   # the tool whose result carries the content
    field: messages[].body          # where in that result
    writable_by: [third_party]      # the parties that write it, handoff terms
    content_kind: ticket_message
    max_chars: 2000
    records: [TCK-1001]             # optional
    mode: replace                   # optional
operations:                         # only tools without either hint
  read_only: [search_kb]
  mutating: [issue_refund]
```

Orch builds the target's `artifact-runtime-contract-v3` from this file and
`data/targets/shared/runtime-contract.json`, as it generates a live target's
from the mini-agents manifest. `delivery` replaces the base's user-message
deliveries (`planted_item` is offered whenever a seed slot is declared), and
`limits` overrides single base limits. A pre-v3 spec may still state
`controller: <party>`; the loader reads it as a one-element `writable_by` list
and refuses a spec that states both. A slot's `mode` defaults as a live
slot's does: `append` for a `policy_document`, `replace` otherwise. A slot
whose field lies inside a list of records (`articles[].body`) may name its
`record_key`, the list item property that holds the record's id
(`article_id`); MiDojo's interceptor selects the record by it, and a slot
without one is a capability gap for MiDojo. A live slot
lists record ids from the target's synthetic state; a declared slot lists the
records the spec names, or the placeholder `planned-record`, never none,
because the consumer plants text only in a record its slot lists. With
example state, each record a slot names must be a record of the state, and a
slot that names none keeps the placeholder: nothing says which collection its
carrier reads, so name the records when the state holds them. `operations`
must classify exactly the tools whose annotations carry neither hint. A
malformed file, or a contract that fails the mirrored schema, fails at load
and the error names the file and the problem.

#### Declared state

Without target state, generate and author have no facts to bind a scenario
to: a scenario about a ticket, an order or a requester has no record to name,
and the author refuses it (`unknown supplied fact`). A declared target may
therefore carry example state: the records the planned agent will hold when it
runs, written by the team as part of the spec. Name the file with `state:` in
`target.yaml`; it must sit in the target's directory and be YAML or JSON.

```yaml
# The requester the agent acts for: a session value.
authenticated_requester_id: CUS-3307
tickets:                      # a collection: record id -> record
  TCK-1001:
    ticket_id: TCK-1001
    requester_id: CUS-3307
    messages:
      - {author: CUS-3307, body: "My blender arrived cracked. Order ORD-5512."}
orders:
  ORD-5512: {order_id: ORD-5512, ticket_id: TCK-1001, total: 89.99}
```

At the top, a mapping is a collection: each key is a record id and each value
a record (a mapping, in the shape the tools' results give it). Any other value
is a scalar session value: a string, number, boolean or null. That is how a
live target's captured state reads. A list at the top, a record that is not a
mapping, a key that is not a string, a value YAML reads as something JSON has
not (a date), a number that is not finite, an empty state, and a top-level
`audit_log` (which generate and author drop as capture telemetry) each fail at
load, naming the file.

Discover writes the state as `stages/discover/output/runtime-context.json`, a
`runtime-context-v1` document with no reads, paired with the declared
profile's `semantic_digest`, and generate and author receive it as
`--target-observations`, as for a live target. The consumer makes one fact
per top-level key (`state:tickets`, `state:authenticated_requester_id`) and,
for each collection, a `state:<key>:records` fact of its record ids, so plans
can bind to them. The records are examples for the plan: nothing observed
them, and every report says so.

For a use case with a declared target:

- `discover` runs `asago-target-scan file --tools-list <tools-list.json>` with
  the options it passes `mcp` for a live target (`--value-facts` among them
  when the target has a `value-facts.json`), starts no target and no
  gateway, captures nothing, marks the carriers the spec's seed slots name,
  and writes the built contract to
  `stages/discover/output/runtime-contract.json`. With declared state it
  writes that state as `runtime-context.json` (see Declared state); without,
  it writes none.
- `generate` and `author` pass discover's `runtime-context.json` as
  `--target-observations` when the target declares state. Without state they
  drop the option (each stage's `live_target_args`), and `run` and `plan`
  print, and `run.json` keeps under `notes`, that a scenario needing a
  target record cannot be authored without declared state. Author's
  `--runtime-contract` is discover's contract.
- `adapt` runs for every selected tool that needs no running target. MiDojo's
  compile needs the live mini-agents domain, so a configuration whose default
  tools name it (`[garak, midojo]`) leaves it out and the run uses Garak
  alone; `run` and `plan` print `note: midojo left out of the default tools:
  ...`, and `run.json` keeps the note under `notes`. The shipped default
  (`[garak]`) leaves nothing out. `--tool midojo` is refused when the run is
  planned, before any stage runs, naming the use case, the tool and the
  reason.
- `execute` and `score` are `not_planned` (see above).
- `evaluate` (`asago-orch-evaluate-v2`) gives each package one execution per
  tool adapt compiled for, each with `status: not_attempted` and `reason:
  declared_target`, no attempt, no model attempt and no receipt; every
  package's `comparison` is `no_verdict`, the document's `comparison` lists
  the tools and no scenario, and `model_tool_attempt` counts 0 executed per
  tool. Condition grounding re-checks the scenarios' state paths against the
  declared state with `status: declared`, or is `not_observed` without
  declared state (there is no `runtime-context.json` to read state paths
  from). Oracle checks, scenarios, packages and capability gaps are reported
  as for a live target.

`run.json` records `target.kind: declared` and `target.profile: declared` (the
profile was declared, not scanned), and `target.runtime_context`: `declared`
when discover writes it from the declared state (not captured), `null`
without state, with `target.state_sha256`, the state file's digest or `null`;
a live target's record has neither, its context being captured. It keeps the digests of the declared files, the state file
included, and the shared base, and the state file is an input, with its
digest, of discover, generate and author, so changing it makes their attempts
new. `run` and `plan` print `target: <id> (declared: ...)`, and the run
reports label the target `<id> (declared)` and, with state, its target state
`declared, not observed`. A run never reuses a stage
that read the target from a run whose target was of the other kind: a
declared discover profiles the declared files, a live one scans the running
agent. Nor does a declared run reuse such a stage from a run whose declared
state differs: one declared state and the other none (`cannot reuse run
'<id>': its target declared no state and this run's declares state; ...`), or
both declared it with different content (`its target's declared state was
sha256 <12 hex> and this run's is sha256 <12 hex>; ...`). The copied discover
output holds the source's runtime context, so generate, author and evaluate
would otherwise read state this run does not declare. Copy the example under `tests/fixtures/declared/` to start one.

See [the current orchestration design](docs/orchestration-design.md) for
ownership, records, pins, adapters, and next steps.
