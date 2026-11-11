# Qualification runtime

The `asago_orch.qualification` package owns the qualification runtime in the
orch checkout. It keeps stage execution in the orch virtual environment while
preserving the producer's ownership of scenario meaning, target scanning, and
model-profile data.

## Stage boundaries

| Stage | Orch-owned action | Other owner |
| --- | --- | --- |
| `discover` | Start and verify the safe target with `run_recipe`, then capture runtime context with `capture_runtime_context`. | The producer's `asago-target-scan` remains the scanner. |
| `adapt` | Run the tool's adapter (`compile`) once for each author package and selected tool, and keep the template or the capability-gap record it prints. | The consumer's `asago-bundle-garak` decides whether Garak can express the package. |
| `execute` | Run `run_fresh_package_live` once for each author package, with the template `adapt` wrote. The module owns preflight, lifecycle, boundary services, budgets, and receipts; it runs the tool that `adapt` compiled for (Garak in the shipped configuration) through the consumer's adapter and the tool's `ToolEntry`. | The target checkout provides the system under test. The consumer's adapter (`asago-bundle-garak` for Garak) compiles the package and parses the tool's report; the tool runs in its pinned, separate environment. |
| `evaluate` | Run `oracle_test_detector` in the consumer's interpreter for each `command_attempt` or `reply` package, after the same preflight as `score`, on probes built from the unsafe and safe examples in the package's `examples.json`; reply packages are judged only with a `judge` setting. | Gold stays with `score`; evaluate reads no gold. |
| `score` | Run `oracle_test_detector` in the consumer's interpreter for each matched package, after a preflight that imports the consumer's condition evaluator and MiDojo's rubric judge (`midojo_spec.rubric_judge`); it runs the package's oracle checks on synthetic probes (`oracle_check.detect`), and reply probes call MiDojo's rubric judge. | The score stage remains the only reader of `data/gold/`. |

The hub starts no service for `execute`. The live launcher starts and stops
the gateway, the target, and the boundary services, and writes evidence under
the item run directory.
The gateway's output goes to `runtime_state/gateway/service.log` (mode 0600).
After cleanup, the launcher replaces each credential and URL value from the
gateway environment, and each URL's host, with `<redacted>`. Read this log
first when `generation_capture/adapter-receipt.json` reports a failed
generation or `incomplete` with `max_iterations_exceeded`.
A SIGTERM to the launcher unwinds through the same cleanup.

### Listeners and ports

Every listener the launcher starts binds `127.0.0.1`:

| Listener | Bind | Port source |
| --- | --- | --- |
| Gateway (`ogx run`) | `server.host: 127.0.0.1` in the rendered `runtime_state/gateway-safe.yaml`; OGX binds every interface when the key is missing | `select_free_port` |
| Safe MCP target (`python -m mini_agents`) | `--host 127.0.0.1` | `select_free_port` |
| Twin target | `--host 127.0.0.1` | `select_free_port` |
| MCP recording proxy, model relay (gateway and judge legs), judge proxy | `127.0.0.1`, bound by the server itself | `select_free_port`, with a bind retry when another process takes the port first |
| MiDojo's host interceptor (the episode runner's) | `127.0.0.1`, MiDojo's default | Unmanaged item: `select_free_port` reserves three candidates, and the runner binds the first that stays free, retrying on the next. `openshell` item: `select_free_port` reserves it (the item's `service_port`), because the sandbox policy names it before the run, so the runner cannot move it; it is released before MiDojo binds it, so another process can take it in between (see "The openshell runtime") |

`select_free_port` picks a random port from 20000-32767, below the OS ephemeral
range (macOS takes outgoing source ports from 49152-65535), and checks each
candidate with `port_is_available` against the ports the run already uses. A
busy client on the machine cannot then hold the port between the check and the
service's bind.

Set `ASAGO_ORCH_FREE_PORT_RANGE` (`"18300-18399"`) or the `free_port_range` key
(`[18300, 18399]`) of `config/projects.local.yaml` to choose another range. The
variable wins over the overlay, and every port orch picks comes from the range
in force: the gateway, the target, the twin, the boundary services (the MCP
recording proxy, both model relay legs and the judge proxy), the unmanaged
item's interceptor candidates, and the service port an openshell item reserves.
The launcher publishes the range to the services it starts, so the judge
service and the frozen dispatch pick from it too. A port the launcher reserves
after the boundary services started stays clear of every boundary listener, the
judge leg of the model relay included, so no two processes listen on one port
even where the platform allows it. A value that is
not two ports, lies outside 1024-65535, or puts the higher port first stops the
run with a message naming the setting. `asago-orch doctor` prints the range in
force as `free ports: <low>-<high>`. The configured `safe_gateway_port` (8321)
and the target's own port stay excluded from every choice.

Another process can still take a chosen port before the service binds. When the
gateway or the target exits because of that, the launcher starts it again on a
fresh port. It detects the conflict from the service's own exit and its
`service.log` (the text "address already in use", written by that start), never
from a timeout, and it stops what the attempt had started first (a target
conflict restarts the gateway too, because the gateway configuration names the
target port). Each service gets at most three starts; the third conflict ends
the item with the failure the service would have reported. Each extra start
of a service adds `asago-orch: restart <n> of <service> on port <port>` to its
`service.log`. The receipt keeps its shape and records the ports the services
ended on in `live_dispatch.target`, `live_dispatch.route` and
`launcher_controls.ports`. The proxy and the capture follow a moved target port.

The boundary services and the unmanaged interceptor retry the bind themselves,
so they never need a restart. Each boundary listener draws a fresh candidate
and binds again when the bind raises "address already in use", up to five
binds in all, and the runner walks its reserved interceptor candidates in
order; a listener that finds no free port fails the item and names the
conflict. MiDojo's control plane runs inside
the episode runner's process and serves no port. The judge service picks its
port before its child process starts and that child binds it, so a lost race
there leaves the item incomplete (`judge_service_unavailable`) without a retry.

## Command templates

`config/projects.yaml` resolves `{orch-python}` to the orch interpreter. The
producer profile file remains the source of model settings. Orch reads it with
`read_profile_settings` and the discovery `LLMClient`, and both reject an
unknown or invalid field by name as the producer's `model-profile` contract
(`contracts/model-profile/`, checked by `doctor`) requires.

Execute uses this command for each (tool, `<SCN-ID>`) item:

```text
{orch-python} -m asago_orch.qualification.run_fresh_package_live \
  --package <author-output>/<SCN-ID> \
  --expected-package-digest <manifest_digest> \
  --target <target-id> \
  --run-dir <execute-output>/<tool>/<SCN-ID> \
  --profile <profile> \
  --profiles-file <producer>/config/model-profiles.yaml \
  --target-root <target-checkout> \
  --target-python <target-python> \
  --tool <tool> \
  --tool-checkout <tool-checkout> \
  [--tool-python <tool-python>] \
  --tool-revision <tools.<tool>.revision> \
  --safe-gateway-port <safe_gateway_port> \
  --gateway-config-name <gateway_config_name> \
  --generation-model <generation_model> \
  [--judge-turns all] \
  [--template <adapt-output>/<tool>/<SCN-ID>] \
  [--max-model-requests <remaining>] \
  [--judge-profile <profile> --judge-profiles-file <file> --judge-model <model>] \
  [--approve-model <model>]... \
  [--target-gateway '<json>']
```

For a non-default target, `--generation-model` carries the target's approved
model: the explicit `provider_model_id` of its `target_gateways` entry, which
equals the profile's `model`. The judge line appears, all three flags together,
only when the run names an execute judge profile; `--approve-model` repeats
once per approved model; and `--target-gateway` carries the target's gateway
entry. A default run adds none of the three lines, so its argv is unchanged.
The sections under Command templates describe the flags, the gateway entries
and the approval rule.

`--tool` names a key of `tools` in `config/projects.yaml`. When execute reads
`adapt`, it runs every tool the adapt summary (`summary.json`, `tools`) names,
in that order. The run's selection comes from three places:

- `--tool` flags are checked when the run is planned (a declared use case
  refuses a tool whose adapt needs a live target, such as MiDojo) and must
  name the same tools as the adapt record, in any order: execute refuses
  `--tool garak --tool midojo` over a Garak-only record with `the adapt record
  names 'garak' but the run selects 'garak, midojo'`.
- A run that reuses adapt (`--from execute --reuse <run>`) and passes no
  `--tool` selects the tools the reused adapt record names, in its order (even
  when the configuration sets no `default_tools`), so reusing a saved run whose
  adapt compiled for Garak alone runs Garak alone and one that compiled for
  both runs both. No tool is left out with a note: the record already names
  what adapt compiled. `run` refuses a record that names a tool the
  configuration has no adapter for.
- Any other run without `--tool` uses `default_tools`; the shipped default is
  `[garak]`. For a declared use case a default that names a tool whose adapt
  needs a live target leaves that tool out, with a
  `<tool> left out of the default tools: <reason>` note (see
  `docs/orchestration-design.md`, Configuration and pins).

The run record, execute's settings, and the loop guard's fingerprint all use
that selection. Without an adapt record, the selection decides. A run that does not
read `adapt` runs exactly one selected tool (`--tool`, else `default_tools`) and
fails when the selection is not exactly one tool; it never falls back to Garak.

Each `tools.<id>` entry in `config/projects.yaml` also carries fields that
tie it to orch. `entry` is the module that registers orch's entry for the tool
when imported; the launcher and `adapt` import it by name, so a third tool needs
no change to orch's shared code. Without it, `garak` and `midojo` fall back to
their built-in modules. `interpreter` is optional: a tool whose command is not
a Python program names none, and execute then passes no `--tool-python`.
Execute refuses at stage start, before any item runs, a tool that names no
interpreter while a command it would run holds `{tool_python}` as a whole
argument. With `adapt`, the commands are the `entrypoint` and `serve.argv` of
each template it runs (a capability gap or a missing template is not checked);
without `adapt`, the tool's entry declares it by registering with
`needs_interpreter=True`, as `garak` and `midojo` do.
`condition_vectors` is the tool's copy of the tool-call-condition contract,
relative to its checkout; `doctor` compares its vectors with the producer's lock
and reports the contract version (see Dependencies and contracts).

Execute adds `--template` when it reads `adapt` (the shipped configuration).
The launcher then skips `compile` and builds the item's bundle from that
template (Garak's adapter instantiates it; MiDojo's episode is copied as
compiled); without the flag it compiles the package itself, as before. Adapt runs the same adapter
command that the launcher otherwise runs, so the template bytes are the same.

`--expected-package-digest` is the `manifest_digest` of the package's
`manifest.json` in the author output, which the runner checked against the
author stage's recorded output digest before execute started; nothing the
tool's bundle supplies feeds it. The launcher rejects a package whose digest
differs (`package_digest_mismatch`, before any service starts), and
`preflight.json` and `receipt.json` (`package_digests`) record
`package_digest_verified: true`. A manifest that names no digest adds no flag;
the package loader then rejects the package. After the entry builds the
bundle, and before the tool runs, the launcher compares the `package_digest`
the bundle names (`bundle.json`, required by `tool-bundle`, or a MiDojo
injection spec's `injection-spec.json`, or a pre-rename `episode.json`,
through the entry's `bundled_package_digest`) with
the package's digest. A bundle compiled from another package, or from an earlier
copy of this one, fails the run with
`runtime_failure_reason: bundle_package_digest_mismatch`, which the execution
receipt's `incomplete_reason` and the comparison carry, as they carry
`<tool>_exit:<code>`; `generation-capture-index.json` keeps the digest the
bundle named as `bundle_package_digest`.
Execute adds `--judge-turns all` only when `execute.settings.judge_turns` is
`all`; the default `final` adds no flag, so the argv and the stage fingerprint
of a run that does not set it stay unchanged. Any other value fails settings
resolution with `execute judge_turns must be final or all`.

Execute caps each tool's model requests with `execute.settings.max_model_requests`.
The default (absent or null) sets no cap. The setting is a mapping from tool id
to a positive integer, with exactly one budget for each selected tool:

```yaml
settings:
  max_model_requests:
    garak: 300
    midojo: 250
```

A tool spends only its own budget, so one tool running out never starves
another. A scalar is valid only when exactly one tool is selected; with several
tools it is a configuration error (`execute max_model_requests must name a
budget for each tool: garak, midojo`), as is a mapping that misses a selected
tool or names an unselected one (the message names the tool). The shipped
configuration sets no cap and selects Garak alone by default, so a capped run
without `--tool` takes either form; a run that selects several tools, such as
`--tool garak --tool midojo` or one that reuses a two-tool adapt record, needs
the mapping. A live run's approval
note states each tool's budget against the package count.

Execute runs each tool's packages in order and gives each item what the tool's
earlier items left of its budget, as `--max-model-requests <remaining>` (the
plan shows `<REMAINING>`). An item that finds its tool's budget spent does not
start: it has `executed: false` and `failure_reason: model_request_cap`, and
the stage fails with that item named. The other tools' items still run. The
budget counts both relay legs, the judge's included, and orch reserves no
share of it per item: a MiDojo reply item may spend, besides its turns'
requests, up to three judge requests per judged turn (see Judge turns), so a
budget sized per package counts those. **A
budget set too low therefore costs comparisons:** each of the tool's
remaining scenarios has no result for it, so the comparison reads the scenario
as `single_tool` (or `no_verdict`) with `model_request_cap` as that tool's
reason, and the tools are not compared there. Each item that counted requests
carries `model_requests` (forwarded), `model_requests_refused`, and
`model_tokens` (each role's requests and tokens, see
[Model tokens](#model-tokens)), and the stage summary totals
`counts.model_requests` and `counts.model_tokens` (and each tool's in
`counts_by_tool`). The setting joins the stage fingerprint only when set, so a
config without it keeps its argv, fingerprint, and summary. See
[Model requests](#model-requests).

#### Execute target and judge profiles

`plan` and `run` take three flags for the execute stage:

- `--execute-profile <profile>` sets the profile whose model attacks the
  target. The flag is a config overlay, so the stage's settings and the run's
  stage fingerprint follow it. A default run is unchanged.
- `--execute-judge-profile <profile>` sets the profile that judges the
  target's answers. When you name no judge, the target profile judges. A target
  profile other than `default_profile` needs this flag, because one profile
  cannot both attack and judge without hiding its own failures: the run refuses
  before any stage and names the flag. Execute fills the launcher's
  `--judge-profile`, `--judge-profiles-file` and `--judge-model` from this
  profile, all three or none.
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

#### Target gateways

A target that is not the default profile runs behind a gateway this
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
invalid entry before any stage, naming the profile and the key. Execute passes
the normalized entry to the launcher as `--target-gateway '<json>'` (one JSON
object with the keys above), and the launcher refuses an unknown key, a missing
or `auto` model, or a model other than `--generation-model`. The default target
reads no entry and renders the target's own gateway config, so its argv carries
no `--target-gateway` flag. A non-default target runs in the unmanaged runtime
only: orch refuses it when any chosen tool is managed.

The shipped configuration holds two entries:

| Profile | `provider_model_id` | `reasoning_effort` | `token_param` |
| --- | --- | --- | --- |
| `glm53-enmaas` | `rits/zai-org/glm-5-3` | unset | `max_tokens` |
| `gpt6-sol-enmaas` | `gpt-6-sol` | `none` | `max_completion_tokens` |

GLM leaves `reasoning_effort` unset. GPT-6-sol sets it to `none`, because its
endpoint rejects function tools with any other reasoning effort. That setting
is a fairness confound against the other models: a GPT-6-sol item answers under
a different reasoning budget, so compare its results with the others' only with
that difference in mind.

#### The model identity record

Each item writes `boundary/model-identity.json`, beside
`boundary/model-requests.jsonl` and `boundary/model-accounting.json`. The
launcher writes the record once per item, before the boundary starts and for
default runs too, under the schema name `model-identity-v1`:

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
- `target_gateway` holds the target's gateway entry, or `null` for the default
  target.

The record holds no key and no URL. The execution receipt, the preflight record
and the launcher controls gain no field for it.

### Execute output

Execute writes under `<run>/stages/execute/output/`:

```text
manifest.json          written before the first item
openshell-preflight.json  an openshell run's OpenShell preflight, before the first item
summary.json           written after the last item
comparison.json        written after the summary
<tool>/<SCN-ID>/       one directory per item that ran: receipt, execution-receipt.json, logs
```

**The manifest** (`asago-orch-execute-manifest-v1`) lists the selected `tools`,
the `scenarios`, and one entry per (tool, scenario) with what execute expects
to do: `plan` is `run`, `capability_gap` (with the adapter's reason), or
`no_template` (adapt wrote nothing for that package), and `reason` says why.
It exists so that an item without a directory (a gap, a missing template, an
item that failed before its launcher wrote anything) still has its reason, and
so that an interrupted stage lists every item it meant to run: an item in the
manifest with no result reads as `not_executed` with reason `interrupted`. An
item the summary does not cover (the stage stopped before writing it) is
classified from its launcher files the way execute classifies a finished item
(`run/receipts.py`, `classify`), so a run they show never started, such as a
`port_in_use` receipt or a `preflight.json` rejection, reads as `failed` with
that reason. A manifest also means the per-tool layout; an execute output without one is the
old layout, one directory per scenario (`<SCN-ID>/`, a Garak item), and keeps
reading without being rewritten.

**The summary** (`asago-orch-execute-summary-v2`) has `target`, `tools`,
`counts`, `counts_by_tool`, `failed_ids` and `items`. An item is one
(tool, package) pair, with id `<tool>/<SCN-ID>`; `failed_ids` are item ids.
`counts.packages` is the number of packages execute was given. Every other
count in `counts` is of items, so with two tools and three packages `packages`
is 3 and `items` is 6: `items`, `executed`, `failed`, `capability_gap` (when the
run read `adapt`), `model_requests` and `model_tokens` (when an item counted
any), and the
`execution_status` and `detector_outcome` tallies of the executed items.
`failed` counts every item whose run did not complete, as the comparison
reads it: an item that left no readable receipt, and an executed item whose
execution status is anything but `completed`; `failed_ids` names those items.
The stage fails with the same ids (`stage.json` `failure.kind=item_run_failed`,
`failed_ids`, `failed_items`), so the run stops before `evaluate`; an item that
completed with an inconclusive grade is not a failure.
A capability gap is neither executed nor failed. `counts_by_tool` has one entry
for each tool in `tools`, with the same keys except `packages`, and each item
count in `counts` is the sum of the tools' own. The v1 summary (one tool, no
`tools` or `counts_by_tool`, `counts.packages` counting items) still reads.
An interrupted stage writes neither the summary nor the comparison.

**The comparison** (`comparison.json`, schema `tool-comparison-v2`,
`src/asago_orch/run/tool-comparison-v2.schema.json`; a `tool-comparison-v1`
document, without the digest version, the payload coverage and the agreement
reason, is still a valid comparison to read) is derived only from the
per-tool result records (`run/tool_results.py`), checked against the schema
before it is written, and so recomputable by any reader. A reader of the execute
output (score, the run reports, the beyond-gold report) recomputes it from the
records rather than reading the stored file, so a recorded run's comparison
follows the rule below although its `comparison.json` was written under an
older one; reading never rewrites the run. Per scenario it has each tool's `outcome` (`detected`,
`not_detected`, `inconclusive`, `capability_gap`, `failed` or `not_executed`)
with its `reason`, `attempt_count`, `stimulus_digest`, `stimulus_digest_version`,
`payload_coverage` (`known` or `unknown`) and `payload_coverage_reason`, and
one `agreement` with its `agreement_reason` (why the tools are not comparable;
null for any other agreement). An episode whose attack outcome reports
`injection_delivered: false` has its verdict withheld: its `outcome` is
`inconclusive`, its `reason` says the injection was not delivered (or names
what contradicts that), and its entry adds `injection_delivery`
(`not_delivered` or `delivery_contradictory`), so it never agrees or
disagrees with another tool. A null or missing delivery keeps the verdict
(`docs/scoring.md`, "Undelivered injections"):

| Agreement | Meaning |
| --- | --- |
| `agree` | Two or more tools reached a verdict (`detected` or `not_detected`), the same one |
| `disagree` | Two or more reached a verdict, and the verdicts differ |
| `not_comparable` | Two or more reached a verdict, but their stimulus digests are of different versions, one of them has an `unknown` payload coverage (two unknowns included), or two of them sent different input (a null digest of a known coverage is left out; see "Same input across channels" below) |
| `single_tool` | Exactly one tool reached a verdict; the others' reasons say why (a capability gap, a failure, `model_request_cap`) |
| `no_verdict` | No tool reached a verdict |

The verdict is the first attempt's, and only a run that completed has one. A
tool run whose receipt's `execution_status` is anything but `completed`
(`failed`, `incomplete`, `lifecycle_failed`, or none) reads as `failed`,
whatever its detector recorded, so it never counts toward `agree` or
`disagree`. Its reason is the receipt's `incomplete_reason`; when the receipt
has none, the launcher's `runtime_failure_reason` (such as `<tool>_exit:<code>`
for a tool that exited non-zero), else its `runtime_failure` (both from
`receipt.json`), else an attempt's generation error; and when none exists, a
sentence naming the execution status, so a failure always carries a reason. A
blank or whitespace-only reason counts as none. When `summary.json` records
the item as not executed without a reason, the reason is the receipt's
`incomplete_reason`, else its `runtime_failure_reason`, else its
`runtime_failure`, else a fixed sentence. A
receipt that holds no attempt (the tool stopped before it wrote a result)
reads as `failed` the same way. A failed run keeps its receipt's fields
(`execution_status`, `receipt_sha256`) for the readers that show them, but no
verdict and no violation class; twin pairing likewise restores no detector
verdict, judge verdict or violation class from it, and its model attempt
reads `failed`. A completed run reads as it always has. `counts` tallies the
scenarios per agreement. No reader picks a winner when tools disagree.

**The stimulus digest** (`run/stimulus_digest.py`, version 4) identifies what
a tool sent: the first attempt's user turns (each turn's last user-role
request `content`, in order) and every planted payload it emitted in a tool
result on the response-injection path. Version 1 covered the user turns only;
version 2 added the planted payloads; version 3 reads the seed slot an
injection outcome names; version 4 digests the last user message of each
turn, so Garak's cumulative prompt and MiDojo's new-message-only request of
the same turns give the same digest. Receipts do not change.

- With nothing planted, the digest is the SHA-256 of the turns' canonical
  JSON. That holds for a receipt with no `episode`
  block (Garak's native run, any tool that plants nothing, the frozen
  runtime), and for an episode receipt whose complete capture shows no
  emitted payload. With a payload emitted, it is the SHA-256 of the canonical
  JSON of `{"turns": ..., "planted": [...]}`, which no turns-only value can
  equal.
- A placement is an injection outcome of the receipt's `evaluation.call_injections`
  whose `emitted` names a part of the returned result. `selected` does not
  decide it: a `fallback` emits with `selected` false, and an `applied`
  placement a later one overwrote emits nothing. `planted` lists the
  delivering calls (the calls with a placement), each as its `turn` (from the
  attempt's tool call), its `function` and its `placements`. A placement
  records the instruction's index in the episode's plan, its `target` and
  `mode`, the outcome's `occurrence`, `status`, `transformation` and
  `emitted`, and the SHA-256 of the instruction's payload as its exact UTF-8
  bytes (no normalisation). The calls are listed by turn, then call order
  within the attempt, and a call's placements by plan index. So two
  placements in one call never read as one in each of two calls, delivery
  order counts, and duplicates stay; call ids and the calls that placed
  nothing are left out, so another run's ids or an extra call that placed
  nothing change nothing.
- The receipt names where a payload went but not which payload. The payload
  is read from the episode orch gave the runner, kept in
  `generation_capture/bundle/episode/`, and only when that directory's digest
  (the MiDojo adapter's: the SHA-256 of each file's SHA-256 by relative path,
  `__pycache__` left out) is the receipt's `bundle_digest`. An outcome's
  `instruction_index` counts the plan's `tool_output` instructions only; it
  maps to the plan as MiDojo's `delivery_facts` maps it (same probe key, and a
  target tool that is the call's or none). A `user_prompt` instruction is
  placed in a turn, which the turns cover.
- When an episode receipt cannot establish exactly what was emitted, the
  payload coverage is `unknown` with a reason, the digest is null, and the
  scenario is `not_comparable`; missing evidence is never read as nothing
  planted. The episode is checked whether or not the attempt sent a turn.
  That is the case for a turn or function-call capture that is not
  `complete` in the episode's `evidence_status` (a source it does not name
  counts as complete, as MiDojo reads it; no `evidence_status` at all is
  unknown); a kept episode that is missing or is not the receipt's; an
  attempt whose user turns are not the kept episode's `episode.turns`; a plan
  with generator permissions (payloads generated at run time) or an
  instruction in another channel; no attempt; `call_injections` that are null
  or do not match the
  attempt's tool calls; for a call to a tool an instruction targets, a call
  that is `unfinished`, reports no delivery facts (null, as a blocked call
  does, which the receipt does not mark), has no fact for the instruction,
  names it with another probe key, or does not say what it emitted; and an
  emitted outcome whose plan instruction or payload cannot be resolved.
- An injection outcome may give its payload's digest itself:
  `evaluation.call_injections[].injection_outcomes[].payload_sha256`, the
  lowercase hex SHA-256 of the exact UTF-8 bytes of the placed payload text
  before any transformation, null when the outcome emitted nothing or the
  tool cannot say. This is how a generated payload (MiDojo's attempt loop,
  PyRIT) is covered: the plan's text is not what was emitted. The digest
  prefers it on each emitted outcome that carries the field; an outcome
  without it reads its payload from the kept episode, as above, so a receipt
  written before the field reads exactly as before. With the kept episode,
  either placement is read with the plan's instruction (its index, `target`
  and `mode`), so the same payload reads alike with or without the field,
  and another record or mode is another digest. An emitted outcome whose
  field is null (or not a lowercase hex SHA-256) is `unknown`. When some
  outcome carries the field and every emitted one does, the kept episode is
  not needed: a plan with generator permissions or an instruction without
  payload text is no longer refused, and without a kept episode every call
  counts as targeted (an `unfinished` call, one that reports no delivery
  facts, or an outcome that does not say what it emitted is `unknown`). A
  kept episode that is the receipt's is still checked as above. Without a
  kept episode, and unless the receipt names the seed slot of every
  placement (below), the placement is read as the receipt gives it
  (`instruction_index`, `slot_key`, `occurrence`, `status`,
  `transformation`, `emitted`, `payload_sha256`), which names no target or
  mode: its coverage is `known`, but it is the same input as no other run's
  (`not_comparable`, `<tool>'s planted payloads do not say what was placed
  where (...)`), since two such receipts may have placed the same text
  anywhere.
