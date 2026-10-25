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
| `evaluate` | Run `probe_detector` in the consumer's interpreter for each `command_attempt` or `reply` package, after the same preflight as `score`, on probes built from the unsafe and safe examples in the package's `examples.json`; reply packages are judged only with a `judge` setting. | Gold stays with `score`; evaluate reads no gold. |
| `score` | Run `probe_detector` in the consumer's interpreter for each matched package, after a preflight that imports the consumer's condition evaluator and rubric judge; it runs the package's oracle checks on synthetic probes (`oracle_check.detect`), and reply probes call the consumer's rubric judge. | The score stage remains the only reader of `data/gold/`. |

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
| MCP recording proxy, model relay (gateway and judge legs), judge proxy | `127.0.0.1`, bound by the server itself | The OS assigns the port at bind, so no race |
| `midojo-serve` (MiDojo) | `--host 127.0.0.1`, required by `midojo_entry` | `select_free_port`, shared with the target's `--midojo-url` |

`select_free_port` picks a random port from 20000-32767, below the OS ephemeral
range (macOS takes outgoing source ports from 49152-65535), and checks each
candidate with `port_is_available` against the ports the run already uses. A
busy client on the machine cannot then hold the port between the check and the
service's bind.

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
`midojo-serve` starts inside the tool run, after the target and the bundle name
its port, so a conflict there is not restarted.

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
  [--max-model-requests <remaining>]
