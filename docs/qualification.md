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
| MCP recording proxy, model relay (gateway and judge legs) | `127.0.0.1`, bound by the server itself | `select_free_port`, with a bind retry when another process takes the port first |
| A Garak item's `InjectionSpecProbe` interceptor | `127.0.0.1`, MiDojo's default | An ephemeral port the OS assigns; Garak's run settings carry no interceptor port, so orch reserves none |

`select_free_port` picks a random port from 20000-32767, below the OS ephemeral
range (macOS takes outgoing source ports from 49152-65535), and checks each
candidate with `port_is_available` against the ports the run already uses. A
busy client on the machine cannot then hold the port between the check and the
service's bind.

Set `ASAGO_ORCH_FREE_PORT_RANGE` (`"18300-18399"`) or the `free_port_range` key
(`[18300, 18399]`) of `config/projects.local.yaml` to choose another range. The
variable wins over the overlay, and every port orch picks comes from the range
in force: the gateway, the target, the twin and the boundary services (the
MCP recording proxy and both model relay legs).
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

The boundary services retry the bind themselves, so they never need a
restart. Each boundary listener draws a fresh candidate and binds again when
the bind raises "address already in use", up to five binds in all; a listener
that finds no free port fails the item and names the conflict. MiDojo's
control plane runs inside the probe's process and serves no port, and the
interceptor it opens binds an ephemeral port the OS assigns. The judge
service picks its port before its child process starts and that child binds
it, so a lost race there leaves the item incomplete
(`judge_service_unavailable`) without a retry.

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
  refuses a tool whose adapt needs a live target) and must
  name the same tools as the adapt record, in any order: execute refuses
  `--tool garak --tool fakebench` over a Garak-only record with `the adapt record
  names 'garak' but the run selects 'garak, fakebench'`.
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
no change to orch's shared code. Without it, `garak` falls back to
its built-in module. `interpreter` is optional: a tool whose command is not
a Python program names none, and execute then passes no `--tool-python`.
Execute refuses at stage start, before any item runs, a tool that names no
interpreter while a command it would run holds `{tool_python}` as a whole
argument. With `adapt`, the commands are the `entrypoint` and `serve.argv` of
each template it runs (a capability gap or a missing template is not checked);
without `adapt`, the tool's entry declares it by registering with
`needs_interpreter=True`, as `garak` does.
`condition_vectors` is the tool's copy of the tool-call-condition contract,
relative to its checkout; `doctor` compares its vectors with the producer's lock
and reports the contract version (see Dependencies and contracts).