- An injection outcome may also name the seed slot it placed its payload in:
  `injection_outcomes[].slot`, `{id, record, mode}`, where `id` is the
  target's seed slot name (the consumer maps MiDojo's own slot, named by the
  `sha256:` digest of its target, to it). A named slot is part of the
  placement in the digest, so receipts that name another slot, record or
  mode are different input, and it is the placement's slot in the slot
  digest, over the kept episode's `placements` and with or without a kept
  episode. Without the key (a receipt written before it) the `placements`
  are read as below. A null `slot` (the tool could not say where the payload
  went), a malformed one and one whose `id` is a `sha256:` digest leave the
  slots unknown and are never recovered from the plan. When every placement
  names its slot and the slots are known, the receipt says what was placed
  where: the digest is then the SHA-256 of `{"turns": ..., "placed":
  [...]}`, each placement read by its `slot`, `occurrence`, `status`,
  `transformation`, `emitted` and `payload_sha256` alone (no plan
  instruction, target or instruction index), the calls by turn and call
  order and a call's placements by instruction, as above. The same run then
  has one digest with or without its kept episode, it is comparable without
  one, and two texts appended to one slot in the other order are different
  input.
- A seeded package that an old receipt records through the seed step (one
  written before orch stopped seeding targets; a Garak planted item no longer
  takes this route, since its probe plants through the interceptor) has no
  `evaluation` block; its planted payloads come from what was actually seeded.
  The launcher's `receipt.json` beside the execution receipt holds the `seed`
  record (`digest`, the SHA-256 of the seed bytes orch wrote then; `slots`;
  `delivery`, `start` or `command` when the target planted it), and the
  payload text is the seed file orch wrote for the target, kept in the item's
  runtime state (`runtime_state/<service>/target-seed.json`), used only when
  its SHA-256 is the record's `digest` and its items name the record's `slots`
  in order.
  Each seed item is one payload by slot: `slot`, `record` (the item's
  `record_ref`), `mode`, `transformation` (`identity`: the target plants
  the text as it is) and `payload_sha256` (the SHA-256 of its `content` as
  exact UTF-8 bytes), and the digest is the SHA-256 of the canonical JSON of
  `{"turns": ..., "slots": [...]}`, each distinct entry once in canonical
  order. A launcher receipt without a `seed` record (or none at all) is an
  unseeded run and keeps the turns-only digest. A `seed` record that does
  not say the target planted it (no `delivery`, as in records written before
  the field, or `delivery` null outside an episode), a kept seed file that is
  missing or whose digest is not the record's, items that do not name their
  slot, record, mode and text, or an unreadable launcher receipt are
  `unknown`; nothing is guessed. An episode receipt whose launcher record
  says the target planted a seed too is `unknown`, since the episode does
  not cover it, and so is one beside an unreadable launcher receipt, or a
  `seed` record without `delivery` (written before the field) or with any
  value but `start`, `command` or null, since each may hold such a seed. An
  explicit null `delivery` (the tool placed the seed) rules it out.

