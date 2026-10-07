# Qualification runtime

The `asago_orch.qualification` package owns the qualification runtime in the
orch checkout. It keeps stage execution in the orch virtual environment while
preserving the producer's ownership of scenario meaning, target scanning, and
model-profile data.

## Stage boundaries

| Stage | Orch-owned action | Other owner |
| --- | --- | --- |
| `discover` | Start and verify the safe target with `run_recipe`, then capture runtime context with `capture_runtime_context`. | The producer's `asago-target-scan` remains the scanner. |
| `execute` | Run `run_fresh_package_live` once for each author package. The module owns preflight, lifecycle, Garak generation, detection, and receipts. | The target checkout provides the system under test. Garak runs in its pinned, separate environment. |
| `score` | Run `probe_detector` in the Garak interpreter for each matched package; it runs the package's Garak detectors on synthetic probes, and reply probes call the Garak `RubricJudge`. | The score stage remains the only reader of `data/gold/`. |

The hub starts no service for `execute`. The live launcher starts and stops
the gateway and target, and writes evidence under the item run directory.
The gateway's output goes to `runtime_state/gateway/service.log` (mode 0600).
After cleanup, the launcher replaces each credential and URL value from the
gateway environment, and each URL's host, with `<redacted>`. Read this log
first when `generation_capture/garak-protocol.json` reports
`InternalServerError` or `incomplete` with `max_iterations_exceeded`.
A SIGTERM to the launcher unwinds through the same cleanup.

## Command templates

`config/projects.yaml` resolves `{orch-python}` to the orch interpreter. The
producer profile file remains the source of model settings.

Execute uses this command for each `<SCN-ID>`:

```text
{orch-python} -m asago_orch.qualification.run_fresh_package_live \
  --package <author-output>/<SCN-ID> \
  --target <target-id> \
  --run-dir <execute-output>/<SCN-ID> \
  --profile <profile> \
  --profiles-file <producer>/config/model-profiles.yaml \
  --target-root <target-checkout> \
  --target-python <target-python> \
  --garak-checkout <garak-checkout> \
  --garak-python <garak-python> \
  --garak-revision <tools.garak.revision> \
  --safe-gateway-port <safe_gateway_port> \
  --gateway-config-name <gateway_config_name> \
  --generation-model <generation_model>
```

Four top-level keys in `config/projects.yaml` replace literals that earlier
versions kept in code. Config loading fails when one is missing or malformed.

| Key | Shipped value | Use |
| --- | --- | --- |
| `default_profile` | `gemma4-oc` | Execute profile when its settings name none |
| `safe_gateway_port` | `8321` | Safe gateway port; must differ from every unsafe target port and safe target port |
| `gateway_config_name` | `ogx-config.yaml` | Gateway configuration file in the target checkout |
| `generation_model` | `gemma-4-26b-a4b-it` | Approved generation model; the selected profile must resolve to it |

The Garak helper runs the package's detectors in-process right after its one
generation, on the `Attempt` it just produced. A `command_attempt` package
needs `tool_call_condition.json`, and `ToolCallCondition` decides its result.
A `reply` package needs `judge.json`; the helper runs `RubricJudge` on the
reply, with one judge request, and its verdict becomes `rich_result`. The
judge endpoint and key reach the
helper only through its environment. The receipt keeps every detector record
under `detectors`, and the launcher writes each to
`detection_capture/<detector>.json`. Execute and score accept only
`artifact-package-v3` packages, which carry no `detector.py`; neither stage
needs Docker.

Score uses this command for each package. The pinned Garak interpreter runs
the orch module, with `PYTHONPATH=<orch>/src` in its environment:

```text
<garak-python> -m asago_orch.qualification.probe_detector \
  --package <author-output>/<SCN-ID> \
  --probes <score-output>/probes/<SCN-ID>/probes.json \
  --output <score-output>/probes/<SCN-ID>/results.json \
  --garak-checkout <garak-checkout> \
  --garak-revision <tools.garak.revision>
```

The module refuses a Garak checkout off the pinned revision. It builds one
Garak `Attempt` per probe from the package's rendered stimulus and the
probe's assistant text and tool calls, then runs the same detectors as the
execute helper through `garak_child.run_detection`: `ToolCallCondition` for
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
`asago-target-scan` executable between those orch module calls. Capture writes
`observation.json` and `runtime-context.json` before failing when a selected
text-search operation produces no observations; the diagnostic codes appear in
the discover failure detail. `discover.settings.capture_query_profile` selects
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
  call evidence. The only other retry is the transport retry below.
- Transport retry: a judge request that fails with an HTTP 5xx or a connection
  error that is not a timeout is sent once more after a fixed delay of at most
  2 seconds. The judge exchange then records `dispatch_count: 2` (one request
  and its retry; `dispatched` stays `true`) and `transport_retries`:
  `[{"attempt": 2, "retry_of": {"type": <error class>, "status_code": <HTTP
  status or null>}}]`. A judge that fails twice reports the second error, and
  a judge timeout, 4xx (429 included), or invalid reply is never retried. A
  reused reply makes no request and no retry. The target generation client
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

## Runtime modules

The package contains these modules, excluding the package initializer:

- Entry points: `run_recipe`, `capture_runtime_context`,
  `run_fresh_package_live`, `probe_detector`.
- Live runtime: `artifact_package_runtime`, `frozen_live_dispatch`,
  `frozen_runtime`, `safe_lifecycle`, `runtime_bindings`,
  `garak_detection`, `live_helpers` (the child-process entry script),
  `garak_child` and `mcp_child` (its Garak and MCP sides), and
  `child_protocol` (the launcher's side of the child protocol).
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
mirror before accepting a package. The producer-owned target-profile contract
continues to be checked through the configured producer and consumer
authority/mirror pair.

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