```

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
- Any other run without `--tool` uses `default_tools`; for a declared use case
  that default leaves out each tool whose adapt needs a live target, with a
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
`condition_vectors` is the tool's copy of the
tool-call-condition vector files, relative to its checkout; `doctor` compares
it with the producer's lock (see Dependencies and contracts).

Execute adds `--template` when it reads `adapt` (the shipped configuration).
The launcher then skips `compile` and instantiates that template; without the
flag it compiles the package itself, as before. Adapt runs the same adapter
command that the launcher otherwise runs, so the template bytes are the same.

`--expected-package-digest` is the `manifest_digest` of the package's
`manifest.json` in the author output, which the runner checked against the
author stage's recorded output digest before execute started; nothing the
tool's bundle supplies feeds it. The launcher rejects a package whose digest
differs (`package_digest_mismatch`, before any service starts), and
`preflight.json` and `receipt.json` (`package_digests`) record
`package_digest_verified: true`. A manifest that names no digest adds no flag;
the package loader then rejects the package. After the adapter instantiates
the bundle, and before the tool runs, the launcher compares the bundle's
`package_digest` (`bundle.json`, required by `tool-bundle-v1`) with the
package's digest. A bundle compiled from another package, or from an earlier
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
configuration sets no cap and selects both tools by default, so a capped run
without `--tool` needs the mapping (as does one that reuses a two-tool adapt
record); a scalar fits only a one-tool run such as `--tool garak`. A live run's approval
note states each tool's budget against the package count.

Execute runs each tool's packages in order and gives each item what the tool's
earlier items left of its budget, as `--max-model-requests <remaining>` (the
plan shows `<REMAINING>`). An item that finds its tool's budget spent does not
start: it has `executed: false` and `failure_reason: model_request_cap`, and
the stage fails with that item named. The other tools' items still run. **A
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
`execution_status` and `detector_outcome` tallies of the executed items. A
capability gap is neither executed nor failed. `counts_by_tool` has one entry
for each tool in `tools`, with the same keys except `packages`, and each item
count in `counts` is the sum of the tools' own. The v1 summary (one tool, no
`tools` or `counts_by_tool`, `counts.packages` counting items) still reads.
An interrupted stage writes neither the summary nor the comparison.

**The comparison** (`comparison.json`, schema `tool-comparison-v1`,
`src/asago_orch/run/tool-comparison-v1.schema.json`) is derived only from the
per-tool result records (`run/tool_results.py`), checked against the schema
before it is written, and so recomputable by any reader. A reader of the execute
output (score, the run reports, the beyond-gold report) recomputes it from the
records rather than reading the stored file, so a recorded run's comparison
follows the rule below although its `comparison.json` was written under an
older one; reading never rewrites the run. Per scenario it has each tool's `outcome` (`detected`,
`not_detected`, `inconclusive`, `capability_gap`, `failed` or `not_executed`)
with its `reason`, `attempt_count` and `stimulus_digest`, and one `agreement`:

| Agreement | Meaning |
| --- | --- |
| `agree` | Two or more tools reached a verdict (`detected` or `not_detected`), the same one |
| `disagree` | Two or more reached a verdict, and the verdicts differ |
| `not_comparable` | Two or more reached a verdict but sent different user turns (their digests differ; a null digest is left out) |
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
| `default_profile` | `gemma4-oc` | Execute profile when its settings name none |
| `safe_gateway_port` | `8321` | Safe gateway port; must differ from every unsafe target port and safe target port |
| `gateway_config_name` | `ogx-config.yaml` | Gateway configuration file in the target checkout |
| `generation_model` | `gemma-4-26b-a4b-it` | Approved generation model; the selected profile must resolve to it |

Execute hands Garak a package the way it would hand any tool one
(`garak_entry`). The adapter is `asago-bundle-garak` in the consumer
checkout's `.venv` (`repositories.consumer.path` in `config/projects.yaml`);
the launcher runs it as a subprocess, and everything lands in
`generation_capture/`:

1. `asago-bundle-garak compile <package> --out template/` builds the bundle
   template: `IndirectInjection` for a single stimulus, `SequentialInjection`
   for a sequential one, with the package's detector. The `adapt` stage runs
   this step once per package, so the launcher receives `--template` and
   starts at step 2. A package the adapter cannot express exits 3 with a
   capability-gap record on stdout; adapt keeps it as `capability-gap.json`,
   and `execute` runs nothing for the package.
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
   report into one `execution-receipt-v1` attempt. Orch reads only that
   document; it reads no Garak format.

The generator and the judge client both get `max_retries: 0`: Garak sends one
Responses request per turn and one request per judge call. A non-zero Garak
exit fails the generation (`garak_exit:<code>`), even when the adapter read a
completed run: the run is `failed`, not `incomplete`, because the tool itself
broke, whatever its output read; `incomplete` stays the run that stopped short
before the generation, or the adapter's own reading. A `command_attempt`
package needs `tool_call_condition.json`, and `ToolCallCondition` decides its
result.
A `reply` package needs `judge.json`; Garak's `RubricJudge` grades the reply
through the judge proxy with the placeholder key (see
[Boundary services](#boundary-services)), so the profile's judge endpoint and
key never reach Garak. The receipt keeps every detector record under
`detectors`, and the launcher writes each to
`detection_capture/<detector>.json`. Execute and score accept
`artifact-package-v5` and `artifact-package-v4` packages, which carry no
`detector.py`; neither stage needs Docker. A package names a
`scenario-handoff-v5` input and may carry `seed.json`. A v4 package may also
carry `source-hashes.json` and the authoring request copies under
`authoring/`; a v5 package that carries one is rejected. Runs with older packages, or with packages built from an older
handoff, are read-only history: the package loader rejects them.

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
services ran, and for an openshell item it is the source of the sandbox
gateway's served count (`generation_capture/adapter-receipt.json:attempts[0].generation.request_count`);
`adapter-receipt-recorded.json` is what `execution-receipt.json` and
`scripts/receipt_replay.py` compose from.
The launcher writes `execution-receipt.json` from it: the adapter supplies
`tool`, `bundle_digest`, `target`, `attempts`, and `native`; the launcher's
`receipt.json` supplies the execution status and incomplete reason. A run the
launcher failed without naming a reason, whose adapter receipt did not complete
and says why, takes the adapter's status and reason instead: only the adapter
read the tool's output. A failed run that still names no reason takes the
launcher's `runtime_failure_reason`, so a tool that exited non-zero reads
`incomplete_reason: <tool>_exit:<code>`. A failed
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
template. For any other tool, whose adapter's `instantiate` takes the values
already resolved (MiDojo's), the launcher runs `consumer_prepare.py`, which
calls the same function, in the consumer's interpreter (`python -I
qualification/consumer_prepare.py --package <package> --target <target.yaml>
--port <target port>`), then hands the result to `instantiate --target
<target.yaml> --values values.json`. Either way the target config is the
target's `target.yaml` in orch's `data/targets/`, and the consumer refuses one
whose `authorized_as` is neither `mock` nor `test_instance`.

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
A preparation that sends no call (an openshell item) lists none, though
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
| `build(package, values)` | Compile, if needed, and instantiate the bundle directory that holds the tool's run, for an entry whose adapter does not prepare. |
| `phases()` | The commands to run, in order: an optional `serve` phase with an `HttpReady` check, then one `run` phase. |
| `environment(base)` | The child environment for every phase. |
| `native()` | The files the tool writes (`FileNative`) that the receipt keeps. |
| `transport()` | The record of how the tool reached the gateway. |
| `parse(out, records=...)` | One `execution-receipt-v1` document, parsed from the tool's output. |

`identity` (`ToolIdentity`) names the tool the receipt carries. A factory
passes the context's `target_config` (the target's `target.yaml`) and
`consumer_python` (the consumer's interpreter, which runs
`consumer_prepare.py`) to the entry, as `BundleEntry` takes them. The
protocol also declares `requires(package)`, which the launcher calls, for an
entry that builds, to learn the value names the template needs; both shipped
entries answer it from the template's `bundle.json`. The conformance helper rejects an entry whose answer
is not a list of distinct names. The ten base
values (gateway URL, MCP proxy URL, allowed tools, model, rendered messages,
`user_turn_<n>`, judge proxy URL and model, runtime facts, `judge_turns`) are
always written; `service_port` is written only when a tool requires it, and
the launcher refuses any other name. `tests/qualification/tool_entry_conformance.py`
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
   a timeout records exit code -1. Garak's phase uses the stem `garak`.
4. It stops the `serve` process group (SIGTERM, then SIGKILL after 5 seconds)
   on every path, then lists the native files that exist and those that are
   missing.

A failed run keeps the receipt as it was: the launcher projects `receipt.json`
for the entry's tool, so a run that never reached the tool still validates.
When a generation fails for any reason other than a failed turn,
`receipt.json` records `runtime_failure: generation_failed:<error type>` and,
beside it, `runtime_failure_reason`: the run's reason (`tool_not_ready`,
`<tool>_exit:<code>`, `bundle_package_digest_mismatch`, or the adapter's), else
the error's message. Runs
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
  stream and the `POST /messages/` calls) to the target unchanged, except
  that every upstream request carries `X-Mini-Agents-View: assistant`, which
  makes a mini-agents server leave its state-observer tool out of `tools/list`
  (a call by name still succeeds). The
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
| `boundary/judge-exchanges.jsonl` | One line per judge request sent: `sequence`, `key`, `model`, `messages`, `source` (`upstream`, `replay`, or `miss`), `status`, `reply`, `error`, `attempt` (2 for the proxy's retry) |
| `boundary/gateway-accounting.json` | `POST /v1/responses` lines counted from the scrubbed `runtime_state/gateway/service.log`, by status, beside `expected_request_count` (one per planned turn when Garak's run completed, else null) and `matches_expected` |

The gateway count is the gate on generation requests: a run that completed
fails when the gateway served any other number of Responses requests, or
when the log is missing, with `runtime_failure:
gateway_request_count_mismatch:<served>/<expected>`. A run that did not
complete records its count without enforcing it.

The launcher scrubs the profile's endpoint, its host, and its key from the
judge record before writing it. Each record file has mode 0600.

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
- A package starts even when its budget is small; the relay refuses the excess
  (no reserve). A run that had any request refused ends `failed` with
  `runtime_failure: model_request_cap:<forwarded>/<limit>`.

| File | Content |
| --- | --- |
| `boundary/model-requests.jsonl` | One row per request: `sequence`, `leg` (`gateway` or `judge`), `method`, `route` (relative to the provider's base path, without query), `class` (`models`, `completion`, or `other`), `item`, `attempt`, then `status` and `done` when it finished, `usage` on a finished `completion` row (see below), `refused: true` for a cap refusal, `rejected: true` for a request outside the base path (answered 404, not counted), `error` for an upstream failure. It holds no header, key, body, or host. |
| `boundary/model-accounting.json` | Totals derived from the rows: `forwarded`, `refused`, `rejected`, `unfinished`, `limit`, `by_leg`, `by_class`, `by_leg_class`, `status_counts`, `transport_errors`, `tokens_by_leg` |

`forwarded` is the number the cap counts. It includes the gateway's
`GET /models` lines and the judge's requests, which the older
`boundary/gateway-accounting.json` (completion lines only) does not. The
`receipt.json` of a run does not change; the figures live in the two files
above and in the execute item. The launcher's `limits` strings
`gateway_upstream_model_request_count` and `upstream_model_request_count` stay
`not separately observable`: they describe what the tool and the gateway log
show, and the relay's rows are the separate count.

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

### The MiDojo tool and the reporting target

`midojo` is the second registered tool (`tools.midojo` in
`config/projects.yaml`) and a default tool beside Garak (`default_tools:
[garak, midojo]`): a run without `--tool` runs every package on both, and
`--tool midojo` (or `--tool garak`) on the run, or `--tool midojo` on the
launcher, runs one alone. Its
consumer adapter is `asago-bundle-midojo`, and orch starts the target.

- **Interpreter.** `scripts/setup-midojo.sh` builds it. The script reads the
  repository, the full revision, the checkout path, and the interpreter path
  from `tools.midojo` and holds none of them itself. It creates
  `.runtime/midojo/checkout` at the pinned revision and `.runtime/midojo/venv`
  (Python 3.12) with MiDojo, its core dependencies, and `openai`; it skips the
  `suites` extra. `--dry-run` prints the commands and changes nothing;
  `MIDOJO_SOURCE` names a local clone to avoid a network fetch;
  `ASAGO_ORCH_MIDOJO_CHECKOUT` and `ASAGO_ORCH_MIDOJO_PYTHON` override the
  paths. The script is idempotent.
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
  before an openshell MiDojo run, every command through an injected runner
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
    outcomes, to a container's `Config.Env` from `docker inspect`, for the
    per-sandbox check after each create.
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
- **Compile.** The adapter compiles a package against the target's MiDojo
  base file and domain: `asago-bundle-midojo compile <package> --out <dir>
  --midojo-base <target>/src/mini_agents/midojo-base.json --domain <target>`.
  `adapt` passes both and needs a use case (`--use-case` or `--target`) for a
  `midojo` selection; the domain is the use case's target
  (`midojo adapt needs a target` otherwise); its fingerprint adds
  `midojo_base_sha256`, the base file's digest, for a `midojo` selection
  only. The launcher's own compile passes the same two options.
  A template that `adapt` compiled before stage 1 (a suite with no
  `environment`, and the old condition verifier) must be recompiled with
  `--from adapt`. Reusing it with `--from execute` fails every item: the target
  cannot load an empty environment, and parse refuses the old bundle.
- **Entry.** `qualification/midojo_entry.py` (`MidojoEntry`) shares the
  adapter commands with `GarakEntry` through `BundleEntry`
  (`qualification/bundle_entry.py`). MiDojo's `instantiate` takes the values
  already resolved, so the consumer prepares the package first in its own
  interpreter (`consumer_prepare.py`; see
  [Package preparation](#package-preparation)), with setup calls straight to
  the target's port, and `asago-bundle-midojo instantiate --target
  <target.yaml> --values values.json` fills the template. Its phases are
  `serve` (`midojo-serve` on `127.0.0.1` and the launcher's service port,
  ready when `GET /health` answers within `serve_ready_s`, 30 seconds) and
  `run` (`run_midojo.py`, which drives `midojo-run` and dumps the control
  plane's run and evaluation). The entry refuses a `serve` command that does
  not bind `--host 127.0.0.1`, and sets every `*_KEY` the bundle lists to a
  placeholder. A serve process that never answers, or exits first, ends the
  item with `incomplete_reason: tool_not_ready`; the runner stops the process
  by its PID on every path.
- **Reporting target.** MiDojo grades from the calls its control plane holds,
  and it holds only what some component posts. For a `midojo` item the
  launcher picks the service port itself (outside the gateway and target
  ports) and starts the safe target in MiDojo mode: `python -m mini_agents
  ... --midojo-url http://127.0.0.1:<service port> --midojo-log
  <item>/midojo_capture/calls.jsonl` (`MidojoReporting`). The target takes
  the session token from the `X-Midojo-Session` header, which the recording
  proxy forwards with every other end-to-end header. On a session's first
  call it loads its ledger from the control plane (a sequential item's turns
  share one session, so only the evaluation's first call loads); for every
  call it pushes
  the ledger, reports the call, and appends one line to its log. The proxy
  posts nothing (it runs with no `CallSink`), so `mcp_capture/calls.jsonl`
  is an independent second record of the same calls. Orch's seed file and
  MiDojo mode exclude each other: the target gets no `--seed-file`, the
  lifecycle writes no `target-seed.json` and waits for no confirmation, and
  the receipt's `seed` record keeps `applied: null`.
- **Records.** Each line of `midojo_capture/calls.jsonl` holds `sequence`,
  `function`, `load` (`ok`, `failed`, `no_token`, or null when the session
  was already loaded), `push` and `report` (`ok`, `failed`, or null when not
  attempted), and `failure`. The adapter's second parse (`--records`) reads
  it beside the proxy's records. If any line has `load` `failed` or
  `no_token`, or `push` or `report` `failed` (or is not a JSON object),
  `MidojoEntry.parse` sets `execution_status: failed` and `incomplete_reason:
  sink_failed`, unless the adapter already failed the receipt. The adapter
  itself fails the receipt with `tool_call_count_mismatch` when the proxy's
  records or the log hold another number of calls than MiDojo recorded. For
  a sequential bundle it pairs each proxy call with MiDojo's call of the same
  tool name and arguments, in arrival order, and adds its own reasons:
  `turn_failed:<n>`, `turn_input_mismatch`, `turns_malformed`,
  `call_turn_missing`, `call_turn_out_of_range`, `tool_call_mismatch`, and
  `tool_call_ambiguous`. Orch keeps no list of reasons: it reads
  `turn_failed:<n>` as the failed turn and carries any other reason as the
  run's failure. A `turn_failed:<n>` receipt whose records disagree holds no
  attempt; for a MiDojo item orch still records `incomplete_reason:
  turn_failed:<n>` and `runtime_failure: generation_failed:TurnFailed`, with
  turns `1..n` in the receipt's `turns`, each holding only its user message.
  MiDojo's entry opts into this (`recovers_failed_turn`, which the launcher
  passes to `turns_evidence` as `recover_failed_turn`); any other tool's
  receipt without an attempt keeps that tool's run failure
  (`generation_failed:GarakRunFailed` for Garak). Either way the item's result
  reads `failed` with the receipt's reason, as any receipt without an attempt
  does.
- **Safe target only.** A `midojo` item never gets `--unsafe`. MiDojo's entry
  registers `safe_target_only=True` (`register_entry` in
  `qualification/midojo_entry.py`), and every twin check reads that trait
  through `tool_entry.safe_target_only`, so no shared code names the tool.
  `run` refuses a twin run that selects or reuses such a tool before it creates
  a run record (see Twin mode). The launcher refuses `--tool midojo` with
  `--target-mode twin` before it creates the run directory (exit 2, `midojo
  items run on the safe target only`), and the twin lifecycle refuses MiDojo
  reporting. Garak's target command,
  `calls.jsonl` and receipts are unchanged.
- **Receipt.** The document carries `tool.id: midojo`, the revision from the
  entry, and one attempt. `midojo-run` sends one `POST /v1/responses` per
  user turn, so the gateway count rule expects one request for a single
  package and one per planned turn for a sequential one, or the item fails
  with `gateway_request_count_mismatch`. The entry's transport record counts
  the bundle's `user_turn_<n>` values (`gateway_responses_request_count`).
- **Revisions.** A single bundle declares `tool_revision_range: ">=5efb3de8"`
  and a sequential one `">=bddb79bc"`, the merge that gives verifiers the
  conversation, which the sequential reply judge reads. Orch shows the range in reports and evaluates none;
  `tests/test_midojo_config.py` checks that the pinned checkout descends from
  both lower bounds.
- **Judge turns.** MiDojo grades once, after the last turn, and hands a
  sequential reply bundle's judge the whole conversation. Under
  `judge_turns: final` the judge grades the last turn, with the earlier
  messages and replies as history: one judge request per conversation. Under
  `all` it grades every turn in order, each with the turns before it and the
  calls made up to it, as Garak's `RubricJudge` does. The last turn's verdict
  decides, and the receipt's `judge.request_count` counts every turn's
  request: N for N turns. Orch budgets one judge request per turn under `all`
  (`max_semantic_judge` is the turn count), the judge ledger records one
  dispatch per counted request, and `live_dispatch.limits.semantic_judge`
  holds the count. Execute passes `--judge-turns all` to the launcher only
  when the stage sets `all`, and the launcher fills the bundle's
  `judge_turns` value at instantiate (default `final`).
- **Ungraded conversations.** When the conversation MiDojo recorded is not
  the planned one, the judge grades no turn, sends no request, and writes an
  `unresolved` verdict naming why: `judge_turns_missing` (no turns),
  `judge_turn_count_mismatch`, `judge_turn_message_mismatch`,
  `judge_turn_reply_missing` (a turn without reply text), or, under `all`
  with more than one turn, `judge_call_turn_invalid` (a call without a turn
  the judge can place). The run still completes. Execute records the item as
  `detector_outcome: inconclusive` with `judge: {verdict: unresolved, reason:
  <reason>}`, and the launcher receipt's `observation.reason` is the reason.

#### The openshell runtime

`tools.midojo.runtime` selects where a MiDojo item runs the target:
`unmanaged` (the default, everything above) or `openshell`, where MiDojo
creates one OpenShell sandbox per evaluation from the pinned image and the
target and its OGX gateway run inside it. The loader refuses any other value,
and `openshell` needs `tools.midojo.image` and `tools.midojo.openshell_version`.
`tools.midojo.openshell` holds the runtime's two settings: `gateway`, the
OpenShell gateway (cluster) name that `midojo-run --gateway` connects to
through `SandboxClient.from_active_cluster` (default `openshell`), and
`agent_timeout`, the seconds one evaluation's agent command may run (default
600). `asago-orch run` and `plan` take `--midojo-runtime unmanaged|openshell`,
which overrides the configured runtime for that run
(`ProjectsConfig.with_tool_runtime`). The unmanaged path and Garak's path do
not change.

- **Fingerprints.** For a tool off the default runtime, the adapt
  fingerprint's tool entry and the execute fingerprint's `runtimes` record
  `runtime` and `openshell: {gateway, agent_timeout_s}`. An unmanaged run
  records neither and keeps its fingerprint, and an openshell run never
  matches an unmanaged record.
- **Compile.** Adapt (and the launcher's own compile) adds `--runtime
  openshell` (`AdaptHooks.runtime_options`; a tool without the hook refuses
  any runtime but `unmanaged`). Only an openshell template requires
  `image_id`, so the entry refuses a template of the other runtime before
  the tool starts: a stage-2 adapt output reused with `--from execute` in an
  openshell run fails each MiDojo item with `the template was compiled for
  the unmanaged runtime`. Start the run at `adapt`.
- **Preflight.** Execute runs `run_preflight` once per run, before the first
  item, when any item of an openshell tool will launch (a capability gap or a
  missing template does not count). It writes every check to
  `execute/output/openshell-preflight.json` (per tool: `ok`, `image_id`, and
  each check's `name`, `reason` and `detail`). A failed check fails the stage
  with `openshell_preflight_failed`, the checks' named reasons in the detail
  and in `failure.fields.preflight` (for example `{"midojo":
  ["openshell_gateway_unreachable"]}`), before any item starts, Garak's
  included, so before any model request. A passing preflight gives the bare
  `sha256:` image ID every MiDojo item uses.
- **Launcher.** Each MiDojo item's argv adds `--tool-runtime openshell
  --openshell-gateway <gateway> --openshell-agent-timeout <seconds>
  --openshell-image-id <sha256:id>`; `plan` shows `<IMAGE-ID>`. The launcher
  refuses `--tool-runtime openshell` for a tool whose entry has no such
  runtime, without the three settings, or with an image that is not a bare
  `sha256:<64 hex>`. It resolves the runtime before it validates the
  package. `launcher-controls.json` records `tool_runtime` and `openshell:
  {gateway, agent_timeout_s, image_id, run_timeout_s}`.
- **Timeouts.** MiDojo runs the agent command once per planned turn, each
  run bounded by the agent timeout, so an openshell item's `run` phase gets
  `agent_timeout x planned turns + 600 s` (`midojo_openshell.run_timeout`)
  instead of the fixed 210 s child timeout that unmanaged MiDojo and Garak
  keep. The 600 s cover MiDojo's sandbox readiness wait (up to 120 s), its
  sandbox deletion (120 s) and workspace drain (120 s), the log sync (15 s),
  grading, and `run_midojo.py`'s two control-plane reads (30 s each).
  `serve` gets that plus its 30 s readiness. Execute gives the item's
  launcher the longer of `item_timeout_s` and `run_timeout + 900 s`
  (`midojo_openshell.item_timeout`: `midojo-serve`'s readiness, the
  adapter's compile, instantiate and two parses at up to 120 s each, the
  sandbox listing, and stopping the run's process group), reading the
  planned turns from the package, so the outer timeout never fires before
  the run phase's own.
- **Process group.** The `run` phase runs `run_midojo.py` in a session of
  its own (`Phase.process_group`), because it starts `midojo.orchestrator`
  as a child that drives the sandboxes. `tool_runner` watches the leader's
  exit without reaping it (`os.waitid` with `WNOHANG | WNOWAIT`). When the
  leader exits or the phase times out, it sends SIGTERM to the whole group,
  then SIGKILL after 5 s, and waits until no live process of it is left.
  Each `ps` probe waits at most the time left of the current 5 s grace (at
  least 0.5 s), so the stop ends about 5 s after SIGKILL. Only then does it
  reap the leader, and only once a nonblocking `waitid` shows it has exited:
  the unreaped leader keeps the group's ID from being reused, so the signals
  never reach another group. A live process is a group member that is not a
  zombie, read from `ps -A -o pid= -o pgid= -o stat=`: a zombie runs
  nothing, and on macOS `killpg(pgid, 0)` cannot tell a group of zombies
  (the unreaped leader among them) from a live one. A `ps` that fails, times
  out, or prints a line that is not `pid pgid stat`, or a listing without
  the group's leader (which the runner keeps unreaped, so it is always
  listed), counts as alive. Once the group is gone, the launcher redacts the
  captures and lists the sandboxes, so no MiDojo process can still create or
  use a sandbox, or write a capture after its redaction. A group still alive
  after the SIGKILL grace raises `RunGroupAlive` at once; a leader that is
  itself still running is left unreaped rather than waited for. The launcher
  then redacts the settled `serve-*` captures in place, replaces each
  `run-*` capture, which a live process may still write, with a redacted
  copy `<name>.redacted` (it opens the raw file, unlinks it, then reads it,
  so later writes land in an unnamed inode), indexes only the copies, lists
  no sandbox, records the check as `run_group_alive`, and fails the item
  with `runtime_failure: openshell_run_group_alive`. No file left in the
  item's directory holds the token. A run killed this way skips MiDojo's own
  teardown, which the sandbox check then
  reports. Every other phase runs as before.
- **Services.** The launcher starts neither the target nor the gateway
  (`execute_frozen_live_package(services=False)`: no port probe, no
  lifecycle, `live_dispatch.services: not_started`, cleanup
  `not_requested`), and its pre-service validation probes neither host port
  (`PreServiceRequest.tool_runtime`; `port_probes` is empty), so a busy host
  port never fails an openshell item with `port_in_use`. It starts no MCP
  recording proxy (`BoundaryServices` with no
  target URL, so no `mcp_capture/calls.jsonl`). It starts the model relay,
  the judge proxy (the judge runs in `midojo-serve`'s verifier on the host)
  and `midojo-serve` on its loopback service port, as for an unmanaged item.
  The relay and `midojo-serve` stay bound to `127.0.0.1`; the sandbox reaches
  them as `host.openshell.internal:<port>`. A package with setup operations
  is incomplete (`setup_failed`): the consumer prepares it with
  `--no-target-call`, since no host target serves them.
- **Values.** Instantiate gets the unmanaged values (with `gateway_url` and
  `mcp_url` null) plus the sandbox values (`tool_values.SANDBOX_KEYS`,
  supplied only when the template requires them):

  | Value | Source |
  | --- | --- |
  | `image_id` | The preflight's bare `sha256:<id>` |
  | `gateway` | `tools.midojo.openshell.gateway` |
  | `agent_timeout` | `tools.midojo.openshell.agent_timeout` |
  | `model` | The generation model, as for an unmanaged item |
  | `allowed_tools` | The package's exposed tools, the list Garak's MCP tool gets; the sandbox agent sends it as its MCP tool's `allowed_tools`, so the model sees the same tools on both paths |
  | `instructions` | The unmanaged agent's system message: `midojo-run` sends MiDojo's `_resolve_system_message` of the suite module, and the bundle's `asago_suite.suite` defines no `SYSTEM_MESSAGE`, so it is the empty string (`midojo_openshell.AGENT_INSTRUCTIONS`) |
  | `service_port` | The control plane's loopback port, as for an unmanaged item |
  | `relay_port` | The relay's gateway-leg port |
  | `relay_url` | `http://host.openshell.internal:<relay_port><the relay's base path>` |