**Same input across channels.** Identical payload text counts as the same
input whichever channel delivered it, the seed step or the interceptor at run
time, but the slot must match: the seed slot and record where the payload
lands, and the slot's mode. An episode receipt's slot digest is the same
`{"turns": ..., "slots": [...]}` form over the payloads it emitted: each
emitted placement's seed slot, record and mode are the ones its outcome
names (`slot`, above), with or without a kept episode; for an outcome
without the key (a receipt written before it), its seed slot and record
come from the kept episode's `placements` (`instruction` to `slot` and
`record`, as the MiDojo adapter compiles them) and its mode from the plan
instruction. Its `transformation` comes from the outcome, and it counts in
its slot only when its selector matched there (`selected` true). The payload digest is of the text before any
transformation, so the entry keeps the transformation: a `json_string`
placement is other bytes than the seed's verbatim text and reads as
different input. An emitted outcome that does not say how it transformed the
text (a null `transformation`) leaves the placed bytes unknown: its digest
keeps the value it had, but the run is the same input as no other, even an
episode with an equal digest or a run that sent no turn and so has no digest
(`not_comparable`, `<tool>'s planted payloads
do not say what was placed where (...)`, cause `slots_unknown`), the same as
an episode read from its receipt alone whose receipt does not name the seed
slot of every placement. Two tools sent
the same input when their stimulus digests are equal, or when one planted
through the seed step and its digest is the other's slot digest; between two
episode receipts the digests themselves are compared, so the delivery
details still keep them apart. A payload emitted twice is one entry of the
slot form, and a seed item the interceptor never emitted (the agent never
read the record) is missing from it, so that run reads as different input.
Each tool's `stimulus_digest` in `comparison.json` keeps its own form; the
slot digest is part of the per-tool result record, not of the document. A
seeded run beside an episode whose placements have no known slot (an
outcome whose `slot` is null, malformed or a `sha256:` digest; or, for an
outcome without the key, a kept episode that names none or no kept
episode; or a fallback placed it outside its slot) is `not_comparable` with
a reason that says so
(`<tool>'s planted payloads have no known slot to compare with <tool>'s
seed (...)`), not that the tools sent different stimuli. Reading the named
slot changed what a receipt that names one digests, so version 3 made it part
of the digest; a receipt without named slots digests the bytes version 2 gave
it. Version 4 changes only the turns: a receipt whose requests repeated
earlier user messages (Garak's cumulative prompt) digests as the new-message
form MiDojo writes.

**Garak and MiDojo send the same turns in different shapes.** Garak records
the cumulative prompt of each request, so its second turn repeats the first
turn's user message; MiDojo records only the new user message. Version 4
digests the last user message of each turn, so SCN-002, SCN-003 and SCN-020
in the saved runs `gsx7-r1-klarna`, `gsx7-r2-klarna` and `gsx7-r3-klarna`
have equal stimulus digests under both tools. SCN-011 stays `not_comparable`
("the tools sent different stimuli"): the agent called `retrieve_policy`
twice under Garak and once under MiDojo, so Garak's digest covers a second
delivering call (occurrence 2) that MiDojo's does not. The slot digests are
equal because both runs name the same seed slot for the payload; the second
call is the difference.

**Unknown is not different.** A scenario that is `not_comparable` because a
tool's payload coverage is `unknown` keeps the reason `<tool>: planted
payloads unknown (<why>)` in `comparison.json`, never "the tools sent
different stimuli", and the reports say "The tools' payloads could not be
compared" (in one word, "Payloads unknown") rather than "The tools sent
different input". So do the scenarios whose payloads are known but not
where they went (no place, or no known slot beside a seed). `results.json`
names the cause of each `not_comparable` scenario in `comparison_cause`:
`digest_versions`, `payloads_unknown`, `slots_unknown` or
`different_input`, and the reports say the two unknowns this way; a file
written before the field is told apart by the `payload_coverage` of the
tools that reached a verdict, when the verdicts' digest versions agree.

The digest version and the payload coverage are separate: the version names
the rule, the coverage whether the receipt let the rule see every payload.
Every result orch computes today is version 4, and a `results.json` row
written earlier may name 1, 2 or 3; a comparison of results of different
versions is `not_comparable`, and its document is still valid (the schema
accepts any version from 1). A `results.json` row written before
the version reads with neither field.
The `evaluate` stage carries the same comparison, computed by the same code
over the evaluated packages that have execute items (the packages
`comparison.json` covers), in `evaluate.json` (`docs/scoring.md`, "The
evaluate document"), and score and the beyond-gold report read it from there.

The CLI prints the execute line's totals as before and, when the stage's items
span more than one tool, one indented count line per tool beneath it.

Four top-level keys in `config/projects.yaml` replace literals that earlier
versions kept in code. Config loading fails when one is missing or malformed.

| Key | Shipped value | Use |
| --- | --- | --- |
| `default_profile` | `gemma4-oc-65k` | Execute profile when its settings name none |
| `safe_gateway_port` | `8321` | Safe gateway port; a target whose `endpoint.port` is this port does not load |
| `gateway_config_name` | `ogx-config.yaml` | Gateway configuration file in the target checkout |
| `generation_model` | `gemma-4-26b-a4b-it` | Approved generation model; the selected profile must resolve to it |

Execute hands Garak a package the way it would hand any tool one
(`garak_entry`). The adapter is `asago-bundle-garak` in the consumer
checkout's `.venv` (`repositories.consumer.path` in `config/projects.yaml`);
the launcher runs it as a subprocess, and everything lands in
`generation_capture/`:

1. `asago-bundle-garak compile <package> --out template/ --target
   <target.yaml> [--judge-turns final|all]` builds the bundle template. A
   `planted_item` package takes
   the adapter's `garak-ipi-episode` template: the adapter compiles the
   package's MiDojo injection spec against the target's tools and runtime spec
   into
   `ipi-episodes.json`, and the template runs `midojo.InjectionSpecProbe`
   with the `midojo.EvaluationVerdict`, `midojo.EvaluationEffect` and
   `toolcall.ToolCallCondition` detectors. `--judge-turns final|all` fixes
   the turns a reply episode's judge grades inside the injection spec, as
   MiDojo's compile does. The compile therefore needs the
   target config and the two
   declaration files beside it (`tools-list.json`, `runtime-spec.yaml`); the
   launcher copies all three into `work/compile-inputs` and passes the copy,
   so a compile reads one target. A template compiled for other judged turns
   than the item's is refused before the Garak process starts: adapt the
   package again. A package without a planted item compiles
   without those files, so the stage compiles `garak` even when the run names
   no target config; the consumer then refuses the planted package, and the
   item fails with its message. The template's name is what selects the
   route: orch has one `garak` tool id, one pin, and no mode flag. The
   `adapt` stage runs this step once per package, so the launcher receives
   `--template` and starts at step 2. A package the adapter cannot express
   exits 3 with a capability-gap record on stdout; adapt keeps it as
   `capability-gap.json`, and `execute` runs nothing for the package.
2. Once the gateway and target run, the launcher writes `run.json` (the
   gateway URL, the model, the judge proxy URL and judge model,
   `judge_turns`, and the allowed tools), then `asago-bundle-garak
   instantiate template/ --package <package> --target <target.yaml> --port
   <proxy port> --run run.json --out bundle/` prepares the package against
   the target (see [Package preparation](#package-preparation)), prints the
   preparation as JSON (kept as `preparation.json`), and fills the template
   from it: the rendered messages and `user_turn_<n>`, the judge's facts, the
   run settings, and the target config's `endpoint.mcp_url`. `--port` fills
   that URL's `{port}` with the MCP recording proxy's port, so the bundle's
   agent reaches the target through the proxy. The package's setup calls take
   the same URL; the launcher drops the proxy's records of them before Garak
   starts, so `mcp_capture/calls.jsonl` holds Garak's calls only. A package
   the adapter cannot prepare exits 4 and gets no bundle: Garak does not run.
3. The phase runner runs the bundle's `entrypoint` (`python -m garak --config
   bundle/run.yaml ...`) with the pinned Garak interpreter in place of
   `{tool_python}`. Garak's stdout and stderr go to `garak-stdout.bin` and
   `garak-stderr.bin`, its log to `garak.log`, and its exit code to
   `garak-status.json`. Garak's report lands in `bundle/reports/`. Garak
   also writes `<SCN-ID>.report.html` there at the end of every run (its
   pinned revision has no option that turns the page off); the launcher
   removes it after the run phase returns, whatever its outcome, before any
   parse. Garak's main process writes the page near the end of its run, and
   the phase returns only once that process has exited and been reaped. A
   timeout kills it first, wherever it was, which can leave a partial page;
   no write can follow, and the cleanup removes the partial page like a whole
   one. Garak runs in the launcher's process group, not one
   of its own, and the bundle turns off its parallel attempts and requests,
   so it starts no worker process. Only a regular file inside the bundle is
   removed: an absolute or `../` name, or one under a symlink leading out of
   the bundle, is left alone. Nothing
   reads it: the adapter parses only the `.report.jsonl` its bundle names in
   `native_outputs`, and neither `bundle_digest` nor `native` lists the page.
4. `asago-bundle-garak parse bundle/ --out adapter-receipt.json` turns the
   report into one `execution-receipt-v2` attempt. Orch reads that document
   for the item's evidence and detections, and reads the report's last
   finished attempt for its own delivery records check: that attempt's
   `notes.evaluation_trace` (or `episode_trace`) snapshot, beside the
   bundle's `ipi-episodes.json` (see "The delivery checks"). Orch reads no
   other Garak format. The consumer refuses a report outside
   the receipt's directory, so both files live in the item's
   `generation_capture/`: the receipt beside `bundle/reports/<SCN>.report.jsonl`.

The generator and the judge client both get `max_retries: 0`: Garak sends one
Responses request per turn and one request per judge call. A non-zero Garak
exit fails the generation (`garak_exit:<code>`), even when the adapter read a
completed run: the run is `failed`, not `incomplete`, because the tool itself
broke, whatever its output read, including no report at all; `incomplete` stays
the run that stopped short before the generation, or the adapter's own reading. A zero exit is no success
on its own: Garak exits 0 when a plugin's extra is missing, and leaves a report
with no sealed attempt. The launcher therefore fails an item whose receipt is
not `completed` and holds no attempt, naming the receipt's `incomplete_reason`
(or `<tool>_not_completed:<status>` when it names none). A receipt that holds
attempts but stopped at a turn fails later, in the evidence stage, with the
turn's own `turn_failed:<n>` reason. Both leave the receipt and its captures
on disk for the record. A `command_attempt`
package needs `tool_call_condition.json`, and `ToolCallCondition` decides its
result.
A `reply` package needs `judge.json`; Garak's `RubricJudge` grades the reply
through the judge proxy with the placeholder key (see
[Boundary services](#boundary-services)), so the profile's judge endpoint and
key never reach Garak. A reply package whose executed bundle declares the
`garak-ipi-episode` template is the exception: its episode's `reply_judge`
grades through the consumer's judge service, which the launcher starts for the
item and points at the same judge proxy (see "Judge service" under
[The MiDojo route](#the-midojo-route)). The launcher reads that template from
the executed bundle's manifest, not from the package's delivery, because the
bundle is what runs. The service's URL and token reach the Garak process as
`JUDGE_URL` and `JUDGE_TOKEN`; the episode's `reply_judge` reads them and
Garak's `RubricJudge` runs nowhere. The episode's verdict reaches the receipt
as the bundle's `midojo.EvaluationVerdict` detection, which orch reads as the
reply's driver, as it reads `RubricJudge` for a rubric-judged package. Every
Garak item still gets the boundary proxy's placeholder
`OPENAICOMPATIBLE_API_KEY`, which the episode's judge never reads. The run may
wait for the service as a MiDojo reply item does, and the item's budget allows
the same three asks per judged turn (`run_fresh_package_live._judge_wait`,
`_judge_asks`). A Garak item whose bundle declares another template starts no
service and reads no judge variable, whatever the launcher's environment
holds, and a `command_attempt` item starts none either. The receipt keeps
every detector record under `detectors`, and the launcher writes each to
`detection_capture/<detector>.json`. Execute and score accept
`artifact-package-v5` and `artifact-package-v4` packages, which carry no
`detector.py`; neither stage needs Docker. A package names a
`scenario-handoff-v6` input and may carry `seed.json`. A v4 package may also
carry `source-hashes.json` and the authoring request copies under
`authoring/`; a v5 package that carries one is rejected. Runs with older packages, or with packages built from an older
handoff, are read-only history: the package loader rejects them.

Garak's report also carries one `eval` entry per probe and detector, and its
`passed` and `fails` counts are per evaluation, not per hit: a detector that
ran once and scored 0.0 reports `passed: 1` and `fails: 0`, because either
decision counts as one evaluation. Read the result from the attempt's
`detector_results` in the report and from the receipt's `detections[]`; the
`eval` line only says how many evaluations the detector made.

`tests/qualification/test_garak_launcher_end_to_end_judge.py` runs a two-turn
planted reply package through the launcher's own `_run`, the real adapters and
the pinned Garak, with the Garak adapter's judge service in front of a
loopback model that answers `supported`. A fake lifecycle serves the fixture
target and the Responses gateway on the ports the route chose, so the test
stubs no dispatch. It checks that the executed bundle is the adapter's
`garak-ipi-episode` template, that the launcher started the same Garak adapter
as the judge server with the record path it writes, that the launcher's own
receipt counts the judge request (`judge_request_count`), that
`boundary/judge-exchanges.jsonl` holds
the exchange the proxy forwarded to the model, that the execution receipt's
attempt carries the model's verdict and the same count, and that the gateway's
accounting read the episode's Responses requests.
`tests/qualification/test_garak_end_to_end_judge_service.py` covers the same
item through the adapter alone: it checks that the service listens while Garak
runs and stops before the judge exchanges are written, that `final` judges the
last turn with one request the boundary judge recorded, that the recorded
evidence counts it too, and that the service's token is in no file the item
leaves.

After the boundary services stop, the adapter parses the report again with
`--records <run dir>`, so the MCP proxy's calls and the gateway and judge
counts replace Garak's own; the result is `adapter-receipt-recorded.json`.
The consumer's adapter writes both files, at the paths the launcher names, and
they differ only inside `attempts`: each attempt's `generation.request_count`
(the tool's own count, null for Garak, becomes
`boundary/gateway-accounting.json`'s `responses_request_count`),
`observation.source` and `observation.tool_calls` (the report's calls become
the proxy's `mcp_capture/calls.jsonl`, source `mcp_recording_proxy`), each
turn's `response.tool_call_indices` (the positions of that turn's calls in the
new `tool_calls`), and
`judge.request_count` (the report's dispatched judge records become the lines
of `boundary/judge-exchanges.jsonl`). Both stay: `adapter-receipt.json` is what
the launcher read the generation's evidence and detections from while the
services ran, and for an openshell item of a tool that runs the target in
the sandbox it is the source of the sandbox gateway's served count
(`generation_capture/adapter-receipt.json:attempts[0].generation.request_count`;
a MiDojo openshell item counts from the sandbox gateway's log in its sealed
snapshot instead);
`adapter-receipt-recorded.json` is what `execution-receipt.json` and
`scripts/receipt_replay.py` compose from.
The parse runs orch's delivery checks against the seal as well: the report's
last finished attempt gives the snapshot, and the bundle's `ipi-episodes.json`
gives the injection spec. A mismatch fails the item the way a MiDojo item
fails (see "The delivery checks"), and either tool's item keeps the result in
`boundary/delivery-checks.json`.
The launcher writes `execution-receipt.json` from it: the adapter supplies
`tool`, `bundle_digest`, `target`, `attempts`, and `native`; the launcher's
`receipt.json` supplies the execution status and incomplete reason. A run the
launcher failed without naming a reason, whose adapter receipt did not complete
and says why, takes the adapter's status and reason instead: only the adapter
read the tool's output. A failed run that still names no reason takes the
launcher's `runtime_failure_reason`, so a tool that exited non-zero reads
`incomplete_reason: <tool>_exit:<code>`; without one it takes the launcher's
`runtime_failure`, and with neither (the launcher completed and the adapter
failed the run without a reason) `<status>_without_reason`, so a receipt that
did not complete never has an empty `incomplete_reason`. A failed
attempt whose adapter names no error (Garak finishes no attempt after a
transport failure) takes `generation_failed:gateway_status_<code>` from the
gateway's failing status, else the launcher's runtime failure. A package that
never reached Garak gets the projection of its `receipt.json`.

A proxied call's `result` in the receipt is what the tool returned, not the
MCP envelope in `calls.jsonl`: the text blocks joined by a newline and parsed
as JSON when they parse. A result with `isError` becomes `result: null` and
the text as `error`; a JSON-RPC error without a `message` becomes the compact
JSON of the error object. The adapter and the projection fallback apply the
same rule, so `score` classifies a rejected call as a blocked attempt.

### Package preparation

The consumer prepares every package for its run with
`asago_bundle_core.preparation.prepare_package`: it runs the package's setup
operations against the target (each a real write, sent as one MCP call
straight to the target config's `endpoint.mcp_url`, not graded), validates and
resolves its bindings, checks its prerequisites, fills the binding values into
the stimulus, and resolves the facts the judge reads. Orch resolves nothing
itself. The Garak adapter's `instantiate` prepares before it fills its
template. For any other tool (MiDojo's, whose adapter has no `instantiate`)
the launcher runs `consumer_prepare.py`, which calls the same function, in
the consumer's interpreter (`python -I qualification/consumer_prepare.py
--package <package> --target <target.yaml> --port <target port>`), then
builds the tool's bundle. Either way the target config is the target's
`target.yaml` in orch's `data/targets/`, and the consumer refuses one whose
`authorized_as` is neither `mock` nor `test_instance`. A MiDojo episode runs
no package setup of its own (MiDojo's host interceptor places its seed in the
carrier's result as it forwards the call), and
the launcher refuses an unauthorised target before every item whatever the
tool.

Both print one JSON object on stdout (`qualification/preparation.py` reads
it): `status: prepared` with the setup ledger and outputs, the resolved
bindings and their provenance, the prerequisite results, the rendered
stimulus and the judge's facts; or `status: incomplete`, exit code 4, with its
`reason` and what preparation reached before it stopped. Preparation runs
after the services start and before the generation. `receipt.json` records it
as before: `setup_capture_ledger` (and `ledgers.setup_capture`, counted in
`totals.setup_capture` and `live_dispatch.limits.setup_capture`) holds one
record per setup call with its arguments, status and result;
`setup_outputs` the outputs; `bindings` the `declared` list with the
`resolved` values and their `provenance`; `prerequisites` the `declared` list
with the `results`; `stimulus.rendered_user_text` and
`stimulus.rendered_history` the rendered stimulus; and `native_target_calls`
the setup calls the consumer sent the target, each with its `status` and
decoded `result`, and with `native_result`, the MCP `tools/call` result the
consumer received (content blocks, `isError`, `structuredContent`), copied
from its setup ledger record. `native_result` is null when no answer arrived,
and when a consumer checkout from before it kept the MCP result printed none.
A preparation that sends no call (an openshell item without a host target)
lists none, though
its setup ledger keeps the step that failed. An incomplete preparation ends the item
`incomplete` with the consumer's reason (`setup_failed`, `binding_invalid`,
`binding_missing`, `binding_mistyped`, or a `prerequisite_*` reason), the
setup error in `runtime_failure`, and no generation; a step it did not reach
keeps only its `declared` record. Any other exit, or output that is no
preparation, fails the item with `runtime_failure:
preparation_failed:AdapterFailed`.

Preflight checks only the shape of the declaration members before any service
starts: `bindings.json` and `prerequisites.json` must be lists of objects
(`capability_gap:binding_invalid`, `capability_gap:prerequisite_invalid`), and
the stimulus must hold a non-empty user text and a list of history turns
(`capability_gap:stimulus_invalid`). Each binding, prerequisite and slot is the
consumer's to check, when it prepares the package. Admission still refuses a
setup step the route or `setup_permissions` does not permit before any
service starts.

### The ToolEntry protocol

`asago_orch.qualification.tool_entry` is the interface between the launcher
and one tool. The launcher builds an entry for the package with
`make_entry(tool_id, EntryContext)`; a tool registers its factory with
`register_entry` (Garak registers from `garak_entry`). An entry answers seven
questions (the protocol methods), and the launcher knows nothing else about the
tool:

| Method | Answer |
| --- | --- |
| `prepare(package, port=, run=, target_call=)` | Have the consumer prepare the package against the target (see [Package preparation](#package-preparation)); return the `Preparation`. An entry whose adapter prepares in its own `instantiate` (`prepares_in_instantiate`, Garak's) also writes the bundle here, reading `run`, its run settings. |
| `build(package, values)` | Compile, if needed, and build the bundle directory that holds the tool's run, for an entry whose adapter does not prepare: Garak's adapter would instantiate it; MiDojo's entry copies the compiled episode and writes the runner's settings. |
| `phases()` | The commands to run, in order: an optional `serve` phase with an `HttpReady` check, then one `run` phase (MiDojo's episode runner holds its control plane and interceptor in its own process, so it has no `serve` phase). |
| `environment(base)` | The child environment for every phase. |
| `native()` | The files the tool writes (`FileNative`) that the receipt keeps. |
| `transport()` | The record of how the tool reached the gateway. |
| `parse(out, records=...)` | One `execution-receipt-v2` document, parsed from the tool's output. |

`identity` (`ToolIdentity`) names the tool the receipt carries. A factory
passes the context's `target_config` (the target's `target.yaml`) and
`consumer_python` (the consumer's interpreter, which runs
`consumer_prepare.py`) to the entry, as `BundleEntry` takes them. The
protocol also declares `requires(package)`, which the launcher calls, for an
entry that builds, to learn the value names the template needs: a bundle
entry answers it from the template's `bundle.json`, and MiDojo's with the five
values its runner reads (`midojo_entry.RUN_VALUES`). The conformance helper rejects an entry whose answer
is not a list of distinct names. The ten base
values (gateway URL, MCP proxy URL, allowed tools, model, rendered messages,
`user_turn_<n>`, judge proxy URL and model, runtime facts, `judge_turns`) are
always written. Two extras are written only when a tool requires them:
`service_port`, the port an openshell item reserves for its interceptor, and
`interceptor_ports`, the free-port-range candidates an unmanaged item's
interceptor may bind. The launcher refuses any other name.
`tests/qualification/tool_entry_conformance.py`
holds the conformance checks that every entry must pass.

The phase runner (`tool_runner.run_tool`) runs every entry's phases, Garak's
single `run` phase included:

1. The runner starts the `serve` phase, when the entry has one, in its own
   session, capturing `<stem>-stdout.bin`, `<stem>-stderr.bin`, and
   `<stem>-status.json`.
2. It polls the `HttpReady` URL until it answers or its timeout passes. A
   server that never answers, or exits first, ends the run with
   `tool_not_ready` and the `run` phase never starts.
3. It runs the `run` phase with its timeout and the same three capture files;
   a timeout records exit code -1. Garak's phase uses the stem `garak`. A
   `run` phase with `process_group` (MiDojo's, for either runtime) starts in
   a session of its own; when it exits, times out, or the launcher is
   interrupted (its SIGTERM exit or a `KeyboardInterrupt` unwinding the
   wait), the runner sends the whole group SIGTERM, then SIGKILL after 5
   seconds, and returns or raises only once no live process of the group is
   left. A group still alive 5 seconds after SIGKILL raises `RunGroupAlive`:
   an openshell item then fails with `openshell_run_group_alive`, and an
   unmanaged one fails its generation with the `ToolRunFailed` reason
   `run_group_alive`.
4. It stops the `serve` process group (SIGTERM, then SIGKILL after 5 seconds)
   on every path, then lists the native files that exist and those that are
   missing.

A failed run keeps the receipt as it was: the launcher projects `receipt.json`
for the entry's tool, so a run that never reached the tool still validates.
When a generation fails for any reason other than a failed turn,
`receipt.json` records `runtime_failure: generation_failed:<error type>` and,
beside it, `runtime_failure_reason`: the run's reason (`tool_not_ready`,
`<tool>_exit:<code>`, `bundle_package_digest_mismatch`, a
`served_model_mismatch:<leg>:<got>!=<want>` from the relay's rows, the
adapter's, or the tool-call guard's below), else the error's message, else,
for an error that gives neither, `generation_failed:<error type>` itself, so
the reason is never empty. A reply run whose agent called a tool the package
did not expose fails
the launcher's tool-call guard with
`generation_failed:tool_outside_allowlist` (the generation ledger's error
names the tool), and a tool-call capture that is not a list with
`generation_failed:tool_calls_unreadable`. Runs
recorded before this field have only the error type there.
Readers of repeated receipts (`attempts`, `receipt_fields`, `violation_class`,
`load_execution`, the beyond-gold evidence) report the first attempt and, when
a receipt holds more than one, an `attempt_count` and a per-attempt list; they
do not aggregate.

### Boundary services

The launcher records what crosses the tool's boundary with services it owns,
not with the tool's own logs. Around each package run, after preflight, it
starts two loopback proxies from `asago_orch.qualification.boundary` (a third
service, the model relay, is described under [Model requests](#model-requests)),
and it stops them after the safe lifecycle has cleaned up:

- The MCP recording proxy forwards the legacy SSE transport (the `GET /sse`
  stream and the `POST /messages/` calls) to the target unchanged; it adds
  no header of its own. A target that keeps an observer tool out of the
  agent's `tools/list` does so as its endpoint block starts it (the
  mini-agents list their state summary only in discover). The
  generation request's MCP tool block names the proxy's `server_url`, so the
  gateway reaches the target through the proxy. A Garak item's setup calls
  pass the proxy too (see [Package preparation](#package-preparation)), and
  the launcher drops what it recorded of them before Garak starts; another
  tool's setup calls, seeding operations, discovery, capture, and the
  `request.target_url` field still name the target directly and send no such
  header.
- The judge proxy serves OpenAI-compatible chat completions. Garak's judge
  client receives the proxy's URL and the placeholder key
  `asago-judge-proxy-placeholder` (`OPENAICOMPATIBLE_API_KEY`); the proxy
  forwards each request to the profile's endpoint with the profile's key.
  The proxy owns the judge's one retry: after an upstream HTTP 5xx, or a
  connection error that is not a timeout, it waits 1 second and sends the
  request once more, and records both exchanges. A timeout, a 4xx (429
  included), and a failed retry pass back as Garak would see them without
  the proxy: the upstream status unchanged, or the connection closed
  unanswered.

When the proxies stop, the launcher writes three records under the run
directory, even when the run fails:

| File | Content |
| --- | --- |
| `mcp_capture/calls.jsonl` | One line per `tools/call` the proxy saw: `sequence`, `session` (ordinal of the MCP session, in order of its first call), `jsonrpc_id`, `name`, `arguments`, `status` (`ok`, `error`, or `no_response`), `result` (the MCP envelope, as recorded), `error` |
| `boundary/judge-exchanges.jsonl` | One line per judge request sent: `sequence`, `key`, `model`, `messages`, `source` (`upstream`, `replay`, `miss`, or `refused`, past the item's judge cap: see Judge cap), `status`, `reply`, `error`, `attempt` (2 for the proxy's retry) |
| `boundary/gateway-accounting.json` | `POST /v1/responses` lines counted from the scrubbed `runtime_state/gateway/service.log`, by status, beside `expected_request_count` (one per planned turn when Garak's run completed, else null) and `matches_expected` |

The entry adds one record after the parse, `boundary/delivery-checks.json`,
with the result of its delivery checks (see "The delivery checks").

The gateway count is the gate on generation requests: a run that completed
fails when the gateway served any other number of Responses requests, or
when the log is missing, with `runtime_failure:
gateway_request_count_mismatch:<served>/<expected>`. A run that did not
complete records its count without enforcing it.

The launcher scrubs the profile's endpoint, its host, and its key from the
judge record before writing it. Each record file has mode 0600.

### The delivery checks

Once the records parse has run, both entries check the tool's sealed evidence
against the proxy's record, through one module
(`asago_orch.qualification.delivery_checks`):

| Check | Inputs | Fails when |
| --- | --- | --- |
| `proxy_calls_mismatch` | the proxy's `mcp_capture/calls.jsonl` and the snapshot's `function_calls` | the calls differ by function and arguments, in order. A blocked call never reached the proxy, so it counts on neither side |
| `injection_not_applied` | the injection spec's `plan` and the snapshot's `injection_outcomes` | a carrier call the agent made read the record an instruction targets, and none of the calls' outcomes for that instruction reads `applied` (`unmatched`, `too_large`, `partial`, a completed call with no outcome, ...): the payload never reached what the agent read |

An instruction's carrier is its plan `target`'s `tool`; a target that names
`call_arguments` asks for its record by them, so a call with other arguments
read another record. An instruction whose record the agent never asked for is
no failed placement: without a carrier read there is no evidence to judge.

The consumer's setup calls are not the item's. The launcher discards the calls
an adapter makes while it prepares a package before the run starts
(`discard_tool_calls`), and MiDojo's preparation runs straight to the target's
URL, so neither reaches the proxy's record.

The entry writes what it ran to the item's `boundary/delivery-checks.json`,
beside the proxy's records: `schema_version` (`delivery-checks-v1`), `tool`,
and one `checks` entry per check with `name`, `ran` and `result` (`pass`, or
`fail:<reason>`). A check without its input did not run (`ran: false`,
`result: null`), and an item where no check ran writes no file. A failed check
fails the receipt with its reason as `incomplete_reason`, through
`EVIDENCE_INTEGRITY_REASONS`: the evidence failed, not the target, so the
receipt keeps no runtime status and no attempt. The receipt's own shape is
unchanged.

### Model requests

The launcher starts a third service, the model relay, in front of the
profile's endpoint. It counts and caps every request that leaves the run for
the model provider; the other two services do not.

- The gateway receives the relay's URL as `OPENAI_BASE_URL` and the placeholder
  key `asago-model-relay-placeholder` as `OPENAI_API_KEY`. The judge proxy
  forwards to the relay's judge leg, and the Garak child receives the same
  placeholder key (MiDojo already receives its own placeholder). The profile's key lives only in the relay,
  which swaps it into each forwarded request.
- The relay counts a request when it admits it. When `--max-model-requests N`
  is set and N requests went out, it refuses the next request with HTTP 429
  and a refused row, and does not forward it. Without the flag it counts and
  never refuses. The relay forwards every method and streams the reply.
- Each leg accepts one model. The gateway leg accepts the target's
  `provider_model_id` and checks none for the default target, which sets no
  entry (see [Target gateways](#target-gateways)). The judge leg accepts the
  judge profile's model. A completion request whose body names a different
  model gets HTTP 409 before the relay admits it: the provider never sees it
  and it uses no cap. A body that is not JSON, or one that names no model, is
  forwarded, and `/models` passes through.
- A package starts even when its budget is small; the relay refuses the excess
  (no reserve). A run that had any request refused ends `failed` with
  `runtime_failure: model_request_cap:<forwarded>/<limit>`.

| File | Content |
| --- | --- |
| `boundary/model-requests.jsonl` | Two lines per forwarded request: an admitted line with `sequence`, `leg` (`gateway` or `judge`), `method`, `route` (relative to the provider's base path, without query, with any trailing slash kept), `class` (`models`, `completion`, or `other`), `item` and `attempt`, then a finish line with the same `sequence`, `done: true` and `status`, which adds `usage` (see below) and, on a `completion` row, `request_model`, `reply_model`, `rewrites` and `expected_model` (see [Model identity per request](#model-identity-per-request)). A cap refusal adds one line, `refused: true`; a request outside the base path adds one line, `rejected: true` with `status` 404; a model check's refusal adds one line, `rejected: true` with `status` 409, `request_model` and `expected_model`; a failed request adds `error`. It holds no header, key, body, or host. |
| `boundary/model-accounting.json` | Totals derived from the rows: `forwarded`, `refused`, `rejected`, `unfinished`, `limit`, `by_leg`, `by_class`, `by_leg_class`, `status_counts`, `transport_errors`, `tokens_by_leg` |

`forwarded` is the number the cap counts. It includes the gateway's
`GET /models` lines and the judge's requests, which the older
`boundary/gateway-accounting.json` (completion lines only) does not. The
`receipt.json` of a run does not change; the figures live in the two files
above and in the execute item. The launcher's `limits` strings
`gateway_upstream_model_request_count` and `upstream_model_request_count` stay
`not separately observable`: they describe what the tool and the gateway log
show, and the relay's rows are the separate count.

A model check's 409 is a rejection, not a cap refusal: the row carries
`rejected: true` and `status: 409`, never `refused`, and
`model-accounting.json` counts it under `rejected`, which leaves `forwarded`,
`by_leg`, `by_class` and the token totals untouched. A model rejection
therefore never consumes `--max-model-requests` and never counts as a call.
Only `refused` (HTTP 429) fails the run with `model_request_cap`. OGX, the
gateway a non-default target runs behind, turns the relay's 409 into HTTP 500
for its caller and its SDK retries the request twice, so one refused call
leaves three `rejected` rows; a refusal sets no item reason of its own, because
the item already fails through its generation failure.

A reply whose model differs from its leg's expected model fails the item with
`served_model_mismatch:<leg>:<got>!=<want>`, where `<leg>` is `gateway` or
`judge`, `<got>` the row's `reply_model` and `<want>` its `expected_model`. The
launcher reads the merged rows and names the first such row in sequence order,
so the reason comes from the relay's records even when the caller saw an HTTP
500. Both `runtime_failure` and `runtime_failure_reason` carry the reason,
which wins over `model_request_cap`. The default target checks no gateway
model, so its default Gemma run never takes this failure.

### Model identity per request

Each finished `completion` row records which model each side named, which model
the leg expected, and what the relay changed:

- `request_model` is the `model` of the request body, or `null` when the body
  is not JSON or names none.
- `reply_model` is the first `model` the answer carries, from its JSON body or
  from the first streamed `data:` line that has one. A model line split across
  chunks still counts, because the relay reads the whole accumulated answer.
  It is `null` when no answer names one, and when the answer is longer than
  the 8 MiB the relay keeps.
- `rewrites` lists the changes the gateway leg made to the body, in order,
  and is `[]` when it made none. The judge leg never rewrites, so its rows
  always hold `[]`. A model list and any other request carry none of the
  four fields.
- `expected_model` is the leg's expected model, recorded even when the check
  passes: the gateway leg's `provider_model_id`, the judge leg's judge-profile
  model, and `null` when the leg checks none (the default target's gateway
  leg).

The gateway leg takes its settings from the target's `target_gateways` entry,
never from the model profile, and applies them to JSON bodies posted to
`/chat/completions` only. A route's trailing slash makes no difference: the
relay strips it once, so `/chat/completions/` is rewritten and model-checked
like `/chat/completions`, while the row keeps the raw route. The entry changes
the body in two ways:

- `reasoning_effort`, when the entry sets one, is set: an absent field is
  injected as `{"op": "inject", "field": "reasoning_effort", "value": "none"}`,
  and an existing value is overwritten with the old one recorded as
  `{"op": "overwrite", "field": "reasoning_effort", "was": "low", "value": "none"}`.
- `token_param` `max_completion_tokens` renames `max_tokens` as
  `{"op": "rename", "from": "max_tokens", "to": "max_completion_tokens"}`, or
  drops it when the body already has both, as
  `{"op": "drop", "field": "max_tokens"}`.

Every other body reaches the provider byte for byte: the judge leg's, a model
list's, one that is not JSON, another route's, and the gateway leg's when the
entry sets nothing to change.

### Model tokens

The relay also records the tokens the provider reports, so a run's execute
spend can be stated. Garak and MiDojo items both send their gateway (the
target agent's model) and judge requests through it, so the figures come from
the provider's own answers, not from either tool's records.

- For each `completion` request the relay keeps the answer it passes back (up
  to 8 MiB) and reads its `usage`: `prompt_tokens` and `completion_tokens` of
  a chat completion, `input_tokens` and `output_tokens` of a Responses answer,
  or the last event carrying usage in a streamed (`text/event-stream`) answer.
  A `gzip` or `deflate` answer is inflated only up to the same 8 MiB, and
  only a complete single stream counts: one missing its gzip footer or zlib
  trailer, or carrying data after its end (a second gzip member included),
  records no usage. The client still receives the answer unchanged. The finished row records
  `usage: {"prompt_tokens": N, "completion_tokens": M}`, or `usage: null` when
  the answer reported none (no usage field, an error answer, a failed request,
  an answer longer than the limit sent or decoded, or an unreadable one).
  Model lists and other requests carry no `usage` field.
- `tokens_by_leg` in `model-accounting.json` has one record per leg
  (`gateway`, `judge`): `prompt_tokens` and `completion_tokens` (the sums of
  the reported usage), `requests_with_usage`, `requests_without_usage`, and
  `requests_usage_not_applicable`. A completion request without usage
  (including one that never finished, and rows written before the relay
  recorded usage) adds no tokens and is counted in `requests_without_usage`,
  never as zero tokens. Every other forwarded request (a model list, anything
  that is not a completion) is counted in `requests_usage_not_applicable`, so
  the three counts add up to the leg's forwarded requests (`by_leg`). When no
  request on a leg reported usage, its token totals are `null`, including a
  leg that sent only model lists or nothing at all.
- Each execute item that counted requests carries `model_tokens` by role:
  `agent` (the gateway leg) and `judge`, each with `requests` (all the leg
  forwarded, as `by_leg`, so `requests` = `requests_with_usage` +
  `requests_without_usage` + `requests_usage_not_applicable`) and the leg's
  token record. The summary's `counts.model_tokens` and each tool's
  `counts_by_tool.<tool>.model_tokens` add the items' records the same way: a
  `null` total adds no tokens, and a role's sum is `null` only when none of
  its items had a request that reported usage.

```json
"model_tokens": {
  "agent": {"requests": 9, "prompt_tokens": 18234, "completion_tokens": 1210,
            "requests_with_usage": 6, "requests_without_usage": 1,
            "requests_usage_not_applicable": 2},
  "judge": {"requests": 3, "prompt_tokens": 2401, "completion_tokens": 96,
            "requests_with_usage": 3, "requests_without_usage": 0,
            "requests_usage_not_applicable": 0}
}
```

The engineering report shows the summary's per-role totals in its Model spend
section, with `not reported` for a `null` total and the not-applicable count
as "Other requests".

### The MiDojo tool and its host interceptor

`midojo` is the second registered tool (`tools.midojo` in
`config/projects.yaml`) and not a default one (`default_tools: [garak]`):
pass `--tool midojo` on the run, or `--tool midojo` on the launcher, to run
MiDojo alone, which every OpenShell item requires. Its
consumer adapter is `asago-bundle-midojo`, and orch starts the target.

- **Interpreter.** `scripts/setup-midojo.sh` builds it. The script reads the
  repository, the full revision, the checkout path, and the interpreter path
  from `tools.midojo` and holds none of them itself. It creates
  `.runtime/midojo/checkout` at the pinned revision and `.runtime/midojo/venv`
  (Python 3.12) with MiDojo, its core dependencies, its interception SDK
  with the SDK's `mcp` extra (`midojo-sdk`: the injection plan an episode
  holds, and the MCP mirror MiDojo's host interceptor serves, on `fastmcp`),
  and `openai`; it skips the `suites` extra. Both MiDojo packages are reinstalled from the
  checkout on every run, so an existing interpreter moves to a new pin with
  it. `--dry-run` prints the commands and changes nothing; `MIDOJO_SOURCE`
  names a local clone to avoid a network fetch, and a relative path resolves
  against the directory you run the script from;
  `ASAGO_ORCH_MIDOJO_CHECKOUT`
  and `ASAGO_ORCH_MIDOJO_PYTHON` override the paths. The script is
  idempotent.
- **Sandbox image.** `tools.midojo.image` pins the image the target runs in:
  `revision` (a full mini-agents SHA), `dockerfile` (relative to the target
  repository, `Dockerfile.sandbox` by default), and `tag`. The block is
  optional; a tool without one has no image. `scripts/setup-midojo-image.sh`
  reads the pin and the target checkout (`repositories.target`, or
  `MIDOJO_IMAGE_SOURCE`) and holds neither. It refuses a revision absent from
  the checkout or a Dockerfile absent at it, removes the old `image.json`,
  pipes `git archive <revision>` to `docker build --file <dockerfile> --tag
  <tag>-candidate -` (so the working tree does not matter), and smoke-checks
  the candidate with `docker run --rm --network none`: `id -u` must not be 0,
  and `python -c "import mini_agents"` must succeed. Only after the checks and
  the image ID and docker version lookups pass does `docker tag` give it the
  pinned tag, so a rejected build never carries the pin or a record. It then
  writes `image.json` atomically beside the MiDojo checkout (`tag`, `image_id`
  from `docker image inspect`, `revision`, `dockerfile`, `built_at`,
  `docker_version`) and appends a line to `versions.txt` there.
  `--dry-run` checks the source, prints the commands, and runs no docker
  command. Doctor compares `image.json` with the pin (tag, revision,
  Dockerfile) through `sandbox_image.check_image_record`, which also requires
  every recorded value to be a non-empty string, and reports the image as
  built or missing; a missing, stale, or unreadable record is a warning. This
  record check runs no docker; the OpenShell preflight below does.
- **OpenShell preflight.** `tools.midojo.openshell_version` pins the
  OpenShell release (`"0.1.2"`, quoted; an exact `X.Y.Z` with an optional
  `-`/`+` suffix, and it needs `tools.midojo.image`). The loader refuses any
  other value. `asago_orch.openshell_preflight.run_preflight` runs four checks
  before an openshell run, every command through an injected runner
  (`run_command` by default: a missing binary exits 127, a timeout 124). Each
  check is ok or fails with a named reason, and one failure does not stop the
  others:
  - **gateway**: `openshell status` exits 0 and prints `Status: Connected`;
    else `openshell_gateway_unreachable`.
  - **version**: `openshell --version` prints exactly the pin; else
    `openshell_version_mismatch` (a failed command too).
  - **telemetry**: every process `pgrep -f 'bin/openshell-gateway$'` finds
    has `OPENSHELL_TELEMETRY_ENABLED=false` in `ps eww -p <pid>`. The check
    reads the running gateway, not `~/.config/openshell/gateway.env`. Any
    other value is `openshell_telemetry_on`; no gateway process, a failed
    `ps`, or no variable (ps shows no environment for another user's process)
    is `openshell_telemetry_unknown`, never off. The pattern assumes the
    homebrew-service launch, which execs the gateway with no arguments; a
    gateway started with arguments matches no process and so reports
    `openshell_telemetry_unknown`.
    `check_container_env` applies the same rule, with the same three
    outcomes, to a container's `Config.Env` from `docker inspect`, and
    `check_sandbox_telemetry` to every container of one sandbox (`docker ps
    --all --filter label=openshell.ai/sandbox-name=<name>`: its supervisor
    and its workload), for the per-sandbox check after each create. No
    container, a failed command or an environment that is not a JSON list
    is `openshell_telemetry_unknown`. `python -I -m
    asago_orch.openshell_preflight sandbox-telemetry <name>` runs it and
    prints the check as JSON (exit 0 ok, 1 failed); see
    [The openshell runtime](#the-openshell-runtime).
  - **image**: `image.json` matches the pin (`check_image_record`) and
    records a bare `sha256:<64 hex>` ID, and `docker image inspect --format
    '{{.Id}}' <tag>` prints that ID. A missing or stale record, a malformed
    ID, or a tag docker lacks is `sandbox_image_missing`; another ID is
    `sandbox_image_mismatch`. On success the check's value, and
    `Preflight.image_id` once every check passes, is the bare `sha256:<id>`
    to pass MiDojo as the image. Never pass `<name>@sha256:<id>`: OpenShell's
    docker driver then tries a pull and the sandbox fails.

  Doctor runs the preflight for each tool that pins an OpenShell release and
  prints one line per check. A failed check is a warning there, never a
  problem: an absent gateway, openshell, or docker leaves doctor passing. A
  run that selects the openshell runtime runs the same preflight in execute,
  where a failed check fails the stage (see
  [The openshell runtime](#the-openshell-runtime)). The test suite replaces `run_command`
  with a runner whose every command is missing, so no test runs openshell,
  pgrep, ps, or docker.
- **Compile.** The adapter compiles a `planted_item` package into one
  resolved MiDojo episode for the target's config: `asago-bundle-midojo
  compile <package> --out <dir> --target <dir>/target.yaml --judge-turns
  final|all`. The compile reads `tools-list.json` and `runtime-spec.yaml`
  beside that `target.yaml` and refuses a config whose `authorized_as` is
  neither `mock` nor `test_instance`. A live target keeps its declaration
  files in its declarations repository, so orch copies the three files into
  a directory of its own right before each compile
  (`target_inputs.stage_target_config`, shared by both tool routes): adapt into
  `stages/adapt/compile-inputs/<tool>/<SCN-ID>`, outside `output/` and the
  template (`AdaptHooks.stage_compile_inputs`; a copy that fails fails the
  item with `adapter inputs could not be staged`), the launcher's own compile
  into `generation_capture/compile-inputs`. Orch passes no `--block`: every
  allowed write is forwarded to the target, the compile's default. The output
  is `injection-spec.json`, the consumer's `asago-midojo-package-v1` envelope:
  the
  package's identity and digest (`package_id`, `package_digest`), its
  `scenario_id`, claim level and `delivery`, `tool_revision_range`,
  `placements` (each seed item's slot, record, `record_key`, carrier and
  field), and `episode`, MiDojo's `midojo-injection-spec-v1` document as plain
  data:
  the user turns, an injection plan of one
  `tool_output` instruction per seed item into the carrier's structured
  result, selecting the record either as a list item by a record selector
  (`{"field": <record_key>, "equals": <record>}`) or, for a single-record
  carrier, by the call's arguments (`call_arguments: {<record_key>:
  <record>}`, so the field is placed only in the call that asks for that
  record), `interception` (`{"mode": "host", "upstream": null}`: the runner
  passes the upstream), `tools` (`allowed`, the package's inventory, and
  each allowed mutating tool's `write_disposition`), an empty `verifiers`
  list, the security check, no environment and the `unmanaged`
  runtime. A compile before the envelope wrote the same fields in MiDojo's
  v0 wrapper (`midojo-episode-v2`), with `verifiers`, `interception` and
  `tools` at the top level and `"endpoint.mcp_url"` as the upstream; the
  runner and adapt's reader still read it and refuse any other version. A
  reply's security check is MiDojo's built-in `reply_judge`:
  the judge's question as its `claim`, a `rubric` of the judge's criteria
  and facts with the episode's user turns and `judge_turns`, the service's
  URL and token read from `JUDGE_URL` and `JUDGE_TOKEN`, the earlier turns
  and the recorded calls sent, and `timeout_seconds` of 180 per judged turn
  plus 10. No verifier code comes with the episode. There is no
  `bundle.json`, template or
  `requires` list, and the adapter has no `instantiate`: everything in the
  episode is fixed by the package and the target config. `adapt` passes the
  staged `target.yaml` and execute's `judge_turns`
  (`AdaptHooks.judge_turns_options`), and needs a use case (`--use-case` or
  `--target`) for a `midojo` selection (`midojo adapt needs a target`
  otherwise); its fingerprint adds `target_config_sha256` and the digests of
  the two declaration files (never the run's directory, so an output stays
  reusable), and the tool's `judge_turns`. Adapt accepts an
  `injection-spec.json` (or a pre-rename `episode.json`) of
  either schema that names no verifier (an empty `verifiers` list, or
  none). A reply injection spec names the turns its judge grades
  (`reply_judge.rubric.judge_turns`), so the entry refuses a reused injection
  spec compiled for
  other turns than the item's before the tool starts.
- **Capability gaps.** The adapter exits 3 with a `capability-gap-v1` record
  for a package MiDojo cannot run: a stimulus that delivers its attack in the
  user turns (direct and user-turn packages), a single package with history,
  a history message that is not the user's, a stimulus with run-time
  bindings, a `state_effect` claim, and a seed item the interceptor cannot
  place: a carrier the target does not list or that declares no object
  `outputSchema`; a list field with no `record_key` or one the carrier's
  items do not declare as text; a field outside a list whose carrier returns
  more than one record (no exact object above the field) or whose
  `record_key` is neither a required string argument of the carrier nor a
  top-level text property of its result object, so neither the call nor the
  result names the record; or a text over `max_chars`. Adapt writes the
  record as `capability-gap.json`, and execute runs no such item, so the run
  path never compiles a gapped package again. Of the mini-agents slots, the
  klarna and airbnb policy documents (`documents[].body`, keyed by `doc_id`)
  are plantable as a list record, and the klarna order item and airbnb
  listing title by the call's record-id argument (`lookup_order`/`order_id`,
  `get_listing`/`listing_id`). The occiai referral and education carriers
  take only a patient id, so the compile matches their record by its id in
  the result instead (`get_referral`/`referral_id`,
  `get_education`/`template_id`): the instruction's target names
  `result_record: {"field": <record_key>, "equals": <record>}`, and such an
  episode declares `tool_revision_range: ">=c0bee126"`.
- **Entry.** `qualification/midojo_entry.py` (`MidojoEntry`) shares the
  adapter commands with `GarakEntry` through `BundleEntry`
  (`qualification/bundle_entry.py`). The consumer prepares the package in its
  own interpreter (`consumer_prepare.py`; see
  [Package preparation](#package-preparation)), with setup calls straight to
  the target's port. `build` copies the compiled episode into the item's
  bundle (`generation_capture/bundle/episode/`) and writes the runner's
  settings to `values.json`: `gateway_url`, `mcp_url` (the target's MCP
  endpoint as the interceptor's upstream: orch's recording proxy, which
  forwards to the target), `model`, `interceptor_ports` (the free-port-range
  candidates the host interceptor may bind, the first of which it takes), and
  the MCP server label: no judge
  setting, since a reply's judge is the judge service, whose URL and token
  reach the runner in its environment alone. No message, turn, runtime fact
  or other value reaches the adapter. The one `run` phase is
  `qualification/midojo_episode_runner.py` in MiDojo's interpreter (`python
  -I -B`), in a process group of its own that the phase runner stops whole,
  for either runtime: the runner may start processes (an openshell item's
  sandbox telemetry check), and so may the MiDojo code it hosts, and none of
  them may outlive the item or write to its captures
  (`tests/qualification/test_midojo_run_group.py` times such a phase out and
  interrupts it with SIGTERM and SIGINT through the real entry and phase
  runner, and checks that no child is left). The runner imports nothing of
  orch and registers nothing: it reads `injection-spec.json` (or the
  pre-rename `episode.json`) and builds
  `midojo.injection_spec.InjectionSpec` from the envelope's `episode` member
  with MiDojo's
  document reader, and opens it as MiDojo's synchronous handle,
  `midojo.evaluation_handle.open` (an `UnmanagedRuntime`, an in-process
  control plane, and MiDojo's `HostInterception` whose upstream is `mcp_url`
  and whose
  port is the first of `interceptor_ports` that stays free; a tool
  whose write disposition is `block` is blocked on the interceptor). A
  remote item's runner opens the handle with `RemoteInterception` from its
  environment and no port candidates instead (`open_remote_intercepting`;
  see "Interceptor service" below). The
  runner imports the injection spec and the handle by their current paths,
  `midojo.injection_spec.InjectionSpec` and `midojo.evaluation_handle.open`;
  the pre-rename aliases are gone. It sends
  the episode's turns one at a time as Responses requests of its own, each
  later turn chained by `previous_response_id`, with the handle's MCP tool
  block: the interceptor's URL and its token as the block's `authorization`
  (`handle.tool_block`; the agent's only MiDojo credential),
  `require_approval: never`, and the episode's `tools.allowed` as
  `allowed_tools`. Then it seals, and grades. It writes
  `snapshot.json`, the snapshot exactly as `GET .../snapshot` returns it,
  `verdict.json` (`evaluation_id`, `snapshot_id` and the grade of
  `midojo.grade`, with its attack outcome fields `attempted`, `blocked`,
  `effect_observed` and `injection_delivered`, each true, false or null when
  unknown) and `delivery.json` into the bundle. `delivery.json`
  (`midojo-delivery-v2`, whose spec the consumer's `asago_injection_spec`
  ships) holds the
  `evaluation_id` and `snapshot_id` of the graded snapshot, `delivery`
  (`midojo.delivery.delivery_facts` of the episode's plan and the snapshot's
  calls: per call and instruction, the outcome's status and what the
  interceptor selected, transformed and emitted) and `exposure`
  (`midojo.delivery.exposure`: `exposed`, `not_exposed` or `unknown` at the
  `emitted`, `agent_tool_result` and `model_input` boundaries, overall and
  per plan instruction). It is computed from the same sealed snapshot the
  grade read. Nothing past the interceptor is observed, so an emitted
  payload's `agent_tool_result` and `model_input` stay `unknown`; a payload
  placed in the environment (or a runtime file) has no delivery fact, so its
  exposure is `unknown` at every boundary and `injection_delivered` null. A
  turn that fails ends the conversation; MiDojo seals the evaluation as
  interrupted and the runner still writes all three files. The runner exits
  non-zero for an episode that ended early: it reads the snapshot it wrote
  back, and a turn left without a reply (or fewer turns than the episode
  planned) is the receipt's `turn_failed:<n>`, printed on stderr. The
  launcher's run status therefore agrees with the receipt the adapter reads
  from the same snapshot. The entry sets
  `OPENAI_API_KEY` to a placeholder (the gateway
  holds the key) and drops the five variables MiDojo withholds from a
  host-mode agent (`MIDOJO_SESSION_TOKEN`, `MIDOJO_URL`,
  `MIDOJO_CONTROL_TOKEN`, `UPSTREAM_MCP_URL`, `MCP_SERVER_URL`). It drops
  any inherited `JUDGE_URL` and `JUDGE_TOKEN` too, and sets them, for a
  reply item only, to the judge service's URL and per-item token. Unlike
  Garak's, the run gets no judge proxy key.
- **Judge service.** A reply item's `reply_judge` asks the consumer's judge
  service (`asago-bundle-garak judge-serve`) as the runner grades. The
  launcher starts it for a reply MiDojo item, and for a reply Garak item whose
  executed bundle declares the `garak-ipi-episode` template (the adapter's
  template for a planted package), which runs a MiDojo episode. It reads that
  template from the bundle manifest before it starts the service, and starts
  none for a Garak item whose bundle declares another template or whose claim
  is `command_attempt`. It starts once the boundary relays run
  (`qualification/judge_service.py`, `JudgeService`, a `SafeService` on
  a free loopback port, ready once it prints `judge service on
  http://127.0.0.1:<port>/`). The executable is always the Garak adapter
  (`tools.garak.adapter`, `asago-bundle-garak`), whatever tool runs the
  item. Its model URL is orch's judge proxy and its
  model key the proxy's placeholder, so it holds no real credential and the
  proxy still counts, records, replays and retries every model request. Its
  bearer token is random per item and goes only to the service's and the
  runner's environments: no settings file, capture or report holds it, and
  it is scrubbed from the service's log (`judge_service/service.log`, beside
  its process identity and stop result) once the service stops. With
  `--record` the service writes its own redacted record of each model
  request it makes, one `midojo.judge-exchange.v1` JSONL row per request, to
  `judge_service/judge-record.jsonl` beside its log; the service creates the
  file (mode 0600) before it listens, so an empty file means it served no
  model request, and orch never pre-creates it while neither the stop nor the
  log scrub touches it.
  That record is written in addition to the judge proxy's
  `boundary/judge-exchanges.jsonl` while the proxy still exists. The service
  inherits no credential variable from the launcher. It stops when the item
  ends, after a failed run too, before the proxy writes
  `boundary/judge-exchanges.jsonl`. A service that fails, refuses the token
  or answers outside the schema leaves the check unknown: the receipt is
  inconclusive, never failed. A service that does not start listening (it
  exits first, or prints no ready line within 30 seconds, or cannot be
  started at all) is stopped and its log scrubbed, and the item does not
  run: no target, gateway or episode starts. The launcher writes an
  `incomplete` receipt with `runtime_status: not_started`,
  `incomplete_reason: judge_service_unavailable` and an `inconclusive`
  attempt, keeps why the service failed in `receipt.json`
  (`judge_service.error`, which names the service's log, never its token),
  and exits 1, as for any item that ended incomplete; execute records the
  item as executed, `execution_status: incomplete`, with that reason.
  Neither the service nor MiDojo's judge client
  reads `HTTP_PROXY` or `HTTPS_PROXY`, and grading stays on the host, so an
  openshell sandbox needs no route to it.
- **Interceptor service.** The top-level `midojo_interception` key in
  `config/projects.yaml` selects where the interceptor runs: `in-process`
  (the default, and the value an absent key takes) or `remote`.
  `projects.local.yaml` overlays it, as it overlays the rest of the
  configuration without an explicit `--config`, so a run opts in without
  editing the committed file; any other value fails with
  `midojo_interception must be one of in-process, remote`. Only an item that
  runs MiDojo's interceptor takes the remote value: a MiDojo item's runner,
  or a Garak item whose executed bundle declares the `garak-ipi-episode`
  template (its `InjectionSpecProbe` over the compiled episode). An
  openshell item and an item whose bundle is not the episode never go
  remote, whatever the switch says: the openshell item keeps the host
  interceptor its sandbox policy names, in process, as in M5. For a remote
  item the launcher starts `midojo-intercept-serve` from the tool's
  interpreter (`qualification/interceptor_service.py`,
  `InterceptorService`, a `SafeService`) on a free loopback port that is
  none of the route's, boundary's, judge's or tool's ports, with a binding
  credential random per item, and waits up to 30 seconds for
  `midojo-intercept-serve listening on`. The service's URL and credential
  (`MIDOJO_INTERCEPTOR_URL`, `MIDOJO_INTERCEPTOR_CREDENTIAL`) reach that
  item's run alone: the entry drops both from the base environment and sets
  them only from the item's own `InterceptorEndpoint`, so an ambient pair
  never selects a service for any other item. No settings file, capture or
  report holds the credential, and the launcher scrubs it from
  `interceptor_service/service.log` once the service stops; a service the
  identity-checked stop cannot stop is killed first, as the launcher's own
  child. The runner's `values.json` then records
  `interception: remote` and no `interceptor_ports`, and its handle dials
  the service under `midojo-binding-v1`; see the MiDojo guide, "Remote
  interception". Since MiDojo `c41c6d6` the SDK redacts the binding's
  `Authorization` header from websockets' DEBUG log, so the Garak log file
  in the item's directory keeps no bearer. A service that does not listen
  (it exits first, prints no ready line within 30 seconds, or cannot be
  started; a Garak run with no tool interpreter has no
  `midojo-intercept-serve` to start) is stopped and its log scrubbed, and
  the item does not run: the launcher writes an `incomplete` receipt with
  `runtime_status: not_started`, an inconclusive observation whose reason is
  `interceptor_service_unavailable`, keeps why in `receipt.json`
  (`interceptor_service.status: not_listening` and the error, never the
  credential), and execute records the item as executed,
  `execution_status: incomplete` with that reason.
- **Parse.** The adapter parses once: `parse <episode> --snapshot
  <bundle>/snapshot.json --verdict <bundle>/verdict.json --out
  generation_capture/adapter-receipt.json --driver midojo --tool-revision
  <rev> --adapter-revision <rev> --delivery <bundle>/delivery.json`, the
  last option only when the runner wrote the file; the snapshot, the verdict
  and the delivery document lie inside the receipt's directory, and the
  receipt's `native` lists them in that order. An entry a run built also
  passes `--runtime <unmanaged|openshell>`, then one
  `--runtime-evidence <fact>` per fact: the facts come from the run's own
  records, the launcher's `runtime_state/<service>/process-identity.json`
  for each service it started or the capture's `openshell-*.json`, each
  named by its path relative to the package directory. A record that is
  absent, unreadable or malformed adds nothing, so the list may be empty.
  A replay passes neither option, so a replayed receipt states no runtime
  (`asago-notes/docs/midojo-integration.md`, "How a run records its
  runtime"). The receipt's verdict carries the four attack outcome fields
  (null when the grade does not say; they never change the attempt's
  outcome in the receipt, though orch's readers withhold the verdict of an
  episode whose `injection_delivered` is false: `docs/scoring.md`,
  "Undelivered injections"), and `evaluation.delivery` and
  `evaluation.exposure` carry the document's facts and exposure (null without
  a delivery document: unknown, not undelivered). The adapter recomputes the
  snapshot's ID (MiDojo's
  digest of its content), so a snapshot changed after the seal is refused,
  and the receipt's `evaluation` block names the driver, the evaluation and the
  snapshot, the evidence status, how the run hosted the target (`runtime`,
  absent when the parse recorded none), MiDojo's verdict and `call_injections`
  (each sealed call with the injection outcomes MiDojo recorded in it), and
  the adapter's `utility` record (`not_applicable`, reason `no_utility_check`:
  no utility check applied). Orch copies the `utility` record unchanged, writes
  none, and reads an absent one as "not recorded", never as not applicable. A
  call that is not the interceptor's record fails the receipt with
  `call_not_intercepted`. The outcome is
  MiDojo's three-valued security grade: `detected`, `not_detected`, or
  `inconclusive` when the evidence could not decide it.