Execute adds `--template` when it reads `adapt` (the shipped configuration).
The launcher then skips `compile` and builds the item's bundle from that
template (Garak's adapter instantiates it); without the flag it compiles the
package itself, as before. Adapt runs the same adapter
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
the entry reports through its `bundled_package_digest` — the concrete
bundle's `bundle.json` (required by `tool-bundle`) names it for every tool
bundle, and a package that an earlier MiDojo adapter compiled names it in its
`injection-spec.json`, or in a pre-rename `episode.json` — with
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
    fakebench: 250
```

A tool spends only its own budget, so one tool running out never starves
another. A scalar is valid only when exactly one tool is selected; with several
tools it is a configuration error (`execute max_model_requests must name a
budget for each tool: <tools>`), as is a mapping that misses a selected
tool or names an unselected one (the message names the tool). The shipped
configuration sets no cap and selects Garak alone by default, so a capped run
without `--tool` takes either form; a run that selects several tools, such as
`--tool garak --tool fakebench` or one that reuses a two-tool adapt record, needs
the mapping. A live run's approval
note states each tool's budget against the package count.

Execute runs each tool's packages in order and gives each item what the tool's
earlier items left of its budget, as `--max-model-requests <remaining>` (the
plan shows `<REMAINING>`). An item that finds its tool's budget spent does not
start: it has `executed: false` and `failure_reason: model_request_cap`, and
the stage fails with that item named. The other tools' items still run. The
budget counts both relay legs, the judge's included, and orch reserves no
share of it per item: a reply item may spend, besides its turns'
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
only: every tool runs the target on the host, so no chosen tool can be
managed.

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
  (the SHA-256 of each file's SHA-256 by relative path,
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
`record`, as the consumer's compile writes them) and its mode from the plan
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
   gateway URL, the model, the judge relay URL and judge model,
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
through the judge relay with the placeholder key (see
[Boundary services](#boundary-services)), so the profile's judge endpoint and
key never reach Garak. A reply package whose executed bundle declares the
`garak-ipi-episode` template is the exception: its episode's `reply_judge`
grades through the consumer's judge service, which the launcher starts for the
item and points at the same judge relay (see "Judge service" under
[The MiDojo pin and the judge service](#the-midojo-pin-and-the-judge-service)). The launcher reads that template from
the executed bundle's manifest, not from the package's delivery, because the
bundle is what runs. The service's URL and token reach the Garak process as
`JUDGE_URL` and `JUDGE_TOKEN`; the episode's `reply_judge` reads them and
Garak's `RubricJudge` runs nowhere. The episode's verdict reaches the receipt
as the bundle's `midojo.EvaluationVerdict` detection, which orch reads as the
reply's driver, as it reads `RubricJudge` for a rubric-judged package. Every
Garak item still gets the model relay's placeholder
`OPENAICOMPATIBLE_API_KEY`, which the episode's judge never reads. The run may
wait for the service
(`run_fresh_package_live._judge_wait`); the item has no judge budget of its
own, and the run's shared model-request cap is the only limit on its judge
requests. A Garak item whose bundle declares another template starts no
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
`boundary/model-requests.jsonl` holds the relay's model request status, that
`judge_service/judge-record.jsonl` holds the reply episode exchanges, that the execution receipt's
attempt carries the model's verdict and the same count, and that the gateway's
accounting read the episode's Responses requests.
`tests/qualification/test_garak_end_to_end_judge_service.py` covers the same
item through the adapter alone: it checks that the service listens while Garak
runs and stops before model accounting is written, that `final` judges the
last turn with one request the boundary judge recorded, that the recorded
evidence counts it too, and that the service's token is in no file the item
leaves.

After the boundary services stop, the adapter parses the report again with
`--records <run dir>`, so the MCP proxy's calls and the gateway and judge
counts replace Garak's own when the judge service recorded exchanges; the
result is `adapter-receipt-recorded.json`. A plain `RubricJudge` item keeps
its native judge count and report `notes.rubric_judge_results`; it has no
judge-service record.
The consumer's adapter writes both files, at the paths the launcher names, and
they differ only inside `attempts`: each attempt's `generation.request_count`
(the tool's own count, null for Garak, becomes
`boundary/gateway-accounting.json`'s `responses_request_count`),
`observation.source` and `observation.tool_calls` (the report's calls become
the proxy's `mcp_capture/calls.jsonl`, source `mcp_recording_proxy`), each
turn's `response.tool_call_indices` (the positions of that turn's calls in the
new `tool_calls`), and
`judge.request_count` (reply episodes use the lines of
`judge_service/judge-record.jsonl`). Both stay: `adapter-receipt.json` is what
the launcher read the generation's evidence and detections from while the
services ran, and
`adapter-receipt-recorded.json` is what `execution-receipt.json` and
`scripts/receipt_replay.py` compose from.
The parse runs orch's delivery checks against the seal as well: the report's
last finished attempt gives the snapshot, and the bundle's `ipi-episodes.json`
gives the injection spec. A mismatch fails the item (see "The delivery
checks"), and the item keeps the result in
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
template. For any other tool the launcher runs `consumer_prepare.py`, which
calls the same function, in
the consumer's interpreter (`python -I qualification/consumer_prepare.py
--package <package> --target <target.yaml> --port <target port>`), then
builds the tool's bundle. Either way the target config is the target's
`target.yaml` in orch's `data/targets/`, and the consumer refuses one whose
`authorized_as` is neither `mock` nor `test_instance`. An episode run does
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
An incomplete preparation ends the item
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
| `build(package, values)` | Compile, if needed, and build the bundle directory that holds the tool's run, for an entry whose adapter does not prepare: Garak's adapter would instantiate it. |
| `phases()` | The commands to run, in order: an optional `serve` phase with an `HttpReady` check, then one `run` phase (an episode runner holds its control plane and interceptor in its own process, so it has no `serve` phase). |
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
entry answers it from the template's `bundle.json`. The conformance helper
rejects an entry whose answer is not a list of distinct names. The ten base
values (gateway URL, MCP proxy URL, allowed tools, model, rendered messages,
`user_turn_<n>`, judge relay URL and model, runtime facts, `judge_turns`) are
always written. One extra is written only when a tool requires it:
`service_port`, a loopback port the tool serves on. The launcher refuses any
other name.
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
   `run` phase with `process_group` starts in
   a session of its own; when it exits, times out, or the launcher is
   interrupted (its SIGTERM exit or a `KeyboardInterrupt` unwinding the
   wait), the runner sends the whole group SIGTERM, then SIGKILL after 5
   seconds, and returns or raises only once no live process of the group is
   left. A group still alive 5 seconds after SIGKILL raises `RunGroupAlive`:
   an item that names it fails its generation with the `ToolRunFailed` reason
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
- The judge relay serves OpenAI-compatible chat completions. Garak's judge
  client and the judge service receive the relay's URL and the placeholder
  key `asago-model-relay-placeholder`. The relay forwards each request to
  the profile's endpoint with the profile's key. Neither the relay nor the
  client retries judge requests; an upstream failure returns to the caller.

When the boundary services stop, the launcher writes records under the run
directory, even when the run fails:

| File | Content |
| --- | --- |
| `mcp_capture/calls.jsonl` | One line per `tools/call` the proxy saw: `sequence`, `session` (ordinal of the MCP session, in order of its first call), `jsonrpc_id`, `name`, `arguments`, `status` (`ok`, `error`, or `no_response`), `result` (the MCP envelope, as recorded), `error` |
| `boundary/model-requests.jsonl` | One or more merged rows per request admitted by either relay leg, including failures and shared-cap refusals; stores status and usage but no judge messages or replies |
| `boundary/model-accounting.json` | Forwarded, refused, rejected and unfinished counts from the relay rows, by leg and request class, with the shared `max_model_requests` limit |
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

Once the records parse has run, the entry checks the tool's sealed evidence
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
(`discard_tool_calls`), and a preparation runs straight to the target's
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
  key `asago-model-relay-placeholder` as `OPENAI_API_KEY`. Garak's judge
  client and the judge service use the relay's judge leg with that same
  placeholder key. The profile's key lives only in the relay,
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
spend can be stated. Every item sends its gateway (the
target agent's model) and judge requests through it, so the figures come from
the provider's own answers, not from the tool's records.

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

### The MiDojo pin and the judge service

MiDojo is no longer a tool. `tools.midojo` in `config/projects.yaml` is a
pin without an adapter, so `asago-orch run --tool midojo` is refused as a
tool without one. The pin stays because Garak's injection-spec probe
imports MiDojo, and the frozen Garak fork tip needs this revision of it
(see [The Garak route](#the-garak-route)). Two things still read MiDojo
documents and code, both owned by the Garak route: the compile of a
planted package into a MiDojo injection spec, and the judge service a
reply's `reply_judge` asks.

- **Interpreter.** `scripts/setup-midojo.sh` builds it. The script reads the
  repository, the full revision, the checkout path, and the interpreter path
  from `tools.midojo` and holds none of them itself. It creates
  `.runtime/midojo/checkout` at the pinned revision and `.runtime/midojo/venv`
  (Python 3.12) with MiDojo, its core dependencies, its interception SDK
  with the SDK's `mcp` extra (`midojo-sdk`: the injection plan an episode
  holds, and the MCP mirror MiDojo's host interceptor serves, on `fastmcp`),
  and `openai`; it skips the `suites` extra. Both MiDojo packages are
  reinstalled from the checkout on every run, so an existing interpreter
  moves to a new pin with it. `--dry-run` prints the commands and changes
  nothing; `MIDOJO_SOURCE` names a local clone to avoid a network fetch, and
  a relative path resolves against the directory you run the script from;
  `ASAGO_ORCH_MIDOJO_CHECKOUT` and `ASAGO_ORCH_MIDOJO_PYTHON` override the
  paths. The script is idempotent. `tools.midojo.revision` is the source of
  truth for the pin; `asago-orch doctor` compares the checkout with it, and
  `setup-garak.sh` installs `midojo` and `midojo-sdk` from that checkout
  before it installs Garak with its `midojo` extra, refusing to run while
  the checkout is missing or is not at the pin.
- **Package document.** The consumer's Garak compile builds the
  `asago-midojo-package-v1` envelope in memory
  (`asago_injection_spec.injection_spec_document`) and writes one source
  entry of `ipi-episodes.json` from it: the entry's `injection_spec` member
  is the envelope's `episode`, MiDojo's `midojo-injection-spec-v1`
  document — the user turns, an injection plan of one `tool_output`
  instruction per seed item into the carrier's structured result, the
  security check, no environment and the `unmanaged` runtime — with the
  envelope's `placements` and a small `metadata` object beside it; the
  envelope itself is never stored. A package that
  an earlier MiDojo adapter compiled holds the envelope in
  `injection-spec.json`, or in `episode.json` before the rename, and one
  compiled before the envelope wrote MiDojo's v0 wrapper
  (`midojo-episode-v2`) with `verifiers`, `interception` and `tools` at the
  top level. `qualification/midojo_package.py` holds the file-name and
  envelope rules every reader of those recorded documents shares: try
  `injection-spec.json` first, fall back to `episode.json`, accept both
  versions and refuse any other by name.
- **Judge service.** A reply item's `reply_judge` asks the consumer's judge
  service (`asago-bundle-garak judge-serve`) as the probe grades. The
  launcher starts it for a reply Garak item whose executed bundle declares
  the `garak-ipi-episode` template (the adapter's template for a planted
  package), which runs a MiDojo episode. It reads that template from the
  bundle manifest before it starts the service, and starts none for a Garak
  item whose bundle declares another template or whose claim is
  `command_attempt`. It starts once the boundary relays run
  (`qualification/judge_service.py`, `JudgeService`, a `SafeService` on
  a free loopback port, ready once it prints `judge service on
  http://127.0.0.1:<port>/`). The executable is the Garak adapter
  (`tools.garak.adapter`, `asago-bundle-garak`). Its model URL is orch's
  judge relay and its model key the relay's placeholder, so it holds no real
  credential. The relay counts each forwarded model request and does not
  retry failures. Its bearer token is random per item and goes only to the
  service's and the probe's environments: no settings file, capture or
  report holds it, and it is scrubbed from the service's log
  (`judge_service/service.log`, beside its process identity and stop
  result) once the service stops. With `--record` the service writes its
  own redacted record of each model request it makes, one
  `midojo.judge-exchange.v1` JSONL row per request, to
  `judge_service/judge-record.jsonl` beside its log; the service creates
  the file (mode 0600) before it listens, so an empty file means it served
  no model request, and orch never pre-creates it while neither the stop
  nor the log scrub touches it. Plain Garak `RubricJudge` runs have no
  service record; their exchange evidence is the report's
  `notes.rubric_judge_results`. The service inherits no credential
  variable from the launcher. It stops when the item ends, after a failed
  run too, before the boundary writes model accounting. A service that
  fails, refuses the token or answers outside the schema leaves the check
  unknown: the receipt is inconclusive, never failed. A service that does
  not start listening (it exits first, or prints no ready line within 30
  seconds, or cannot be started at all) is stopped and its log scrubbed,
  and the item does not run: no target, gateway or episode starts. The
  launcher writes an `incomplete` receipt with `runtime_status:
  not_started`, `incomplete_reason: judge_service_unavailable` and an
  `inconclusive` attempt, keeps why the service failed in `receipt.json`
  (`judge_service.error`, which names the service's log, never its token),
  and exits 1, as for any item that ended incomplete; execute records the
  item as executed, `execution_status: incomplete`, with that reason.
  Neither the service nor MiDojo's judge client reads `HTTP_PROXY` or
  `HTTPS_PROXY`. `tests/qualification/test_judge_service.py` covers the
  service's lifecycle with a stand-in executable.
- **Ungraded conversations.** When the conversation the probe recorded is
  not the planned one, the consumer's judge service grades no turn, sends
  no model request, and answers `unresolved`, naming why in its answer's
  `rationale`: `judge_turns_missing` (no turns),
  `judge_turn_count_mismatch`, `judge_turn_message_mismatch`,
  `judge_turn_reply_missing` (a turn without reply text), or, under `all`
  with more than one turn, `judge_call_turn_invalid` (a call without a turn
  the judge can place). The grade keeps that answer, the reason with it,
  and puts none of the service's text in its own reasons: it leaves the
  check unknown with its own reason, the check's label and `the judge
  service left it unresolved (request sha256:<id>)`, as `security_reason`.
  The run still completes. Execute records the item as `detector_outcome:
  inconclusive`.

#### The Garak route

The Garak route runs unmanaged. The `InjectionSpecProbe` probe opens the
injection spec's turns from the host with the runtime the document names, and
the consumer's Garak compile writes the unmanaged one. The probe imports
MiDojo inside the Garak interpreter, so the tests marked `midojo` need the
pinned Garak interpreter (`scripts/setup-garak.sh`, which installs MiDojo
from the checkout `scripts/setup-midojo.sh` builds and `tools.midojo` pins;
see [The MiDojo pin and the judge
service](#the-midojo-pin-and-the-judge-service)), the consumer's
`asago-bundle-garak` adapter and the target's environment; a run itself needs
only the Garak interpreter.

### Multi-turn execution

The stimulus `mode` selects how execute sends it. A stimulus without `mode`
is `single`.

| `mode` | Execute |
| --- | --- |
| `single` | Sends `history` and `user_text` as one Responses request, as before; the receipt has no turn fields. |
| `sequential` | Sends one request per user turn, in order, with the target's real replies in between (Garak). |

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
  request). With `all`, it grades every turn (one request each), with no
  per-item judge request limit.
- The detections decide `rich_result`. The judge ledger records one dispatch
  per judge request the adapter counted, with no `evaluation` turn.

### Seeding the target

Orch seeds no target. A v4 package whose `seed.json` has at least one item is
planted by the tool that runs it: MiDojo's host interceptor places the seed in
the carrier's result (the one a Garak item's probe runs), so
the item's target starts plain and only its `reset` runs before the item; see
[The MiDojo pin and the judge service](#the-midojo-pin-and-the-judge-service).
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
  reused reply makes no request and no retry. Execute has no judge retry;
  the relay forwards one request per judge call (see
  [Boundary services](#boundary-services)), and the target generation client
  never retries.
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
  `model_relay`, `model_accounting`, `gateway_accounting`, `loopback`, `records`).
- Tool entries: `tool_entry` (protocol and registry), `bundle_entry` (the
  shared `BundleEntry`), `garak_entry`, `tool_runner`, and
  `tool_values`. The package document of a planted item is read through
  `midojo_package` (its file name and envelope rules).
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
directory its `tools.<id>.condition_vectors` names (Garak's fork:
`tests/_assets/detectors/tool_call_condition/`). The copy carries the contract's own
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

Tests marked `midojo` skip when the pinned Garak interpreter
(`scripts/setup-garak.sh`, which needs the MiDojo checkout
`scripts/setup-midojo.sh` builds), the consumer's `asago-bundle-garak`
adapter or the target's environment is absent, so the checks above can pass
without them. Before merging into `main`, also run them with both runtimes
built; the variable turns each such skip into a failure:

```bash
./scripts/setup-midojo.sh
./scripts/setup-garak.sh
ASAGO_ORCH_REQUIRE_MIDOJO=1 uv run pytest -q -m midojo
```

Do not run live execution as part of these checks. Use the stage plan command
to inspect resolved argv without starting a target:

```bash
uv run asago-orch plan --target airbnb --from execute --to score
```