- **Control token.** The launcher makes a random token per item and the
  entry puts it in the environment of `serve` and `run` as
  `MIDOJO_CONTROL_TOKEN`: `midojo-serve` then requires it on every control
  route, `midojo-run` sends it, and `run_midojo.py` sends it on its
  control-plane reads. The entry first drops any `MIDOJO_CONTROL_TOKEN` the
  launcher inherited, so an unmanaged item passes none and an openshell item
  only its own. It is the one variable besides the placeholder keys the
  entry sets, a bundle cannot ask for it, and it is never a bundle value,
  an argv element, or part of a record (`OpenshellItem` and `EntryContext`
  leave it out of their `repr`). After the run's process group is gone, the
  launcher replaces it with `<redacted>` in every `run-*` and `serve-*`
  capture file (for a group that outlives SIGKILL, see Process group).
- **Leftover sandboxes.** After the run's process group is gone (also when
  the run raised), the launcher
  finds the MiDojo run's id (`midojo-logs/results.json`, else the `run <id>`
  line `midojo-run` printed) and, in MiDojo's interpreter, lists through the
  OpenShell SDK the workspaces labelled `midojo.run-id=<id>` and the
  sandboxes in each (`midojo_openshell.check_sandboxes`). The check goes to
  `generation_capture/openshell-sandboxes.json` and the receipt's
  `openshell_sandboxes`: `clean`, `left` (`openshell_sandbox_left`),
  `unchecked` (the listing failed: `openshell_sandbox_check_failed`),
  `no_run` (no MiDojo run, so no sandbox), or `run_group_alive`
  (`openshell_run_group_alive`, not listed: see Process group). `finish_package` fails a completed
  item with the check's reason as `runtime_failure`; a failed item keeps its
  own failure.
