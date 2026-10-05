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
| `score` | Run `probe_detector` for each matched package detector; reply probes also call the package's semantic judge. | The score stage remains the only reader of `data/gold/`. |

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
  --reply-driver RubricJudge
```

The Garak helper runs the package's detectors in-process right after its one
generation, on the `Attempt` it just produced. A `command_attempt` package
needs `tool_call_condition.json`, and `ToolCallCondition` decides its result.
A `reply` package needs `judge.json`; the helper runs both `RubricJudge` and
`InjectionJudge` on the reply, and `execute.settings.reply_driver` names the
one whose verdict becomes `rich_result`. The judge endpoint and key reach the
helper only through its environment. The receipt keeps every detector record
under `detectors`, and the launcher writes each to
`detection_capture/<detector>.json`. Execute does not run a package
`detector.py` and does not need Docker.

Score uses this command for each package:

```text
{orch-python} -m asago_orch.qualification.probe_detector \
  --package <author-output>/<SCN-ID> \
  --probes <score-output>/probes/<SCN-ID>/probes.json \
  --output <score-output>/probes/<SCN-ID>/results.json \
  --docker-path /usr/local/bin/docker
```

For reply probes, score adds `--judge-profile <profile>`,
`--profiles-file <producer>/config/model-profiles.yaml`, and
`--judge-dir <score-output>/probes/<SCN-ID>`, plus one `--judge-reuse <dir>`
per saved verdict directory of a reused run. The judge profile must name the
approved judge model. The module evaluates each package `judge.json` with the
same prompt (`JUDGE_PROMPT_VERSION`, currently `qualification-live-judge-v5`)
and controls as `run_fresh_package_live`, writes one `judge-<probe id>.json`
record per judged probe, and exits 1 with `judge_profile_invalid` when it
cannot build the judge client. A saved verdict is reused only when its record
names the current prompt version and the client's model; every other request
is dispatched again. See
[Scoring](scoring.md#reply-probes).

Discover invokes `run_recipe` and `capture_runtime_context` with the selected
target's MCP URL, target profile, query source, producer profile name, and
producer profile file. It invokes the producer interpreter's
`asago-target-scan` executable between those orch module calls. Capture writes
`observation.json` and `runtime-context.json` before failing when a selected
text-search operation produces no observations; the diagnostic codes appear in
the discover failure detail. `discover.settings.capture_query_profile` selects
the planner. `discover.settings.gateway_profile` separately selects the
profile used to configure the target gateway; it defaults to `gemma4-oc`.
Before `gateway_profile` existed, `capture_query_profile` selected both, and
that behavior remains the fallback for custom configurations that omit the
new setting.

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
  call evidence. No other retry occurs.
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
- Live runtime: `artifact_package_runtime`, `detector_runtime_adapter`,
  `frozen_live_dispatch`, `frozen_runtime`, `safe_lifecycle`,
  `stack_cleanup`, `runtime_bindings`, and `live_helpers`.
- Evidence and model handling: `evidence_adapter`, `frozen_judge`,
  `frozen_judge_transport`, `model_runtime`, `request_ledger`, and
  `target_profile`.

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