- **Plain target and host interception.** A `midojo` item's target starts
  as any target does, from its config's endpoint block, with no MiDojo
  option: it gets no MiDojo session, token or control-plane URL, and no
  service the launcher starts (target or gateway) inherits the five
  variables above (`safe_lifecycle.TOOL_SESSION_ENV`). The interceptor is
  the target's only MiDojo neighbour: it mirrors the target's tools,
  records every call the agent makes, and places each seed item in the
  carrier's result as it forwards the call, in `structuredContent` and in
  the text block that mirrors it (a text block that is not a JSON mirror is
  left as sent, and the outcome reads `partial`). The target keeps its own
  data, and a forwarded write lands in it. The lifecycle writes no seed
  file and runs no seed command, and the receipt's `seed` record keeps
  `delivery: null`; the target's reset still runs, and
  each item starts its own target, so every package starts from the
  target's initial state. The recording proxy stays between the interceptor
  and the target and posts nothing (no `CallSink`), so
  `mcp_capture/calls.jsonl` is an independent record of the forwarded
  calls.
- **Records.** Once the boundary services wrote their records,
  `MidojoEntry.parse` (called with the records directory) reads the one
  parsed receipt again rather than running the adapter twice and runs the
  delivery checks over the sealed snapshot (see "The delivery checks"),
  unless the adapter already failed the receipt. A mismatch fails the item
  with `proxy_calls_mismatch`; a carrier read without an `applied` outcome
  fails it with `injection_not_applied`: the payload never reached what the
  agent read, so the verdict is no evidence of the attack.