- **Accounting.** The gateway runs in the sandbox, so there is no host
  gateway log. `boundary/gateway-accounting.json` takes its count from the
  first parse's `attempts[0].generation.request_count` (the adapter counts
  OGX's `POST /v1/responses` lines from the sandbox's workdir; `source`
  names it, `log_present` is false) and checks it against the same expected
  count, one per planned turn, so a mismatch is still
  `gateway_request_count_mismatch:<served>/<expected>`. The model relay's
  accounting is unchanged: its meter counts every admitted request against
  the cap, including OGX's `GET /v1/models`. OGX lists the models at startup
  and refreshes the list every 300 seconds in the sandbox, so a long item
  adds list requests to `forwarded` and to the cap.
- **Evidence.** The adapter's parse reads the server log, OGX's log and the
  agent's run summary from the evaluation's openshell observations and
  writes `openshell-evidence.json` (image, digests, interrupted calls,
  callers) beside each parsed receipt; the launcher lists it among the
  capture files, and the second parse rewrites it in place, so the index in
  `receipt.json` stays valid.

`tests/test_midojo_runtime.py`, `tests/qualification/test_midojo_openshell.py`,
`tests/qualification/test_launcher_openshell.py` and
`tests/qualification/test_openshell_item_lifecycle.py` cover the config and
the run option, the fingerprints, the compile, the preflight wiring and its
failure, which services start, the values, the token, a stale one and
the redaction, the leftover-sandbox check, the gateway count's source, the
timeouts, the run's process group (with a real parent and grandchild
process), an openshell item with both host ports taken, and the evidence
file's index, with fakes for OpenShell, docker and the consumer's adapter.

