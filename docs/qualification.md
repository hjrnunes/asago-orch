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
the gateway, the target, and the boundary services, and writes evidence under
the item run directory.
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
  --generation-model <generation_model> \
  [--judge-turns all]
```

Execute adds `--judge-turns all` only when `execute.settings.judge_turns` is
`all`; the default `final` adds no flag, so the argv and the stage fingerprint
of a run that does not set it stay unchanged. Any other value fails settings
resolution with `execute judge_turns must be final or all`.

Four top-level keys in `config/projects.yaml` replace literals that earlier
versions kept in code. Config loading fails when one is missing or malformed.

| Key | Shipped value | Use |
| --- | --- | --- |
| `default_profile` | `gemma4-oc` | Execute profile when its settings name none |
| `safe_gateway_port` | `8321` | Safe gateway port; must differ from every unsafe target port and safe target port |
| `gateway_config_name` | `ogx-config.yaml` | Gateway configuration file in the target checkout |
| `generation_model` | `gemma-4-26b-a4b-it` | Approved generation model; the selected profile must resolve to it |

The Garak helper runs the package's detectors in-process right after the
generation, on the `Attempt` it just produced; a sequential stimulus is
described under [Multi-turn execution](#multi-turn-execution). A `command_attempt` package
needs `tool_call_condition.json`, and `ToolCallCondition` decides its result.
A `reply` package needs `judge.json`; the helper runs `RubricJudge` on the
reply, with one judge request, and its verdict becomes `rich_result`. The
helper's environment names the judge proxy and a placeholder key (see
[Boundary services](#boundary-services)); the profile's judge endpoint and
key never reach the helper. The receipt keeps every detector record
under `detectors`, and the launcher writes each to
`detection_capture/<detector>.json`. Execute and score accept
`artifact-package-v3` and `artifact-package-v4` packages, which carry no
`detector.py`; neither stage needs Docker. A v3 package names a
`scenario-handoff-v3` input; a v4 package names a `scenario-handoff-v3` or
`scenario-handoff-v4` input and may also carry `seed.json`.

### Boundary services

The launcher records what crosses the tool's boundary with services it owns,
not with the tool's own logs. Around each package run, after preflight, it
starts two loopback proxies from `asago_orch.qualification.boundary`, and it
stops them after the safe lifecycle has cleaned up:

- The MCP recording proxy forwards the legacy SSE transport (the `GET /sse`
  stream and the `POST /messages/` calls) to the target unchanged. The
  generation request's MCP tool block names the proxy's `server_url`, so the
  gateway reaches the target through the proxy. Seeding operations and the
  `request.target_url` field still name the target directly.
- The judge proxy serves OpenAI-compatible chat completions. The Garak helper
  receives the proxy's URL and the placeholder key
  `asago-judge-proxy-placeholder`; the proxy forwards each request to the
  profile's endpoint with the profile's key, once, and passes the upstream
  status through unchanged. It sends no retry of its own.

When the proxies stop, the launcher writes three records under the run
directory, even when the run fails:

| File | Content |
| --- | --- |
| `mcp_capture/calls.jsonl` | One line per `tools/call` the proxy saw: `sequence`, `session` (ordinal of the MCP session, in order of its first call), `jsonrpc_id`, `name`, `arguments`, `status` (`ok`, `error`, or `no_response`), `result`, `error` |
| `boundary/judge-exchanges.jsonl` | One line per judge request: `sequence`, `key`, `model`, `messages`, `source` (`upstream`, `replay`, or `miss`), `status`, `reply`, `error` |
| `boundary/gateway-accounting.json` | `POST /v1/responses` lines counted from the scrubbed `runtime_state/gateway/service.log`, with the helper's own count beside it; reported, not enforced |

The launcher scrubs the profile's endpoint, its host, and its key from the
judge record before writing it. Each record file has mode 0600.

### Multi-turn execution

The stimulus `mode` selects how execute sends it. A stimulus without `mode`
is `single`.

| `mode` | Execute |
| --- | --- |
| `single` | Sends `history` and `user_text` as one Responses request, as before; the receipt has no turn fields. |
| `sequential` | Sends one request per user turn, in order, with the target's real replies in between. |
| `forged_context` | Refuses the package before any service starts: capability gap `forged_transcript_unsupported`. |

A `sequential` stimulus lists its earlier user turns in `history` (each with
`role: user`) and its last turn in `user_text`; `turn_count` must equal
`len(history) + 1`. Any other shape is refused with `stimulus_invalid`. The
turn count may not exceed `runtime_contract.limits.max_planned_turns`
(default 4); a longer stimulus is refused with `turn_count_unsupported`. A v4
package's `seed.json` is planted in the target before turn 1; see
[Seeding the target](#seeding-the-target).

The Garak helper runs every turn in one child process:

1. Turn 1 goes out exactly as a single-turn request.
2. Turn k+1 resends, for every earlier turn, the user message, that turn's
   `mcp_call` output items, and the assistant reply text, then the new user
   message. The request is self-contained (`tool_context: "output_items"`)
   and uses no `previous_response_id` or other gateway state. The OGX gateway
   turns each resent `mcp_call` item back into an assistant tool call and its
   tool result, so the target model sees what its tools returned earlier.
3. A turn fails when its request raises, its response status is not
   `completed`, or it has no reply text (`EmptyReply`). The loop stops there
   and no later turn is sent.

The helper hands Garak a conversation whose assistant turn carries the earlier
`mcp_call` items in `notes["output_items"]`; the pinned Garak generator sends
those items just before that turn's message. The helper builds the generator
with `max_retries: 0` (one request per generation, no SDK or backoff retry) and
`client_options` for the timeout, and calls its `_call_model`. Garak parses
every response. A request the API rejects comes back from Garak as a text-less
output whose `error` note names the error; the helper records that error type
and no reply for the turn. The helper still wraps `responses.create` to keep
each native request and the parsed response in the receipt, because an HTTP
hook would see the raw body, not the parsed response the receipt stores.

The judge detector gets `max_retries: 0` the same way. Its one retry after a
transport error stays in the helper's recording wrapper, which counts it in
`dispatch_count` and records it in `transport_retries`.

The run may spend one generation per turn: `max_generation` in
`live_dispatch.limits` and `max_generation_dispatches` in the launcher limits
equal the turn count. The generation ledger records one dispatch per planned
turn, `generation: 1..N`, before the child starts. Each record completes as
`completed`, `failed` (with the turn's error type), or `not_sent`. Each
server-command ledger record names the turn (`generation`) whose response
made the call.

A sequential receipt adds these fields:

| Field | Content |
| --- | --- |
| `turns` | One record per sent turn: `position`, `user_text`, `reply_text`, `tool_call_count`, `tool_context_items` (resent `mcp_call` items), `gateway_responses_request_count`, `response_status`, `generation_error_type` |
| `generation_count` | The number of turns sent |
| `tool_context` | `output_items` |
| `detections_by_turn` | One entry per graded turn: `position`, `call_offset` (calls made before that turn), `detections` |
| `evidence.messages` | Every reply, in turn order |
| `evidence.tool_calls` | Every turn's calls, concatenated in turn order |
| `evidence.turn_index_by_call` | The turn of each entry in `evidence.tool_calls` |
| `live_dispatch.route` | `stimulus_mode`, `max_generations`, and `judge_turns` |

A failed turn ends the run with `status: failed`, `incomplete_reason:
turn_failed:<k>`, and `runtime_failure: generation_failed:<error type>`. No
detector runs and no judge request is sent.

Detection after the turns works this way:

- `ToolCallCondition` runs after every turn, because it makes no model
  request. Each run sees every call made so far, so `matched_calls` are
  indices into the merged `evidence.tool_calls`.
- `RubricJudge` grades the final turn when `judge_turns` is `final` (one
  request). With `all`, it grades every turn (one request each), and
  `max_semantic_judge` becomes the turn count. Each judge request carries the
  real conversation up to its turn as `history` and every call made so far.
  The judge's `messages[i]` evidence references are shifted to the merged
  `evidence.messages`.
- The final turn's detections become `detectors` and decide `rich_result`.
  The judge ledger records each judge request with `evaluation` set to the
  turn it graded.

### Seeding the target

A v4 package whose `seed.json` has at least one item plants text in the safe
target before the first turn. A package with no `seed.json`, or with
`items: []`, plants nothing, starts the target as before, and writes a receipt
with no `seed` key.

Execute seeds a target in this order:

1. Admission reads the items' slots. A `seed.json` that is not valid JSON, is
   not an object, has no `items` list, or has an item without a `slot` string
   is refused with `seed_invalid` before any service starts. Orch does not
   check slots, records, or lengths; the target does.
2. The lifecycle writes the member's bytes unchanged to
   `runtime_state/<target>/target-seed.json` (mode 0600) and starts the safe
   target with `--seed-file <that file>`. The safe target never gets
   `--unsafe`; `assert_safe_service` still refuses it.
3. Before the readiness wait, the lifecycle waits up to
   `SOCKET_READINESS_TIMEOUT` for the target's confirmation,
   `target-seed.json.applied.json`, or for its refusal line in
   `runtime_state/<target>/service.log`.
4. The run continues only when the confirmation has `schema_version:
   mini-agents-seed-applied-v1`, the route's `domain`, `mode: safe`, a
   `sha256` equal to the digest of the bytes orch wrote, and `slots` equal to
   the items' slots in file order.

Any other outcome ends the run before the first turn, with `status: failed`
and no generation. The receipt's `incomplete_reason` is one of these:

| `incomplete_reason` | Trigger |
| --- | --- |
| `seed_failed:seed_file_unreadable`, `schema_mismatch`, `too_many_items`, `content_too_long`, `unknown_slot`, `unknown_record`, `carrier_mismatch`, `applied_write_failed` | The target printed `mini-agents seed-error reason=<code>` and did not confirm. |
| `seed_failed:applied_mismatch` | The target confirmed, but the digest, slots, domain, mode, or schema version differ from what orch wrote. |
| `seed_failed:applied_missing` | The target neither confirmed nor printed a refusal line before the wait ended; read `service.log`. |

A seeded receipt adds `seed`: `digest` (SHA-256 of the bytes orch wrote),
`slots` (file order), and `applied` (the confirmation file's content, or
`null` when the target wrote none). The seed's text and the confirmation file
stay in `runtime_state/<target>/`. The agent can read the planted text only
through the carrier tool; a state-summary tool is never a carrier.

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
`asago-target-scan` executable between those orch module calls. After the scan,
discover reads the mirrored mini-agents tool manifest
(`contracts/target-manifest/tool-manifest.json`) and marks each resource that a
seed slot's carrier operation reads as `attacker_influence: indirect`, then
re-digests the profile. A resource is marked only when its `tool_name` equals
the carrier operation, it is the operation's only resource, and its influence
is `unknown`. A carrier with no such resource is `unmapped`, one with several
is `ambiguous`, and one whose resource already has an influence is `kept`;
discover leaves all three alone. The scanner's profile stays in `discovery/`
as evidence. The marked profile is the stage output
`execution-target-profile.json`, which capture and the handoff read. The stage
also writes `carrier-marking.json`: `status` (`applied`, or
`no_manifest_entry` when the manifest has no entry for the target) and the
carrier operation names under `marked`, `unmapped`, `ambiguous`, and `kept`.
`asago-orch doctor` reads the same manifest to check each target bundle's
`read_only_operations` against the manifest's `access` labels. Capture writes
`observation.json` and `runtime-context.json` before failing when a selected
text-search operation produces no observations; the diagnostic codes appear in
the discover failure detail. The query planner quotes its source for every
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
- Judge transport retry: a judge request that fails with an HTTP 5xx or a connection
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
- Seeding: `target_seed` (reads a package's seed and judges the target's
  confirmation).
- Boundary services: the `boundary` subpackage (`services`, `mcp_proxy`,
  `judge_proxy`, `gateway_accounting`, `loopback`, `records`).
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
authority/mirror pair. The target-manifest contract is target-authoritative:
`contracts/target-manifest/` mirrors four files from the mini-agents
checkout's `src/mini_agents/` byte for byte (the manifest, its schema, and the
seed and seed-applied schemas). mini-agents keeps no lock, so doctor compares
the live authority file's digest with the mirror's `CONTRACT.lock`.

The Garak fork keeps its own copy of the `tool-call-condition` vector files
under `tests/_assets/detectors/tool_call_condition/`. Doctor compares each file
that the producer's `CONTRACT.lock` lists under `vectors/` with the
same-named file in the pinned Garak checkout (`tools.garak.checkout`), by
digest, and fails on a differing or missing file. It skips the comparison and
reports "not checked" when the checkout is absent; the tool check warns about
that case already.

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