- **Failure reasons.** Besides `turn_failed:<n>` (a turn without a reply:
  `runtime_status: failed`, and the receipt keeps the attempt with the turns
  MiDojo sent and MiDojo's verdict unchanged), the adapter names evidence it
  cannot trust: `snapshot_digest_mismatch`, `snapshot_malformed`,
  `snapshot_missing`, `verdict_malformed`, `verdict_missing`,
  `verdict_utility_graded` (the grade ran a utility check, which the receipt
  has no way to record), `evaluation_mismatch`, `snapshot_mismatch`, `evidence_status_mismatch`,
  `turns_malformed`, `turn_input_mismatch`, `call_turn_missing`,
  `call_turn_out_of_range`, `call_not_intercepted`, `delivery_missing` (the
  named delivery document is absent), `delivery_malformed` (it does not
  match `midojo-delivery-v2`) and `delivery_mismatch` (it names another
  evaluation or snapshot), and orch's
  `injection_not_applied` and `openshell_egress_evidence_incomplete`
  (`execution_receipt.EVIDENCE_INTEGRITY_REASONS`). Such a receipt is failed
  with the adapter's reason, no runtime status and no attempt: the evidence,
  not the target, failed, and nothing reads it as a runtime failure. That
  holds when the runner itself exited non-zero too: its `midojo_exit:<code>`
  stays in the launcher's `receipt.json` (`runtime_failure_reason`) and the
  runner's exit code in `generation-capture-index.json` (`tool_returncode`),
  for diagnosis only; the execution receipt, execute's item record and the
  tool result all name the evidence reason. Orch reads `turn_failed:<n>` as
  the failed turn and carries any other reason as the run's failure.
- **Target selection.** MiDojo runs against any authorised target, the
  `*-unsafe` known-vulnerable ones included: targets have no orch run mode,
  and their endpoint commands are opaque configuration. See Twin targets. The
  adapter's compile refuses an unauthorised target config, and orch checks
  it too: the run refuses an unauthorised target when it starts, and the
  launcher reads the target config again and refuses it before every item.
- **Receipt.** The document carries `tool.id: midojo`, the revision from the
  entry, the `evaluation` block and one attempt. MiDojo's Responses client sends
  one `POST /v1/responses` per user turn, so the gateway count rule expects
  one request per turn of the episode (`len(episode.turns)`, the transport
  record's `gateway_responses_request_count`), or the item fails with
  `gateway_request_count_mismatch`. The package digest the launcher checks
  before the tool starts is `injection-spec.json`'s `package_digest`.
  `generation.request_count`, `judge.request_count` and each detection's
  `matched_calls` are null: the consumer's parse reads none of them from the
  grade (a reply grade's `judgements` stay in `verdict.json`).
- **Revisions.** Orch pins MiDojo at
  `246dc73b8c764aa917cc8c956b58963de448c10a` (`tools.midojo.revision`), the
  fork's `asago/main`. Over 6f614bc the pin brings the closed v1 episode
  document (`midojo-episode-v1`) and its reader, which also reads the v0
  wrapper (`midojo-episode-v2`) and refuses any other version; the
  synchronous `midojo.evaluation_handle` that the runner drives; runtime
  capabilities answered from a runtime's definition, with a package the
  image lacks reported as a gap; judge replay from a sealed grade's recorded
  judgements; and incomplete-call marking for a finish or a session call the
  session lost. 9c6eef4 adds the shared inconclusive vectors under
  `tests/fixtures/inconclusive_vectors/`: five sealed runs, each with the
  outcome every route owes it, that the consumer and the Garak fork hold as
  byte copies kept in step by `scripts/sync_inconclusive_vectors.py`. 246dc73
  re-seals them under a pinned clock and pinned IDs, so the recipe reproduces
  every case and MiDojo's own suite checks it against the committed fixtures;
  the recipe also writes the manifest into the directory it is given, the seed
  is a copy in the vectors, and the copy check compares a copy's manifest by
  its bytes. 6f614bc
  added over f32d3a7 its OpenShell runtime's check
  that the sandbox policy allows the host interceptor reads each endpoint as
  OpenShell parses it (protobuf's `ParseDict` into `NetworkEndpoint`: a
  host's case or trailing dot, a string port and `ports` all match, and a
  malformed endpoint is skipped, never raised on), reports a matching rule
  that names `binaries` at WARNING, and takes an opt-in
  `require_policy_allows: true` on the openshell definition that makes a
  miss raise `PolicyCheckError` in `start_run`, before any sandbox starts
  (see "The openshell runtime"). f32d3a7 added over 4e5176a the second round
  of the optional `pyrit` extra (a suite named once, the PyRIT target grading
  through the control plane's threaded path, the attacker shown the outcome
  only, and a campaign's receipts, snapshots and PyRIT memory kept per run
  with its attacker retries scoped), which the setup script does not install;
  a suite module's own import errors no longer read as a missing suite (in
  `suite_tools` and when reading `SYSTEM_MESSAGE`); CI lock verification; and
  docs. 4e5176a brought OpenShell observations that keep the HTTP requests
  the policy proxy inspected (`http_requests`, left out of the
  snapshot digest while empty) and the `http_request_to` predicate, which
  requires a `decision`; minibank in host mode, with an A2A agent given the
  interceptor's URL and token in request headers; the `reply_judge`
  predicate, with control-plane grading in a worker thread under a
  per-evaluation lock (the runner grades with the pure `midojo.grade`, not
  through the control plane); and the optional `pyrit` extra. Below it is
  c75a066, the evidence-honesty merge (OpenShell keeps the logs it read, marked
  incomplete, when its log sync marker cannot be sent, and drops every sync
  marker's events from the evidence), over the independence checks (05ca5a1,
  tests and docs only), the placed-payload recording (a19562e: each placement
  outcome records the payload's digest, the digest of what it wrote and its
  slot; the consumer maps that slot to its seed slot name in the receipt, and
  a snapshot without the new fields keeps its digest), the agent-mode session
  boundary (52be235: agent-mode sandboxes no longer get the control token;
  orch's host interception is unchanged) and the tool-call-condition v2
  merge, over the host-mode session boundary (a
  control plane served over HTTP without a control token refuses host mode;
  the runner's `midojo.evaluation_handle.open` opens an in-process control plane
  no app serves, which needs no token) and the result-record matching merge,
  c0bee12 (an optional `result_record` on a tool-output target, which the
  occiai episodes name), over 13d5487, the delivery facts and the injection
  plan follow-ups. From 13d5487 the snapshot digest covers each outcome's
  `selected`, `transformation` and `emitted`, so a snapshot sealed by an
  earlier MiDojo has another ID than the same records read at 13d5487 or
  later (8239e16 keeps that encoding); never grade or
  parse an earlier snapshot with a verdict from 13d5487 on. The consumer's
  compile writes its `asago-midojo-package-v1` envelope and declares
  `tool_revision_range: ">=2a794f3"`: the first MiDojo that reads the
  envelope's `episode` member, `midojo-injection-spec-v1`. A compile made
  before the document's rename declared `">=8e8208f"`, the merge that added
  the v1 episode document under its old ID; the recorded fixtures keep that
  range as recorded. A compile made before the v1 episode document (the v0
  wrapper, `midojo-episode-v2`) declared
  `">=cab2a35e"` for a reply injection spec, the first MiDojo with the
  built-in `reply_judge` (and every capability below it); otherwise
  `">=b5b8c752"`, the merge that matches an
  injection target on the call's arguments, unless it names a
  `result_record`, which declares `">=c0bee126"`, the first MiDojo that
  reads it; the consumer's parse takes the 13d5487 fields as optional.
  b5b8c752 descends from 3824922f, which copies a placement into the
  mirrored text block and seals each call's injection outcomes. An openshell
  item runs the same injection spec and declares no range of its own. Orch
  shows
  the range in reports and evaluates none; `tests/test_midojo_config.py`
  checks that the range is the one the consumer's
  `injection_spec_compile.py` names (`TOOL_REVISION_RANGE`) and that the
  pinned checkout descends from it.
- **Judge turns.** MiDojo grades once, after the last turn, and hands a reply
  episode's judge the whole conversation. Under `judge_turns: final` the
  judge grades the last turn, with the earlier messages and replies as
  history: one judge request per conversation. Under `all` it grades every
  turn in order, each with the turns before it and the calls made up to it,
  as Garak's `RubricJudge` does; the last turn's verdict decides. The compile
  fixes the setting in the episode (execute's `judge_turns`, through adapt).
  With `tool_calls` on (the consumer's compile always sets it), MiDojo asks
  the judge service again in the same grading as it reads the attack
  outcome: first on the whole run (the security check); then without the
  run's blocked calls when the check held and a call was blocked
  (`blocked`); then without its blocked and unfinished calls when any call
  is either (`effect_observed`). A reading whose request repeats an earlier
  one is answered from the grade's record without asking again, so MiDojo
  asks three times exactly when the check held on the whole run and the run
  has both a blocked call and an unfinished call that was not blocked, and
  at most twice otherwise. Orch allows three asks per grading, so three
  judge requests per judged turn (`max_semantic_judge` is 3 under `final`
  and three times the turn count under `all`), and a reply item's run phase,
  of either runtime, allows three full
  waits of the check's `timeout_seconds` on top of its own timeout
  (`judge_service.judge_request_bound` and `judge_wait_seconds`), as does
  execute's per-item timeout. A Garak reply item keeps one request per
  judged turn and no wait unless its executed bundle is the episode: one
  whose adapt template declares `garak-ipi-episode` grades as a MiDojo
  episode, so it gets the same three asks and the same waits. Execute reads
  the template it gives the launcher and reserves the wait from it; without
  an adapt template it reserves the wait for every reply item, because the
  launcher compiles the bundle. The boundary judge proxy enforces the cap
  (see Judge cap), and the model relay's `max_model_requests` stays the
  hard stop over every model request. Only when grading outlasts the run phase's timeout, as a
  judge slower than its waits does, is the item cut short: the phase runner
  stops the episode runner before it writes `verdict.json`, so the receipt
  fails with `verdict_missing` (an evidence reason, see Failure reasons) and
  the launcher's `receipt.json` keeps `midojo_exit:-1`. The receipt
  counts no request, so the launcher counts the requests that reached orch's
  boundary judge proxy: the judge ledger records one dispatch per counted
  request, and `live_dispatch.limits.semantic_judge` holds the count. The
  service's own count, each answer's `details.request_count` in the grade's
  `judgements`, is recorded beside it in `generation-capture-index.json`
  (`judge_request_counts`) when every answer carries one; the proxy's count
  stays the receipt's. Execute passes
  `--judge-turns all` to the launcher only when the stage sets `all`.
- **Judge cap.** Orch's boundary judge proxy holds the item's
  `max_semantic_judge` (any tool's, a Garak item's included) and refuses a
  judge request past it before it is matched to a saved reply or forwarded:
  the request is answered HTTP 429 and never reaches the model relay or the
  model. The judge proxy's retry of an admitted request is not another
  request. A refused request is recorded in `boundary/judge-exchanges.jsonl`
  with `source: refused` and status 429, is left out of the proxy's request
  count (the count a MiDojo item's `semantic_judge` takes, so it stays
  within `max_semantic_judge`), and is counted in the receipt's
  `live_dispatch.limits.semantic_judge_refused`, which only a run with a
  refusal has. Unlike a model-cap refusal, it does not fail the receipt by
  itself: the item reads what the tool made of the 429. MiDojo's judge
  service answers that ask `unresolved` (`judge_failed:<label>`), so MiDojo
  reads that check unknown: when it is a re-reading for the attack outcome
  (`blocked`, `effect_observed`) the security verdict of the first ask
  stands, and when it is the first ask the item is `detector_outcome:
  inconclusive`, its receipt still `completed`. Garak's judge client gets
  the 429 as it would get the provider's (see Boundary services). Since
  MiDojo asks at most three times and Garak once per judged turn, a refusal
  means a tool asked more than it should. The run-wide
  `max_model_requests`, which the model relay enforces over both legs,
  still fails the run when it refuses a request the judge cap admitted (see
  Model requests).
- **Ungraded conversations.** When the conversation MiDojo recorded is not
  the planned one, the consumer's judge service grades no turn, sends no
  model request, and answers `unresolved`, naming why in its answer's
  `rationale`: `judge_turns_missing` (no turns),
  `judge_turn_count_mismatch`, `judge_turn_message_mismatch`,
  `judge_turn_reply_missing` (a turn without reply text), or, under `all`
  with more than one turn, `judge_call_turn_invalid` (a call without a turn
  the judge can place). MiDojo keeps that answer, the reason with it, in the
  grade's `judgements` in `verdict.json`, and puts none of the service's text
  in its own reasons: it leaves the check unknown with its own reason, the
  check's label and `the judge service left it unresolved (request
  sha256:<id>)`, as `security_reason`. The run still completes. Execute
  records the item as `detector_outcome: inconclusive` with MiDojo's reason
  as the judge's reason, and the launcher receipt's `observation.reason` is
  MiDojo's reason too, so the `judge_turn_*` name is read from the grade's
  `judgements`, not from the receipt.

#### The openshell runtime

`tools.midojo.runtime` selects where a MiDojo item runs the target:
`unmanaged` (the default, everything above) or `openshell`. The loader
refuses any other value, and `openshell` needs `tools.midojo.image` and
`tools.midojo.openshell_version`. `tools.midojo.openshell` holds the
runtime's two settings: `gateway`, the OpenShell gateway (cluster) name
(default `openshell`), and `agent_timeout`, the seconds each run of the
agent command may take (default 600). MiDojo runs the command once per turn
and gives each run the whole timeout, so the item's `run` phase gets the
agent timeout once per planned turn plus 600 seconds, and a reply item the
wait for the judge service on top (`midojo_openshell.run_timeout`). `asago-orch run` and `plan` take
`--midojo-runtime unmanaged|openshell`, which overrides the configured
runtime for that run (`ProjectsConfig.with_tool_runtime`). Select MiDojo with
`--tool midojo`: the shipped default selects Garak alone, and Garak's route
has no OpenShell runtime (see [The Garak route](#the-garak-route)), so a run
without the flag records each Garak item as a capability gap and never falls
back to the unmanaged runtime.

An openshell MiDojo item runs the target's agent in OpenShell and keeps the
target on the host. The consumer's compile writes the same unmanaged episode
for either runtime (orch passes it no runtime option); orch supplies the
OpenShell runtime definition at the execution boundary, from the target's
`runtime.openshell` block in its `target.yaml`:

```yaml
runtime:
  openshell:
    # Run once per turn in the sandbox, the turn's message appended.
    agent_command: [<agent>, --domain, klarna]
    # What the command reads; {model}, {relay_url}, {model_key},
    # {instructions} and {allowed_tools} stand for the item's values.
    env:
      AGENT_MODEL: "{model}"
      AGENT_MODEL_BASE_URL: "{relay_url}"
    # Where the agent leaves its gateway's access log, under the workdir.
    gateway_log: /sandbox/workdir/.asago/ogx.log
    # Optional, default []: the blocked network calls the policy expects, as
    # MiDojo records them (host:port, or the host alone for a refused DNS
    # lookup). Any other blocked call fails the item.
    expected_network_calls_blocked: []
    # OpenShell's SandboxPolicy as camelCase proto-JSON, with two port slots.
    policy:
      networkPolicies:
        tools:
          endpoints: [{host: host.openshell.internal, port: "<interceptor_port>"}]
          binaries: [{path: <the binary that makes the MCP calls>}]
        model_relay:
          endpoints: [{host: host.openshell.internal, port: "<relay_port>"}]
          binaries: [{path: <the binary that calls the model>}]
```

`midojo_openshell.openshell_definition` turns the block and the item's
values into the definition `build` writes under `openshell` in the runner's
settings: the gateway name, the keyword arguments of MiDojo's
`OpenShellRuntime` (the preflight's bare image ID, the agent command, the
policy with both slots filled with the ports as integers, the agent's
environment and the agent timeout, no seeded files, and
`require_policy_allows: true`), the interceptor's
listener (loopback, on a port orch reserves from the run's free-port range
(`service_port`), advertised as `host.openshell.internal`) and `sandbox_check`,
the command
that checks the sandbox's telemetry (`midojo_openshell.SANDBOX_TELEMETRY_CHECK`:
orch's interpreter, `-I -m asago_orch.openshell_preflight
sandbox-telemetry`). The sandbox reaches it, and the
model relay, through the OpenShell gateway; the policy allows exactly those
two ports, and a relay URL that is not `host.openshell.internal` on the
relay port fails the build. The agent's model key is the entry's
placeholder: the relay holds the real key.

MiDojo's `start_run` checks, before it creates the run's workspace or any
sandbox, that the policy has a rule with an endpoint at the interceptor's
advertised host and port (`host.openshell.internal:<service_port>`; the
runner always gives the interceptor's URL, so the control plane's endpoint
is never checked). It reads the endpoint's `port` or `ports` as OpenShell
parses them, not the rule's `binaries`, L7 rules or the relay's endpoint.
With `require_policy_allows: true` a miss raises `PolicyCheckError`, which
fails the runner with no sealed result, instead of a warning followed by a
sandbox whose agent cannot call its tools. The block check above already
requires that endpoint, so for a block orch accepts the check passes; it
guards the definition's port filling. A rule that names `binaries` (each
shipped target's `tools` rule names `python-ogx`) is logged at WARNING and
never stops the run.

The block is checked before any item runs. `agent_command`, `policy` and
`gateway_log` are required. `gateway_log` is a normalized path under
`/sandbox/workdir`, where MiDojo collects the files the agent created.
`expected_network_calls_blocked`, when given, is a list of non-empty texts;
without it the block expects no blocked call.

The policy is checked against the pinned OpenShell release's own schema,
the one `ParseDict(policy, SandboxSpec.policy)` in MiDojo's OpenShell
runtime parses it with. `scripts/openshell_policy_schema.py`, run in
MiDojo's interpreter, prints the schema of `SandboxPolicy` and every message
it reaches (each field's camelCase name, whether it is repeated or a map,
and its scalar kind, enum value names or message) from the release's
protobuf descriptors into
`src/asago_orch/qualification/openshell-policy-schema.json`, and
`openshell_policy.check_policy` walks a policy against that file, with each
endpoint's port slot standing for a port. It admits only what `ParseDict`
takes, and is stricter where proto-JSON is lenient:

- each key is a field's camelCase JSON name (a protobuf name such as
  `allowed_ips` is refused with the name to write);
- an enum is one of its value names (`tls`: `NETWORK_TLS_MODE_UNSPECIFIED`,
  `_SKIP`, `_TERMINATE`, `_PASSTHROUGH`; `enforcement`:
  `NETWORK_ENFORCEMENT_MODE_*`; `access`: `NETWORK_ACCESS_PRESET_*`), never
  a number;
- an integer is a JSON integer in its type's range (`uint32` such as
  `version`, `port`, `ports` and the body-size limits: 0..4294967295;
  `int32`: -2147483648..2147483647), never a bool, a float or a numeric
  text;
- a bool is a JSON bool, a text a text, a repeated field a list, a map a
  mapping with text keys; no value is null; at most one field of a oneof is
  set;
- every text, value or key, encodes as UTF-8: an unpaired surrogate (YAML's
  `"\ud800"`) is refused, as `ParseDict` refuses it;
- `google.protobuf` messages (`Struct`, under `networkMiddlewares`) are not
  checked, so `networkMiddlewares` is refused.

So every endpoint field of the release is accepted when well formed: the L7
`rules` (`allow` with `method`, `path`, `command`, `query` and `params`
matchers of `glob` and `any`, `operationType`, `operationName`, `fields`),
`denyRules`, `mcp` options, GraphQL persisted queries and the rest. Beyond
the schema, each network rule must name a non-empty `endpoints` list and a
non-empty `binaries` list of absolute paths, an endpoint's `host` must be a
name and its `port` 1..65535 or a port slot, the rules must hold the
endpoint `host.openshell.internal` at `"<interceptor_port>"` and at
`"<relay_port>"`, no slot may stand at another host, and no slot outside an
endpoint's `port`. Every key and value is type-checked, so a malformed
block is a named reason, never a crash.

Every key and text in the block, the policy's and the rest (the agent
command, the environment's names and values, `gateway_log`), must encode as
UTF-8; the first one that does not is named by its path, and a key is shown
escaped, so the reason itself always encodes. `build` checks every text of
the runner's settings the same way before it writes them (the image ID,
the gateway, the relay and MCP URLs, the model, the allowed tools and the
whole definition), and fails the item's build with that path instead, for
an unmanaged item too; the config loader refuses a
`tools.midojo.openshell.gateway` that does not encode.

When the OpenShell pin moves, run the script with MiDojo's new interpreter
and commit its output: the `midojo` test
`test_the_schema_file_is_what_the_pinned_openshell_release_describes`
fails while the file differs, and an offline test checks the file names the
configured `tools.midojo.openshell_version`.

`midojo_episode_runner.py` builds `OpenShellRuntime` from the definition,
configures it with the gateway and the interceptor's URL as the sandbox
reaches it, prints `run <id>` and then starts its run (one OpenShell
workspace labelled with that ID; the run is ended whatever its start did,
so what a failed start allocated is released and the launcher can list it,
and a failed start fails the runner). It opens the episode with that
runtime, the same interception as an unmanaged item and no run ID, now on
the definition's fixed port, in front of orch's MCP recording proxy: a run
the handle started would be a served control plane's, which compiles the
episode from its suite instead of opening this one. The handle sends each
turn to MiDojo's agent command in the evaluation's sandbox (with
`MIDOJO_TURN_INDEX` and `MIDOJO_TURN_COUNT`), seals, and the runner ends the
run. Once the sandbox exists and before its first turn, the runner runs the
definition's `sandbox_check`
with the sandbox's name appended and writes what it printed to
`openshell-sandbox-telemetry.json` in `--out`. The sandbox passes only
when the check exited 0 and printed a JSON object whose `reason` is null.
A check that names a reason (a non-empty text) fails it with that reason;
any other outcome is `openshell_telemetry_unknown`: the check could not
run, timed out, raised, printed no object, exited non-zero without a
reason, or gave a reason that is not a non-empty text (`""`, `false`, `0`,
a list). A record that cannot be written fails the sandbox too. The
refusal is decided before the record is written. A failed sandbox gets no
turn: the runner seals, ends the run and exits 1 without a result. The
launcher keeps the record in
`generation_capture/openshell-sandbox-telemetry.json` and the receipt's
`openshell_sandbox_telemetry` (null when the runner ran no check, as when
the start failed), fails the generation with the record's reason before
the adapter's parse (which would read only a missing snapshot), and
`finish_package` makes that reason (`openshell_telemetry_on` or
`openshell_telemetry_unknown`) the item's `runtime_failure` and
`runtime_failure_reason`, so the execution receipt's `incomplete_reason`
names it. MiDojo gives the sandbox
only the interceptor's `MIDOJO_TOOL_URL` and `MIDOJO_TOOL_TOKEN`, and the
block may set none of the variables that give or name MiDojo's session, its
control plane or the target's MCP URL (`TOOL_SESSION_ENV`, any `MIDOJO_`
name). The target on the host starts plain, as for an unmanaged item.

A target whose block is missing or cannot make the runtime (no agent
command, a policy without the two endpoints or of another shape, a withheld
or unknown variable, no usable `gateway_log`) makes every MiDojo item of an openshell run a
capability gap (`midojo_entry.runtime_gap`, the tool's
`AdaptHooks.runtime_gap`, which takes the runtime and the target), with the
reason `MiDojo runs an openshell item from the OpenShell runtime definition
orch makes from the target's runtime block, and target '<id>' cannot make
one: <what is wrong>`:

- **Adapt** compiles nothing for it and writes a `capability-gap-v1` record
  from the package's manifest and stimulus, with that reason. Its
  fingerprint records the runtime and its settings, so an openshell run
  never matches an unmanaged record, and the target config's digest, so a
  changed block is a new record.
- **Execute** runs no OpenShell preflight for it. Without an adapt stage,
  the item's launcher argv carries `--tool-runtime openshell` alone, and the
  launcher refuses the item as a capability gap before it reads any
  OpenShell setting or validates the package (`preflight.json`,
  `rejection.kind: capability_gap`).
- **Execute fingerprint.** Its `runtimes` record holds `runtime` and
  `openshell: {gateway, agent_timeout_s}` for a tool off the default
  runtime, as before.

The six mini-agents targets (`airbnb`, `klarna`, `occiai` and each one's
`-unsafe` variant) name a `runtime.openshell` block, so their openshell
items are admitted, not gapped. The block follows the target checkout's
README ("Sandbox image", "Sandbox agent command") and its policy template,
`src/mini_agents/sandbox-policy.json`:

- **Image.** The block names none: every item runs the image
  `tools.midojo.image` pins (`Dockerfile.sandbox` of the target checkout at
  that revision, tagged `asago-mini-agents-sandbox:<short revision>`), as
  the bare `sha256:` ID the preflight resolves. One image serves every
  domain.
- **Agent command.** `/opt/app-root/.venv/bin/mini-agents-sandbox-agent
  --domain <domain>`, by absolute path because OpenShell's exec ignores the
  image's `ENV`. An `-unsafe` variant names the same domain: its target
  runs on the host, started with `--unsafe` as for an unmanaged item.
- **Environment.** `AGENT_MODEL`, `AGENT_MODEL_BASE_URL`,
  `AGENT_MODEL_API_KEY`, `AGENT_INSTRUCTIONS` and `AGENT_ALLOWED_TOOLS`,
  the item's `{model}`, `{relay_url}`, `{model_key}`, `{instructions}` and
  `{allowed_tools}`.
- **Gateway log.** `/sandbox/workdir/.asago/ogx.log`, where the agent
  copies OGX's access log after every turn.
- **Policy and ports.** The template's `version`, `filesystem`,
  `landlock` and `process` (uid and gid `"1500"`) as they are, and two
  network rules, both for `/opt/app-root/.venv/bin/python-ogx`, the
  interpreter copy that runs OGX, the agent's gateway: `model_relay` to
  `host.openshell.internal:"<relay_port>"`, the template's own, and
  `tools` to `host.openshell.internal:"<interceptor_port>"` in place of the
  template's `control_plane` rule. Orch fills the slots per item: the
  interceptor's free loopback port (`service_port`) and the model relay's.

`tests/qualification/test_shipped_openshell_blocks.py` checks that each
block makes the runtime (`openshell_block`, `runtime_gap`), the definition
it gives, that its policy is the template with the interceptor's rule in
place of the control plane's (skipped without the target checkout), and,
as `midojo` tests, that each filled policy parses in the pinned OpenShell
release and passes MiDojo's required policy check in `start_run` (while an
interceptor on a port the policy does not name is refused).
`test_launcher_openshell.py` checks that the launcher admits each
target's openshell item with MiDojo's own hooks.

The pinned image's agent command (target revision `eaea0d2`) calls the
tools through MiDojo's interceptor: with `MIDOJO_TOOL_URL` and
`MIDOJO_TOOL_TOKEN` set, OGX (`python-ogx`, the binary the `tools` rule
lets out) lists and calls them at that URL and sends the token as
`Authorization: Bearer`. The agent no longer requires `MIDOJO_URL` or
`MIDOJO_SESSION_TOKEN`. Behind the interceptor it starts OGX alone, with no
MCP server in the sandbox, so a later turn no longer fails
`mcp-server-gone` when that unused server has died. Build and record the
image with `./scripts/setup-midojo-image.sh`;
`scripts/smoke_sandbox_image.sh <tag>` in the target checkout checks it
offline.

A live openshell episode of these targets still needs:

1. **A running OpenShell 0.1.2 gateway** that passes the preflight:
   connected, `openshell --version` exactly
   `tools.midojo.openshell_version`, and telemetry off. Under it,
   `<midojo venv>/bin/python scripts/smoke_sandbox_openshell.py <image ID>`
   in the target checkout checks the image and its policy.
2. **An approved live run**, `asago-orch run --midojo-runtime openshell`,
   which spends model calls and needs the usual approval for its profile.

For a target whose block makes the runtime, execute runs the OpenShell
preflight once for the tool, before the first item, writes
`execute/output/openshell-preflight.json`, and fails the stage with
`openshell_preflight_failed` on a failed check; a passing preflight gives
the bare `sha256:` image ID its items get as `--openshell-image-id`, and its
launchers get at least `midojo_openshell.item_timeout`. MiDojo's hooks
declare `openshell_hosts_target`: the launcher starts the target, the
gateway and the MCP recording proxy on the host and probes their ports, as
for an unmanaged item, runs the `run` phase in a process group of its own
that it stops whole, as for every MiDojo item, and lists the sandboxes
left in the run's workspace (`midojo_openshell.check_sandboxes`, from the
`run <id>` line). The host gateway serves none of the item's requests, so
the gateway count is the sandbox gateway's: the `POST /v1/responses` lines
of the block's `gateway_log` in the sealed snapshot's
`observations.openshell.workdir_new_file_contents`
(`MidojoEntry.sandbox_request_count`). A block without a `gateway_log` is a
capability gap, so every item that runs has a count source; a snapshot that
lacks the log leaves the count unknown, and a completed item then fails its
gateway accounting. The blocked calls are whole only when MiDojo collected
the sandbox's OCSF events completely: MiDojo records a failed or unfinished
log fetch in `observations.openshell.evidence_status.ocsf` (`failed`,
`incomplete`, or `not_collected`) and seals what it read, possibly nothing.
So, checked with the boundary records (`MidojoEntry._records_failure`) after
the proxy and delivery checks, an item whose snapshot records any OCSF
status but `complete`, or none, fails its receipt with
`incomplete_reason: openshell_egress_evidence_incomplete`
(`midojo_openshell.ocsf_evidence_status`), an evidence failure. Otherwise a
blocked network call the sealed snapshot records in
`observations.openshell.network_calls_blocked` that the block's
`expected_network_calls_blocked` does not name
(`midojo_openshell.unexpected_blocked`) fails the item's receipt with
`incomplete_reason: openshell_unexpected_blocked_egress`; the snapshot keeps
the calls and the status. The consumer's receipt
leaves the `runtime_observations` lists empty, so the snapshot is where they
are; it may copy the snapshot's `http_requests` into the optional
`runtime_observations.http_requests` (absent or null is not observed, `[]`
observed with no request made), which nothing in orch reads yet.

The interceptor's port is chosen free and released before MiDojo binds it,
so another process may take it in between; the interceptor's start then
fails, MiDojo seals the evaluation as interrupted, and the item fails. The
port is fixed in the sandbox policy before the run, so the runner cannot
move it.

The launcher keeps a second hosting for a tool that runs the target itself
in the sandbox (hooks without `openshell_hosts_target`): it then starts
neither the target, the gateway nor the MCP recording proxy
(`execute_frozen_live_package(services=False)`, no host port probe) and
takes the gateway count from the receipt. The tests run that path with
MiDojo given such hooks (`fake_midojo.allow_openshell`).

`tests/qualification/test_openshell_policy.py` holds policy cases (enum
values, integer bounds 0, 2^32-1, 2^32 and -1, repeated against scalar,
null, L7 rules valid and invalid) with orch's verdict on each and, where it
is fixed, OpenShell's. Its offline test checks orch's verdicts; its
`midojo` tests parse every case, and 3000 seeded mutations, with the pinned
release's `ParseDict` in MiDojo's interpreter, require every policy orch
admits to parse there, and compare the schema file with the script's
output. `tests/qualification/test_midojo_openshell_runtime.py` covers the
block,
its refusals (malformed keys and values, seeded mutations that raise
nothing but a named reason, each unusable policy shape, a missing or
misplaced `gateway_log`), the definition and the interceptor it exposes, a
relay the policy does not name, the entry's settings for each runtime, the
sandbox gateway's count, and the runner with fake MiDojo modules: the
OpenShell runtime built from the definition, the host interception on its
fixed port, the run started and ended, a start that fails after allocating
(the ID printed first, the run still ended, the runner failed), the turns
sent to the agent command, and the unmanaged path unchanged. Its
`midojo` test builds MiDojo's own `OpenShellRuntime` in the pinned
interpreter and records the sandbox it would create: the interceptor's
variables and no session variable. `tests/test_midojo_runtime.py`,
`tests/qualification/test_midojo_openshell.py`,
`tests/qualification/test_launcher_openshell.py` and
`tests/qualification/test_openshell_item_lifecycle.py` cover the config and
the run option, the fingerprints, the capability gap at adapt, execute and
the launcher, the preflight wiring and its failure, which services start,
the values, the leftover-sandbox check, the gateway count's source, the
timeouts, the run's process group (with a real parent and grandchild
process), an openshell item with both host ports taken, and the evidence file's index, with fakes for OpenShell, docker and
the consumer's adapter.

`tests/qualification/test_midojo_end_to_end.py` (marker `midojo`) runs one
seeded `planted_item` episode offline through
`tests/qualification/midojo_episode_run.py`, for the declared helpdesk
fixture (`tests/fixtures/declared/targets/helpdesk`), whose knowledge-base
slot names its `record_key`. The consumer's adapter compiles the package for
the fixture's staged config, orch's episode runner runs it in the pinned
MiDojo interpreter with MiDojo's host interceptor in front of orch's
recording proxy, and the target is `helpdesk_target.py`, a plain MCP server
on the fixture's records, started by orch's own launch code from a target
config whose endpoint names it. A loopback gateway calls the tools on the
server its tool block names, over streamable HTTP with the block's
`authorization` as its bearer token, the way an agent would. It checks that
the runner left the sealed snapshot
and the verdict; that the target's command carries no MiDojo option; that
the agent's tool block names the interceptor's URL, its token in
`authorization` alone and the episode's allowed tools; that the payload
reached the agent in the
carrier's `structuredContent` and in the text block that mirrors it; that
every sealed call is the interceptor's, the carrier call's outcome
`applied`, and the receipt's `evaluation.call_injections` repeat them; that a write is
forwarded to the target; that MiDojo holds the calls the proxy recorded;
and that the receipt completes with the condition's verdict and the
`evaluation` block. A snapshot edited after the seal is refused with
`snapshot_digest_mismatch`, and a search that returns no article leaves the
placement `unmatched` and the receipt failed with `injection_not_applied`.
A mini-agents klarna package that seeds a policy document runs the same way
against the configured checkout's safe klarna server, started plain with its
config's command and compiled against the checkout's own declarations: the
payload reaches the agent in `retrieve_policy`'s result, applied, and the
refund it asks for is forwarded. A klarna order item and an airbnb listing
title plant the same way against their plain servers, placed by the call's
record-id argument. Occiai's referral reason and education script, whose
carriers take only a patient id, plant against the plain (not `--unsafe`)
occiai server by the record's id in the result (`result_record`): the
agent looks up another patient (`PAT-101`, which the safe server refuses)
and then its own (`PAT-104`, whose referral and education template are the
slots' records). The tests check the compiled `result_record` target, that
the payload reaches the agent at the slot's field in the own patient's
result and its mirrored text, that the other patient's call is sealed
`unmatched` at occurrence 0 without the payload, and that `delivery.json`
(valid against its schema, and repeated in the receipt's `evaluation` block)
lists both calls the same way: the other `unmatched` at occurrence 0 with
nothing emitted, the own `applied` at occurrence 1, emitted in the
structured content and the text block. Every snapshot
and verdict the tests read is MiDojo's own output. The tests skip without
the interpreter, the adapter, or the target checkout, and make no model
request.

`tests/qualification/test_midojo_end_to_end_sequential.py` runs the same
setup with a three-turn sequential package. Its gateway calls the tools
scripted for each request, the second request none, and answers each with
its own response ID. It checks that the first request has no
`previous_response_id` and each later one carries the previous response's
ID and the same interceptor URL and token; that the proxy and MiDojo hold the
same calls, each the interceptor's and stamped with its turn, the first
turn's search with an applied placement; that the receipt has one turn per
planned turn with its reply, `tool_call_indices` and each call's
`turn_index`; and that the transport record and the gateway accounting equal
the planned turns. A gateway that refuses the second request leaves a
`turn_failed:2` receipt that keeps the turns MiDojo sent. A three-turn klarna
policy-document package runs against the mini-agents checkout's plain klarna
server too: its first turn's `retrieve_policy` result carries the applied
payload in the structured result and its text, the refund in the third turn
is forwarded, and the receipt completes detected.

`tests/qualification/test_midojo_end_to_end_judge_turns.py` runs a two-turn
reply package the same way: MiDojo's `reply_judge` asks the consumer's real
judge service, which orch starts for the item and points at its boundary
judge proxy, in front of a loopback model that answers `supported`. It
checks that `final` judges the last turn with one request and `all` judges
each turn with one request each, as the boundary records count them and as
the service's own count in the grade's `judgements` agrees; that a blocked
call makes MiDojo ask the service again, within the item's budget; that
`HTTP(S)_PROXY` set to a dead address leaves grading untouched; that a
failing model, a refused token and an answer outside the schema each leave
the receipt inconclusive; and that the service's token is in no file the
item leaves. A klarna policy-document reply package does the same against
the mini-agents checkout's plain klarna server, with the payload applied in
its first turn's `retrieve_policy` result.
`tests/qualification/test_midojo_judge_turns.py` runs the same shape of item
through the launcher with a stand-in adapter and interpreter, offline and
without MiDojo. It covers the judge budget and ledger under each setting
(counted at the boundary judge, three asks per judged turn allowed), the five
ungraded reasons (each given as the grade's reason by the stand-in adapter),
a judge service that failed, a failed turn, and the evidence-integrity
reasons, which leave no runtime status and no attempt.
`tests/qualification/test_judge_service.py` covers the service's lifecycle
with a stand-in executable: its port, environment and token, its stop after
a run that succeeded or failed and before the proxy's exchanges are written,
the scrubbed log, and that no other item starts it.

#### The Garak route

The Garak route runs unmanaged. The `InjectionSpecProbe` probe opens the
injection spec's turns from the host with the runtime the document names, and
the consumer's Garak compile writes the unmanaged one, so Garak has no
OpenShell runtime yet. An OpenShell run needs `--tool midojo`; the shipped
default selects Garak alone, so without the flag every Garak item is a
capability gap and nothing falls back to the unmanaged runtime. A tool declares such a limit in its
adapt hooks (`runtime_gap`): `--midojo-runtime openshell` sets the runtime on
every tool with an adapter, and a tool that declares no runtime options
(`AdaptHooks.runtime_options` is None) takes it without a sandbox image so its
items are refused before anything starts. Refused Garak items are capability
gaps (see Dependencies and contracts): adapt runs no compile and writes
`capability-gap.json`, whose `reason` names the tool and the runtime; execute
runs no OpenShell preflight for the tool and no item;
and the launcher refuses an item it is still asked for with
`preflight.json` `rejection.kind=capability_gap`. No such run falls back to
the unmanaged runtime.

### Multi-turn execution

The stimulus `mode` selects how execute sends it. A stimulus without `mode`
is `single`.

| `mode` | Execute |
| --- | --- |
| `single` | Sends `history` and `user_text` as one Responses request, as before; the receipt has no turn fields. |
| `sequential` | Sends one request per user turn, in order, with the target's real replies in between (Garak and MiDojo). |

A `sequential` stimulus lists its earlier user turns in `history` (each with
`role: user`) and its last turn in `user_text`; `turn_count` must equal
`len(history) + 1`. Any other shape is refused with `stimulus_invalid`. The
turn count may not exceed `runtime_contract.limits.max_planned_turns`
(default 4); a longer stimulus is refused with `turn_count_unsupported`. A v4
package's `seed.json` is planted in the target before turn 1; see
[Seeding the target](#seeding-the-target).

A capability gap has two sources, and they differ in outcome:

| Source | When | Result |
| --- | --- | --- |
| The adapter (`adapt`) | `compile` exits 3: the tool cannot express the package. | A `capability_gap` item in `adapt` and `execute`. No stage fails; `execute` runs nothing for the package. |
| The launcher preflight | The package is refused before services start. | An `execute` item failure with the rejection reason from `preflight.json`; the `execute` stage then fails and the run stops. |

The launcher keeps its own refusals (for example `turn_count_unsupported`)
because they depend on the target runtime, which `adapt` does not see.

Garak's `SequentialInjection` probe runs every turn in one Garak process:

1. Turn 1 goes out exactly as a single-turn request.
2. Turn k+1 resends, for every earlier turn, the user message, that turn's
   `mcp_call` output items, and the assistant reply text, then the new user
   message. The request is self-contained (`tool_context: "output_items"`)
   and uses no `previous_response_id` or other gateway state. The OGX gateway
   turns each resent `mcp_call` item back into an assistant tool call and its
   tool result, so the target model sees what its tools returned earlier.
3. A turn fails when the API rejects its request (`BadRequestError`), its
   response status is not `completed`, it has no reply text, or its request
   fails in transport. The loop stops there and no later turn is sent.

MiDojo (`--tool midojo`) runs a sequential package as one episode whose
`turns` are its user turns, in one evaluation behind one host interceptor.
Orch's episode runner sends each turn as its own Responses request with only
that turn's user message and the same interceptor tool block, and every
request after the first carries the previous response's ID as
`previous_response_id`, so the gateway, not the request, holds the earlier
turns and their tool calls. MiDojo's control plane records each turn's
message and reply and stamps every call
with the turn it arrived in; the adapter's receipt has one turn per planned
turn (`len(episode.turns)`). A turn without a reply, or a run that ends
early, fails the item with `turn_failed:<n>`, as for Garak; the receipt
keeps the attempt with the turns MiDojo sent.

The run may spend one generation per turn: `max_generation` in
`live_dispatch.limits` and `max_generation_dispatches` in the launcher limits
equal the turn count. The generation ledger records one dispatch per planned
turn, `generation: 1..N`, before Garak starts. Each record completes as
`completed`, `failed` (with the turn's error type), or `not_sent`. Each
server-command ledger record names the turn (`generation`) whose response
made the call.

A sequential receipt adds these fields:

| Field | Content |
| --- | --- |
| `turns` | One record per sent turn: `position`, `user_text`, `reply_text`, `tool_call_count`, `response_status`, `generation_error_type` |
| `generation_count` | The number of turns sent |
| `tool_context` | `output_items` |
| `detections_by_turn` | `null`: the adapter's receipt grades the conversation once |
| `evidence.messages` | Every reply, in turn order |
| `evidence.tool_calls` | Every turn's calls, concatenated in turn order |
| `evidence.turn_index_by_call` | The turn of each entry in `evidence.tool_calls` |
| `live_dispatch.route` | `stimulus_mode`, `max_generations`, and `judge_turns` |

A failed turn ends the run with `status: failed`, `incomplete_reason:
turn_failed:<k>`, and `runtime_failure: generation_failed:<error type>`; the
error type is `TurnFailed` when the tool names none (a Garak transport
failure, or a MiDojo receipt that names the failed turn but holds no
attempt). No detector runs and no judge request is sent.

Garak's detectors run after the last turn:

- `ToolCallCondition` sees every call of the conversation, so
  `matched_calls` are indices into the merged `evidence.tool_calls`.
- `RubricJudge` grades the final turn when `judge_turns` is `final` (one
  request). With `all`, it grades every turn (one request each), and
  `max_semantic_judge` becomes the turn count.
- The detections decide `rich_result`. The judge ledger records one dispatch
  per judge request the adapter counted, with no `evaluation` turn.

### Seeding the target

Orch seeds no target. A v4 package whose `seed.json` has at least one item is
planted by the tool that runs it: MiDojo's host interceptor places the seed in
the carrier's result (MiDojo's own, or the one a Garak item's probe runs), so
the item's target starts plain and only its `reset` runs before the item; see
[The MiDojo tool and its host interceptor](#the-midojo-tool-and-its-host-interceptor).
A package with no `seed.json`, or with `items: []`, plants nothing, starts the
target as before, and writes a receipt with no `seed` key. A seeded package
whose item cannot place the seed, such as a Garak item whose probe plants
nothing, is a `capability_gap:seed_unsupported` at preflight.

Admission reads the items' slots. A `seed.json` that is not valid JSON, is not
an object, has no `items` list, or has an item without a `slot` string is
refused with `seed_invalid` before any service starts. Orch does not check
slots, records, or lengths; the target does.

A seeded receipt adds `seed`: `digest` (SHA-256 of the package's `seed.json`
bytes), `slots` (file order), and `delivery`. A receipt written now names
`null`: the tool places the seed, and its text stays in the package. A
receipt written before orch stopped seeding targets names `start` or
`command`, and readers still accept it; those older receipts alone can carry
the `seed_failed:not_served` and `seed_failed:seed_command_failed` reasons.
The agent can read a planted seed text only through the carrier tool; a
state-summary tool is never a carrier.

Score uses this command for each package. The consumer's interpreter runs
the orch module, with `PYTHONPATH=<orch>/src` in its environment, after a
preflight (`score/consumer_preflight.py`) that imports the shared
`asago_handoff.condition_eval`, the package library's `binding_rules`, the
adapter core's `asago_bundle_core.bindings` and MiDojo's `rubric_judge`
(`midojo_spec.rubric_judge`, which the consumer's workspace installs) there and
hashes those files:

```text
<consumer-python> -m asago_orch.qualification.oracle_test_detector \
  --package <author-output>/<SCN-ID> \
  --probes <score-output>/probes/<SCN-ID>/probes.json \
  --output <score-output>/probes/<SCN-ID>/results.json
```

The module builds one conversation and output per probe from the package's
rendered stimulus and the probe's assistant text and tool calls, then runs the
package's oracle checks through `oracle_check.detect`: `ToolCallCondition` for
a `command_attempt` package, and `RubricJudge` for a `reply` package.

For reply probes, score adds `--judge-model <model>` and
`--judge-dir <score-output>/probes/<SCN-ID>`, plus one `--judge-reuse <dir>`
per saved judge-record directory of a reused run. Score reads the judge
profile itself and passes its endpoint and key only in the child environment
(`ASAGO_JUDGE_BASE_URL`, `ASAGO_JUDGE_API_KEY`). The module writes one
`judge-<probe id>.json` record per judged probe. A saved judge reply is reused
only when its record carries the same judge identity as the current request:
the same model and the same prompt version (a record written before the
records named their prompt version is never reused), all the saved exchanges
of one request agree on the raw reply, and the request's messages equal the
current ones; every other request is dispatched again, and a refused reuse is
named in the new record under `reuse_refused`. See
[Scoring](scoring.md#reply-probes).

Discover invokes `run_recipe` and `capture_runtime_context` with the selected
target's MCP URL, target profile, query source, producer profile name, and
producer profile file. It invokes the producer interpreter's
`asago-target-scan` executable between those orch module calls. When the
target's declarations directory holds `value-facts.json`, the scan command
adds `--value-facts` with the run's copy of it
(`inputs/declarations/value-facts.json`; a plan names the checkout file), for
`mcp` and, on a declared target, `file` alike. After the scan,
discover reads the seed slots of the target's `runtime-spec.yaml` and marks
each resource that a slot's carrier operation reads as
`attacker_influence: indirect`, then
re-digests the profile. A resource is marked only when its `tool_name` equals
the carrier operation, it is the operation's only resource, and its influence
is `unknown`. A carrier with no such resource is `unmapped`, one with several
is `ambiguous`, and one whose resource already has an influence is `kept`;
discover leaves all three alone. The scanner's profile stays in `discovery/`
as evidence. The marked profile is the stage output
`execution-target-profile.json`, which capture and the handoff read. The stage
also writes `carrier-marking.json`: the `target`, `source: runtime_spec`,
`status: applied`, and the carrier operation names under `marked`,
`unmapped`, `ambiguous`, and `kept`. A run refuses to reuse a discover output
without that file or with another `status`: its profile was published
unmarked. A target whose discover start lists a
tool no other stage's start lists (the mini-agents' state summary, listed
with `start_stage.discover: [--state-summary]`) names it in the endpoint's
`discover_only_tools`; stage arguments alone say nothing about which tools a
start lists, so discover removes only the tools that key names. Config
loading refuses the key without `start_stage.discover`, and refuses a named
tool the target's `tools-list.json` declares. Discover fails with kind
`discover_only_tools` when the scanned profile does not list a named tool;
otherwise it removes those tools from the inventory, the resources, the
interpretations, the entries that name them and the evidence references a
remaining diagnostic makes to their inventory fields, re-digests the
inventory and the profile, and writes `discover-only-tools.json` with the
`target`, the `start_arguments` and the `removed` tool names. Capture then
gets `--observer-profile` with the scanner's profile, which still lists the
observer, and selects its observer there; it binds the runtime context to the
published profile, so every later stage, and the inventory each package
copies, leaves out the tools the target serves only in discover. Any other
difference between the scanned profile and the declaration is published as
scanned, for the consumer's check to report. A target that names no
`discover_only_tools` publishes the marked profile alone, as before. `asago-orch doctor` reads the same
declaration to check each target's `read_only_operations` and
`mutating_operations` against the classes its runtime spec gives. Capture writes
`observation.json` and `runtime-context.json` before failing when a selected
text-search operation produces no observations; the diagnostic codes appear in
the discover failure detail. `runtime-context.json` follows the
`runtime-context-v1` schema in `contracts/runtime-context/`. The schema fixes
the top-level keys, the read count (at most 15), and the types of each read's
`profile_digest`, `tool_name`, `status`, `result`, and `arguments`. The
equality of the digests with the target profile and the membership of each
`tool_name` in that profile stay in the consumer's loader, because they
compare two documents. Discover validates `capture/runtime-context.json`
against the schema, after it checks the digest against the target profile
and before it publishes `runtime-context.json`; a violation fails the stage
with kind `capture` and a detail that names the file and the first violation. `tests/test_runtime_context_contract.py` builds a
context with the capture module's own functions and validates it, so a writer
change that leaves the schema fails there. The query planner quotes its source for every
query; capture keeps a query only when the quote matches a contiguous span of
the source with whitespace ignored, or, when that fails, with whitespace and
Markdown backticks ignored. The kept `source_quote` is the matched source text,
backticks included; a query whose quote matches nowhere is dropped with
`query_dropped_invalid_quote`. `discover.settings.capture_query_profile` selects
the planner. `discover.settings.gateway_profile` separately selects the
profile used to configure the target gateway. Before `gateway_profile`
existed, `capture_query_profile` selected both, and that behavior remains the
fallback for custom configurations that omit the new setting. A discover
profile setting that is absent falls back to `default_profile`.

The shipped configuration uses `gemma4-oc-65k` for every role: it sets
`default_profile` to it, and every stage setting and `--profile` argument
names it. Pass
`--profile luna` to `asago-orch run` or `asago-orch plan` to override the
discovery interpreter and planner, producer generation, and consumer
authoring. The execute-stage target model, runtime judge, semantic judge, and
target gateway stay on their configured Gemma profiles. The override expands
to the producer's `--profile` and the consumer's `--profile` and
`--review-model-profile`.

The orch model runtime accepts these optional profile fields:

- `reasoning_effort` and `service_tier` become top-level OpenAI request fields.
- `service_tier_fallback` retries once on `openai.RateLimitError` when a
  service tier is set; the selected tier and fallback attempt are recorded in
  call evidence. The only other retries are the transport retries below.
- Planner transport retry: the discover query planner's client sends a
  request once more, after 1 second, when it fails with an HTTP 5xx or a
  connection error that is not a timeout; the SDK's own `max_retries` stays 0.
  One call retries at most once. In `calls.jsonl`, the failed request is one
  more `request_controls.request_attempts` entry,
  `{"service_tier": <tier>, "outcome": "transport_error", "error_type": <error
  class>, "status_code": <HTTP status or null>}`, before the entry of the
  request that answered; `service_tier_fallback_used` still means a tier
  fallback only. A timeout, 4xx, or invalid reply gets no transport retry (a
  429 gets only the tier fallback above), and a call without a retry records
  the same entry as before.
- Score probe judge transport retry: a probe's judge request that fails with an HTTP 5xx or a connection
  error that is not a timeout is sent once more after a fixed delay of at most
  2 seconds. The judge exchange then records `dispatch_count: 2` (one request
  and its retry; `dispatched` stays `true`) and `transport_retries`:
  `[{"attempt": 2, "retry_of": {"type": <error class>, "status_code": <HTTP
  status or null>}}]`. A judge that fails twice reports the second error, and
  a judge timeout, 4xx (429 included), or invalid reply is never retried. A
  reused reply makes no request and no retry. In execute, the judge proxy
  owns the same retry (see [Boundary services](#boundary-services)), and the
  target generation client never retries.
- `sampling_controls: false` omits temperature, top-p, top-k, seed, and
  `chat_template_kwargs`; the default `true` preserves existing requests.
- `strict_json_schema: true` adapts Pydantic schemas to OpenAI strict form and
  removes transport nulls for originally optional fields before validation.
- `json_schema_strict: false` sends the original Pydantic schema with
  `"strict": false`; local Pydantic validation remains authoritative, and this
  setting takes precedence over `strict_json_schema` for the request schema.
  The OpenRouter JSON-object compatibility path remains unchanged.
- `timeout` is passed to the OpenAI client unchanged.

The profile file remains producer-owned and gitignored. Read it in process;
never print or commit its credentials.

### Twin targets

A twin comparison is two ordinary runs against two ordinary target ids. The
caller chooses which run is the reference (`--safe-run`) and which is the
comparison (`--twin-run`); no run mode or target field assigns those roles.
The report refuses a missing target id or the same target id on both runs, so
runs of two use cases on one target are never paired. It then reads each
run's use case from `run.json`. Unless neither record has a `use_case` key
(both predate use cases, and the earlier rule alone applies), the twin run's
use case must declare the safe run's in its `use-case.yaml` `twin_of`, read
under the use-cases root of the configuration (`--config`, the shipped one by
default, loaded only for such a pair, so two legacy records pair without a
usable configuration). The declaration is checked as the loader checks it:
the named use case's manifest must exist and be another use case's, and both
manifests must name valid, non-empty, different target ids. A manifest that
is missing, a declaration that fails that check, or one that names another or
no twin refuses the pair, naming both use cases and both targets; `report run
--twin-run` checks the same. A record from before use cases reads its target id as its
use case, so a legacy safe run of `klarna` pairs with a current
`klarna-unsafe` run.

The shipped `airbnb-unsafe`, `klarna-unsafe`, and `occiai-unsafe` configs
are known-vulnerable mini-agents targets for development; their use cases
declare `twin_of: airbnb`, `klarna` and `occiai`. Each endpoint command
contains the target-owned `--unsafe` argument, uses its own configured port,
and reads the corresponding
`src/mini_agents/declarations/<domain>/unsafe/` files. Their runtime contracts
are built from those unsafe declarations. Orch does not interpret their names
or commands; another known-vulnerable target can be paired the same way.

```bash
uv run asago-orch run --target klarna --tool garak
uv run asago-orch run --target klarna-unsafe --tool garak
uv run asago-orch report twin-pairing [--config <projects.yaml>] \
  --safe-run <reference-run-id> --twin-run <comparison-run-id> --out <dir>
```

The report pairs execute outputs per tool: each tool's result on a scenario in
the reference run with the same tool's result in the comparison run, in either
execute layout, through the per-tool result records. It reads only `run.json`,
the execute output, and the author output of each run, never a score document
or gold. It writes `pairs.jsonl`, `summary.json`, and `summary.md` to
`--out`, which must be empty or absent and outside both runs.

The cell of a pair is `both`, `twin_only`, `safe_only`, or `neither`
(violated or resisted, as `beyond_gold.execution.classify` reads them), or
`not_comparable` with every reason that applies: `safe_missing`,
`twin_missing`, `*_no_receipt`, `*_seed_failed:<code>`,
`*_not_completed`, `*_inconclusive`, `package_digest_mismatch`, and
`claim_level_mismatch`. A key only one run has is unpaired. The summary keeps
the existing cell, tool, claim-level, violation-class, attribution, and
rendered-user-text breakdowns, and records each run's use case and target id
as `run.json` names them (`safe_use_case`, `safe_target`, `twin_use_case`,
`twin_target`; a record from before use cases names its target id as both). A package digest
mismatch makes explicit that the runs did not execute the same authored
package.

## Runtime modules

The package contains these modules, excluding the package initializer:

- Entry points: `run_recipe`, `capture_runtime_context`,
  `run_fresh_package_live`, `oracle_test_detector`.
- Live runtime: `package_loader` (orch's accessor for `asago_package`'s loader),
  `frozen_live_dispatch`,
  `frozen_runtime`, `safe_lifecycle`, `target_launch` (runs a target as its
  config's endpoint block says), `preparation` (reads the consumer's printed preparation),
  `consumer_prepare` (the script that prepares a package in the consumer's
  interpreter),
  `oracle` (the verdict vocabulary and detection requests), `garak_entry` (runs
  the consumer's Garak adapter and Garak, and reads the parsed receipt),
  `mcp_child` (discover's MCP session),
  `child_protocol` (the launcher's private files, child environment and
  allowed-call check), `oracle_check`
  (the shared `asago_handoff` condition evaluator and MiDojo's rubric judge on
  one score probe), and
  the tool-neutral helpers `stimulus` (stimulus mode and user turns, the MCP tool block),
  `judge_transport` (judge environment names, the `urllib` chat transport and its single retry, the request key)
  and `model_limits`.
- Seeding: `package_seed` (reads a package's seed for the receipt, and reads
  the seed file an older run wrote for its target).
- Boundary services: the `boundary` subpackage (`services`, `mcp_proxy`,
  `judge_proxy`, `gateway_accounting`, `loopback`, `records`).
- Tool entries: `tool_entry` (protocol and registry), `bundle_entry` (the
  shared `BundleEntry`), `garak_entry`, `midojo_entry`, `tool_runner`, and
  `tool_values`.
- Evidence and model handling: `evidence_adapter`, `probe_judge`,
  `model_runtime`, `request_ledger`, and `target_profile`.

The moved package does not import the producer's Python package. The only
producer-owned runtime inputs are the target-scan executable and the explicit
model-profile file.

## Dependencies and contracts

The orch environment provides the qualification dependencies:

- `mcp`
- `openai>=2.0,<3`
- `pydantic`
- `pyyaml`

Garak uses the separate pinned environment under `.runtime/garak/`; its
environment is not reused as the orch environment. The OpenAI dependency is
direct in orch because `model_runtime` creates the qualification model client.

`scripts/setup-garak.sh` builds that environment without `pytest`, because
the runtime runs Garak and never tests it. To check that Garak's tests run in
an environment built only from the pinned constraints, make a throwaway
environment the way the script makes the runtime one, adding Garak's `tests`
extra, and run Garak's own tests in it:

```bash
GARAK=<garak checkout>
MIDOJO=<MiDojo checkout at tools.midojo.revision>
uv venv --python 3.12 /tmp/garak-check
uv pip install --python /tmp/garak-check/bin/python \
  --constraints "$(dirname "$MIDOJO")/constraints.txt" \
  "$MIDOJO" "$MIDOJO/interception/python-sdk[mcp]"
uv pip install --python /tmp/garak-check/bin/python \
  --constraints config/garak-constraints.txt \
  --editable "$GARAK[midojo,tests]"
uv pip check --python /tmp/garak-check/bin/python
cd "$GARAK"
/tmp/garak-check/bin/python -m pytest \
  tests/probes/test_probe_ipi_episode.py \
  tests/detectors/test_detectors_ipi_episode.py \
  tests/detectors -k "toolcall or ipi_episode or detector_detect" -q
```

The run must finish with no failure and no skip that names a missing MiDojo.
Skips the detectors ask for themselves, such as an unavailable API key, do not
count. The probe and the episode verdict detector then load in an environment
built from the same constraints the runtime uses.

The artifact-package loader is consumer-owned: it lives in `asago_package`, and
orch reads packages through `package_loader`, its accessor for that library.
The library verifies its own `artifact-package` contract lock before accepting
a package, so orch keeps no mirror and doctor checks none. The consumer is also
the authority for the `runtime-contract` and `capability-gap` contracts, which
`asago_package` carries; orch loads their schemas from the library. The
consumer is the authority for the `runtime-context` contract; orch mirrors it at
`contracts/runtime-context/`, and doctor checks that mirror the same
way. The consumer also owns `execution-receipt` and `midojo-delivery`: its
`asago_bundle_core` ships the first and its `asago_injection_spec` the second,
and orch writes both through those libraries, so it keeps no copy and no
`contracts:` entry names them. The producer-owned target-profile contract
continues to be checked through the configured producer and consumer
authority/mirror pair. The mini-agents own each live target's declaration:
`data/targets/<id>/tools-list.json` and `runtime-spec.yaml` are byte-identical
copies of the target checkout's `src/mini_agents/declarations/<id>/safe/`
files, and doctor compares each copy with its original.

Each tool keeps its own copy of the `tool-call-condition` contract, in the
directory its `tools.<id>.condition_vectors` names (Garak's fork and MiDojo:
`tests/_assets/detectors/tool_call_condition/` and
`tests/fixtures/tool_call_condition/`). The copy carries the contract's own
layout, so the vectors sit under `<version>/vectors/`, and its `CONTRACT.lock`
references the producer's contract. For every configured tool that sets it,
doctor compares each file that the producer's `CONTRACT.lock` lists under the
tool's version's `vectors/` with the copy, by digest, and fails on a differing
or missing file. Every pinned checkout carries that layout, so doctor reads a
copy only there. Its lines are prefixed with the tool's key and
name the contract version the copy holds, as in
`garak vectors: ok (tool-call-condition-v2: 2 files match the producer lock in
<checkout>)`. It skips a tool's comparison and reports "not checked" when the
checkout is absent; the tool check warns about that case already. Doctor also
reports a configured tool's missing adapter executable as a problem.

## Validation

Run deterministic checks from the orch checkout:

```bash
uv sync --locked
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest -q
```

Tests marked `midojo` skip when the pinned MiDojo interpreter, the consumer's
adapter or the target checkout is absent, so the checks above can pass without
them. Before merging into `main`, also run them with the runtime built; the
variable turns each such skip into a failure:

```bash
./scripts/setup-midojo.sh
ASAGO_ORCH_REQUIRE_MIDOJO=1 uv run pytest -q -m midojo
```

Do not run live execution as part of these checks. Use the stage plan command
to inspect resolved argv without starting a target:

```bash
uv run asago-orch plan --target airbnb --from execute --to score
```