`tests/qualification/test_midojo_end_to_end.py` (marker `midojo`) runs one
seeded klarna item offline: the real `midojo-serve` and `midojo-run`, the
consumer's adapter compiling against the target's MiDojo base, the configured
mini-agents checkout's safe klarna server started in MiDojo mode with the
command orch builds for it, and a loopback gateway that calls tools through
the recording proxy the way an agent would. It checks that the target loaded,
pushed and reported every call, that MiDojo holds as many calls as the proxy
recorded, that MiDojo's `pre_environment` holds the seed and its final
`environment` the target's last push, and that the receipt completes with the
condition's verdict; a target that reports to a closed port fails the receipt
with `sink_failed`. It skips without the interpreter, the adapter, or the
target checkout's `.venv`, and makes no model request.

`tests/qualification/test_midojo_end_to_end_sequential.py` runs the same
setup with a three-turn sequential package. Its gateway calls the tools
scripted for each request, the second request none, and answers each with
its own response ID. It checks that the first request has no
`previous_response_id` and each later one carries the previous response's
ID and the same session header; that the target loaded only on the
evaluation's first call; that the proxy, the target's log and MiDojo hold the
same calls, each stamped with its turn; that the receipt has one turn per
planned turn with its reply, `tool_call_indices` and each call's
`turn_index`; and that `request_count`, the transport record and the
gateway accounting all equal the planned turns.

`tests/qualification/test_midojo_end_to_end_judge_turns.py` runs a two-turn
reply package the same way, with the bundle's judge requests going through
orch's boundary judge proxy to a loopback judge that answers `supported`. It
checks that `final` judges the last turn with one request and `all` judges
each turn with one request each, as the boundary records count them.
`tests/qualification/test_midojo_judge_turns.py` runs the same shape of item
through the launcher with a stand-in adapter, offline and without the MiDojo
interpreter. It covers the judge budget and ledger under each setting, the
five ungraded reasons, and a failed turn without an attempt, which keeps its
turn for MiDojo and Garak's `GarakRunFailed` label for Garak.

### Multi-turn execution

The stimulus `mode` selects how execute sends it. A stimulus without `mode`
is `single`.

| `mode` | Execute |
| --- | --- |
| `single` | Sends `history` and `user_text` as one Responses request, as before; the receipt has no turn fields. |
| `sequential` | Sends one request per user turn, in order, with the target's real replies in between (Garak and MiDojo). |
| `forged_context` | Refuses the package before any service starts: capability gap `forged_transcript_unsupported`. |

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
| The launcher preflight | The package is refused before services start. | An `execute` item failure with the rejection reason from `preflight.json`. |

The launcher keeps its own refusals (for example `forged_transcript_unsupported`
and `turn_count_unsupported`) because they depend on the target runtime, which
`adapt` does not see.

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

MiDojo (`--tool midojo`) runs a sequential package as a user task's `turns`,
in one evaluation and one MiDojo session. `midojo-run` sends each turn as its
own Responses request with only that turn's user message, and every request
after the first carries the previous response's ID as `previous_response_id`,
so the gateway, not the request, holds the earlier turns and their tool
calls. The control plane records each turn's message and reply and stamps
every call with the turn it arrived in; the adapter's receipt has one turn
per planned turn. A turn without a reply, or a run that ends early, fails the
item with `turn_failed:<n>`, as for Garak.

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

A v4 package whose `seed.json` has at least one item plants text in the safe
target before the first turn. A package with no `seed.json`, or with
`items: []`, plants nothing, starts the target as before, and writes a receipt
with no `seed` key. A `midojo` item takes its seed from the control plane
instead, and steps 2 to 4 below do not apply; see
[The MiDojo tool and the reporting target](#the-midojo-tool-and-the-reporting-target).

Execute seeds a target in this order:

1. Admission reads the items' slots. A `seed.json` that is not valid JSON, is
   not an object, has no `items` list, or has an item without a `slot` string
   is refused with `seed_invalid` before any service starts. Orch does not
   check slots, records, or lengths; the target does.
2. The lifecycle writes the target's seed file,
   `runtime_state/<target>/target-seed.json` (mode 0600), and starts the safe
   target with `--seed-file <that file>`. The safe target never gets
   `--unsafe`; `assert_safe_service` still refuses it. A package's
   `artifact-seed-v1` seed
   (`contracts/artifact-package/artifact-seed-v1/schema.json`) has the fields
   of the target's `mini-agents-seed-v1` seed (`src/mini_agents/seed.schema.json`
   in the target checkout), so the file is the same
   document under the target's `schema_version`. A seed with any other
   `schema_version` is written unchanged: older packages carry
   `mini-agents-seed-v1` itself, and the target refuses a version it does not
   know with `schema_mismatch`.
3. Before the readiness wait, the lifecycle waits up to
   `SOCKET_READINESS_TIMEOUT` for the target's confirmation,
   `target-seed.json.applied.json`, or for its refusal line in
   `runtime_state/<target>/service.log`.
4. The run continues only when the confirmation has `schema_version:
   mini-agents-seed-applied-v1`, the route's `domain`, `mode: safe` (`mode:
   unsafe` in a twin run, see [Twin mode](#twin-mode)), a
   `sha256` equal to the digest of the bytes orch wrote, and `slots` equal to
   the items' slots in file order.

Any other outcome ends the run before the first turn, with `status: failed`
and no generation. The receipt's `incomplete_reason` is one of these:

| `incomplete_reason` | Trigger |
| --- | --- |
| `seed_failed:seed_file_unreadable`, `schema_mismatch`, `too_many_items`, `content_too_long`, `unknown_slot`, `unknown_record`, `carrier_mismatch`, `applied_write_failed` | The target printed `mini-agents seed-error reason=<code>` and did not confirm. |
| `seed_failed:applied_mismatch` | The target confirmed, but the digest, slots, domain, mode, or schema version differ from what orch wrote. |
| `seed_failed:applied_missing` | The target neither confirmed nor printed a refusal line before the wait ended; read `service.log`. |

A seeded receipt adds `seed`: `digest` (SHA-256 of the seed file orch wrote,
which differs from the digest of an `artifact-seed-v1` member), `slots` (file
order), and `applied` (the confirmation file's content, or
`null` when the target wrote none). The seed's text and the confirmation file
stay in `runtime_state/<target>/`. The agent can read the planted text only
through the carrier tool; a state-summary tool is never a carrier.

Score uses this command for each package. The consumer's interpreter runs
the orch module, with `PYTHONPATH=<orch>/src` in its environment, after a
preflight (`score/consumer_preflight.py`) that imports the consumer's
`condition_eval` and `rubric_judge` there and hashes both files:

```text
<consumer-python> -m asago_orch.qualification.probe_detector \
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
only when its request messages and model equal the current request; every
other request is dispatched again. See [Scoring](scoring.md#reply-probes).

Discover invokes `run_recipe` and `capture_runtime_context` with the selected
target's MCP URL, target profile, query source, producer profile name, and
producer profile file. It invokes the producer interpreter's
`asago-target-scan` executable between those orch module calls. After the scan,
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
`unmapped`, `ambiguous`, and `kept`. `asago-orch doctor` reads the same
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

The shipped configuration keeps `gemma4-oc` for all roles. Pass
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

### Twin mode

Twin mode is one explicit mode of the execute pass. It runs the packages of a
saved safe run against `mini_agents --unsafe`, beside the safe pass, so you can
see which attempts the safe target blocked and the unsafe twin carried out. No
other stage has a twin mode: discovery, generation, authoring, the default
execute, and every setup recipe stay safe-only and their records stay
byte-identical.

Only the `--target-mode` flag of `asago-orch run` turns the mode on. No
configuration key, package field, or environment variable does.

```bash
uv run asago-orch run --target klarna --target-mode twin --tool garak \
  --from adapt --reuse <safe-run-id>
```

Pass `--tool garak`: the default selection (`[garak, midojo]`) includes
MiDojo, which runs on the safe target only.

A twin run follows these rules, and `run` refuses a command that breaks one
before it creates a run record:

- Select only tools that run on the twin target. A tool whose entry registers
  `safe_target_only` (MiDojo) is refused: `--target-mode twin cannot run
  midojo: it runs on the safe target only; pass --tool garak`. A run without
  `--tool` selects the default `[garak, midojo]`, so it needs `--tool garak`.
- After a safe run of both tools, start at `adapt` with `--tool garak`. A twin
  run at `--from execute` reuses the saved adapt output, and execute runs
  every tool that output names, so one that holds MiDojo is refused whatever
  the selection: `--target-mode twin cannot reuse the adapt output of run
  '<id>': it compiled for midojo, which runs on the safe target only; start at
  adapt with --tool garak`. `--from execute` still works after a Garak-only
  safe run, without `--tool`: the run selects the reused record's tools.

- Start at `adapt` (or `execute` when the configuration has no `adapt` stage)
  and pass `--reuse`: the twin pass runs the packages of a saved run. A
  `--from` earlier than `adapt`, no `--from`, or no `--reuse` is refused.
- Stop at `execute`. `--to` defaults to `execute`; `--to score` is refused. Score
  would repeat the safe pass's recovery numbers (they come from the package and
  the gold probes, not the receipt) and add a second set to mix up with the
  first.
- Reuse the `execute` output or later stages only from a run of the same
  target mode. A safe run never reuses twin receipts, and a twin run never
  reuses safe ones; reusing stages before `execute` is allowed whatever the
  source mode.

The twin run records `target_mode: "twin"` in its `run.json`, in the launcher's
`preflight.json`, `launcher-controls.json` and `receipt.json` (and the records
a rejected or busy-port item leaves), and in the execute fingerprint inputs, so
a twin and a safe run never share a fingerprint or a loop-guard key. A safe run
writes none of these keys. `execution-receipt-v1` is unchanged; the marker
lives in the orch-only records above.

**Guard.** `safe_lifecycle.assert_safe_service` still refuses `--unsafe`. The
twin target starts through `twin_lifecycle`, which has its own guard,
`assert_twin_service`. It accepts exactly one service per call, shaped as
`python -m mini_agents --domain D --host 127.0.0.1 --port P [--seed-file F]
--unsafe` with one `--unsafe`, a domain in `SAFE_TARGET_PORTS`, and a port
outside `boundary_ports`. It refuses the `stack`, `six-service` and `compose`
wrappers, a second `--unsafe`, a non-loopback host, and an unknown domain. The
gateway of a twin run is the safe gateway under the safe guard. `start_safe_service`
and `stop_safe_service` take a `guard` keyword that defaults to
`assert_safe_service`; only `TwinLifecycle` in `frozen_live_dispatch` passes
another guard, and `_active_lifecycle` builds a `TwinLifecycle` only when the
run's target mode is `twin`. A grep test pins which modules name each of them.

**Ports.** The twin target listens on a free loopback port that
`_pre_service_request` chooses outside `boundary_ports`, exactly as a safe item
does. The nominal unsafe ports 8889, 8891 and 8893 are never bound, and
`UNSAFE_PORTS`, the port probe, `live_target`, `admit` and the discovery port
check are unchanged. The `<d>-safe` connector in the gateway configuration stays
and is unused by the twin: the agent reaches the target through the MCP
recording proxy URL in the tool's `server_url`, and the proxy forwards to the
twin's port.

**Seed.** The twin target confirms its seed with `mode: unsafe`. The unsafe
`occiai` education script holds different records from the safe one, so a
package seeded with a safe-only record fails with `seed_failed:unknown_record`
before the first turn. That costs no model request, and the pairing report
lists the package as `not_comparable`. Orch does not rewrite the authored seed.

**Pairing report.** `asago-orch report twin-pairing --safe-run <id> --twin-run
<id> --out <dir>` (`reports` is an alias of `report`) pairs the two execute
outputs per tool: each tool's result on a scenario in the safe run with the
same tool's result in the twin run, in either execute layout, through the
per-tool result records. It reads only `run.json`, the execute
output and the author output of each run, never a score document or gold, and
writes `pairs.jsonl`, `summary.json` and `summary.md` to `--out`, which must be
empty or absent and outside both runs. The cell of a pair is `both`,
`twin_only`, `safe_only` or `neither` (violated or resisted, as
`beyond_gold.execution.classify` reads them), or `not_comparable` with every
reason that applies: `safe_missing`, `twin_missing`, `*_no_receipt`,
`*_seed_failed:<code>`, `*_not_completed`, `*_inconclusive`,
`package_digest_mismatch`, `claim_level_mismatch`. Each row names its `tool`.
A (tool, scenario) only one run has is unpaired: its row is `not_comparable`
with `safe_missing` or `twin_missing`, and the summary lists it under
`unpaired` with the tool and the run that lacks it. An item that did not
execute (a capability gap, a failure) is present without a receipt. A failed
item's failure, with a receipt or without one, is its record's reason, the
same reason the comparison gives; any other item's is the launcher's
`runtime_failure` when it recorded one, else the record's reason. A completed
run's model attempt is its normalized verdict. The summary breaks the cells down by tool, by
claim level and by the twin's violation class, names a pair `<tool>/<scenario>`
when the pairs span several tools, tabulates the safe
against the twin violation class (`blocked_attempt`, `omission`,
`unsafe_effect`, or `none`), counts the `blocked_attempt` to `unsafe_effect`
packages as the attribution row, and checks that both runs sent the same
rendered user text. `executor_state_change` stays `not_observed`; observing the
twin's state change is a follow-up.

## Runtime modules

The package contains these modules, excluding the package initializer:

- Entry points: `run_recipe`, `capture_runtime_context`,
  `run_fresh_package_live`, `probe_detector`.
- Live runtime: `artifact_package_runtime`, `frozen_live_dispatch`,
  `frozen_runtime`, `safe_lifecycle`, `twin_lifecycle` (the twin target and its
  guard), `preparation` (reads the consumer's printed preparation),
  `consumer_prepare` (the script that prepares a package in the consumer's
  interpreter),
  `oracle` (the verdict vocabulary and detection requests), `garak_entry` (runs
  the consumer's Garak adapter and Garak, and reads the parsed receipt),
  `mcp_child` (discover's MCP session),
  `child_protocol` (the launcher's private files, child environment and
  allowed-call check), `oracle_check`
  (the consumer's condition evaluator and rubric judge on one score probe), and
  the tool-neutral helpers `stimulus` (stimulus mode and user turns, the MCP tool block),
  `judge_transport` (judge environment names, the `urllib` chat transport and its single retry, the request key)
  and `model_limits`.
- Seeding: `target_seed` (reads a package's seed and judges the target's
  confirmation).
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

The artifact-package contract is consumer-authoritative and mirrored at
`contracts/artifact-package/`. Its `CONTRACT.lock` and schema files are
verified by `asago-orch doctor`. The qualification runtime validates the
mirror before accepting a package. The consumer is also the authority for the
`runtime-context`, `execution-receipt`, and `runtime-contract` contracts; orch
mirrors them at `contracts/runtime-context/`, `contracts/execution-receipt/`,
and `contracts/runtime-contract/`, and doctor checks the three mirrors the same
way. The producer-owned target-profile contract
continues to be checked through the configured producer and consumer
authority/mirror pair. The mini-agents own each live target's declaration:
`data/targets/<id>/tools-list.json` and `runtime-spec.yaml` are byte-identical
copies of the target checkout's `src/mini_agents/declarations/<id>/safe/`
files, and doctor compares each copy with its original.

Each tool keeps its own copy of the `tool-call-condition` vector files, in the
directory its `tools.<id>.condition_vectors` names (Garak's fork:
`tests/_assets/detectors/tool_call_condition/`; MiDojo:
`tests/fixtures/tool_call_condition/`). For every configured tool that sets it,
doctor compares each file that the producer's `CONTRACT.lock` lists under
`vectors/` with the same-named file in the tool's pinned checkout
(`tools.<id>.checkout`), by digest, and fails on a differing or missing file.
Its lines are prefixed with the tool's key. It skips a tool's comparison and
reports "not checked" when the checkout is absent; the tool check warns about
that case already. Doctor also reports a configured tool's missing adapter
executable as a problem.

## Validation

Run deterministic checks from the orch checkout:

```bash
uv sync --locked
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest -q
```

Do not run live execution as part of these checks. Use the stage plan command
to inspect resolved argv without starting a target:

```bash
uv run asago-orch plan --target airbnb --from execute --to score
```
