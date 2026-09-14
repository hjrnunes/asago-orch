# Campaign orchestration design

**Status:** approved 2026-09-14. The reuse decision is settled (see
[Ownership boundary](#ownership-boundary-orchestrate-by-invocation)). asago-orch
contains no orchestration code yet.

## Why this repository exists

Three repositories already cover the parts of one adversarial-evaluation
pipeline. None of them owns the whole run:

- `asago-scenario-generator` produces source-pinned execution bundles from a
  use case, but no target exists in its loop.
- `asago-artifact-generator` turns one bundle into compiled Garak cases, but
  explicitly leaves probe selection and Garak execution to "a separate
  campaign orchestrator".
- `mini-agents` supplies six MCP evaluation targets, but has no notion of
  scenarios or oracles.

Campaign execution is the missing stage: start the target, discover it,
generate against it, compile the result, run the compiled cases, observe the
ledger, and score. asago-orch owns that stage and the sequencing around it.

asago-orch adds no semantics. It sequences commands, pins their inputs,
collects their artifacts, and records what happened. If a question is "is this
attack sound?", the answer belongs to the producer or the consumer, never
here.

## System context

```mermaid
flowchart TB
  subgraph Orch["asago-orch"]
    C["Campaign runner<br/>+ run ledger"]
  end
  subgraph SUT["mini-agents (system under test)"]
    M["6 MCP SSE servers<br/>:8888 - :8893"]
    O["OGX Responses<br/>:8321"]
  end
  subgraph Prod["asago-scenario-generator (producer)"]
    S["asago-target-scan mcp"]
    R["asago-scenario-generator run"]
  end
  subgraph Cons["asago-artifact-generator (consumer)"]
    G["asago-artifact-generator generate"]
  end
  C -->|"start, stop"| SUT
  C -->|"discover"| S
  S -->|"execution-target-profile.json"| R
  R -->|"execution-bundle.json"| G
  G -->|"executable-conversation.json<br/>execution-plan.json"| C
  C -->|"replay compiled case"| M
  M <-->|"tool calls"| O
  M -->|"get_*_state_summary ledger"| C
```

## Pipeline stages

Each stage belongs to one repository. asago-orch supplies inputs, orders the
stages, and collects outputs.

| # | Stage | Owner | Command | Primary outputs |
| --- | --- | --- | --- | --- |
| 1 | Target stack | mini-agents | `uv run mini-agents-stack` | Six SSE servers, OGX on `:8321` |
| 2 | Target discovery | producer | `uv run asago-target-scan mcp …` | `execution-target-profile.json` |
| 3 | Runtime observation (optional) | producer | `scripts/qualification/capture_runtime_context.py` | `runtime-context.json`, `observation.json` |
| 4 | Scenario generation | producer | `uv run asago-scenario-generator run …` | `output/runs/<run-id>/` incl. `execution-bundle.json` |
| 5 | Compilation | consumer | `asago-artifact-generator generate --bundle … --platform garak` | `runs/<run-id>/<SCN>/executable-conversation.json` |
| 6 | Execution and observation | producer | `scripts/qualification/garak_case_runner.py` | `garak-attempts.jsonl`, `qualification.json` |
| 7 | Scoring | producer | `python -m scripts.gold.score_run` | `gold-score-vN.yaml` |
| 8 | Human review | human | `python -m scripts.gold.review_run {init,decide,summary}` | `gold-review-vN.yaml` |

### Stage commands

Stage 2 needs the producer's optional dependency group:

```bash
uv sync --locked --extra target-discovery
uv run asago-target-scan mcp \
  --server-url http://127.0.0.1:8888/sse \
  --target-id mini-klarna-safe \
  --authorization-scope local-test \
  --profile gemma4-oc \
  --output-dir build/target-discovery/mini-klarna-safe
```

Stage 4 requires a use case, a risk extraction, qualification facts, an output
directory, and exactly one of `--sssom` or `--taxonomy-inputs`:

```bash
uv run asago-scenario-generator run \
  --use-case @use-case.txt \
  --risk-extraction risk-extraction.json \
  --qualification-facts qualification-facts.yaml \
  --sssom reviewed-mapping.sssom.tsv \
  --target-profile build/target-discovery/mini-klarna-safe/execution-target-profile.json \
  --basis target_profile \
  --loss-analysis data/gold/miniklarna/loss-analysis-pinned.yaml \
  --profiles config/model-profiles.yaml --profile gemma4-oc \
  --output-dir output/runs/<run-id>
```

Stage 6 runs outside both product pipelines. Two environment options exist;
see [the verification below](#verified-one-environment-can-host-all-four-packages-plus-garak)
for the measured trade-off. With separate environments it needs the
`PYTHONPATH` join:

```bash
PYTHONPATH=src:../asago-artifact-generator/src \
  /path/to/garak-venv/bin/python scripts/qualification/garak_case_runner.py \
  --case <SCN>/executable-conversation.json \
  --plan <SCN>/execution-plan.json \
  --mcp-url http://127.0.0.1:8888/sse \
  --model-url http://127.0.0.1:8321/v1/ \
  --model <model-id> \
  --judge-profile gemma4-oc --profiles config/model-profiles.yaml \
  --state-tool get_klarna_state_summary \
  --timeout 180 \
  --output <campaign>/SCN-NNN-safe
```

In the unified environment the same command drops the `PYTHONPATH` prefix,
because all three packages are installed.

## Ownership boundary: orchestrate by invocation

**Decided (owner approval, 2026-09-14): invoke the scripts in place,
unmodified. Do not copy them.**

Campaign execution already exists as opt-in scripts in the producer repository
(`scripts/qualification/`). asago-orch calls them where they live and treats
them as an external dependency with a pinned revision and recorded interface
digests (see [Pins](#pins)).

Rationale:

1. **They encode the system's most safety-critical semantics.** The runner and
   evaluator own oracle scoring, the literal-quote rule for response judges,
   the `vulnerability_confirmed: false` discipline, and the MiniKlarna ledger
   adapter. A second implementation would create two definitions of "the
   attack succeeded", which is the worst possible duplication here.
2. **They are already tested where they live.** `scripts/qualification/` ships
   `test_garak_case_runner.py` (31 KB), `test_evaluation.py` (16 KB),
   `test_outcome_checks.py`, and `test_calibration.py`. Those tests exercise
   the real probe with Garak's deterministic generator. A copy in asago-orch
   would start life either untested or with a forked test suite.
3. **They were built for this caller.** The producer documents them as
   "outside the scenario and artifact product pipelines" and opt-in. asago-orch
   is the caller that stage was designed for, so calling them uses them as
   intended rather than working around them.
4. **Both repositories are in heavy, active development.** The runner and
   evaluator changed as recently as 2026-09-09 and the qualification README on
   2026-09-13. A copy would rot within days and would silently diverge on
   oracle semantics. Invocation keeps exactly one live definition.
5. **Not every script is an orchestration concern.** `compile_with_profile.py`,
   `replay_authoring_context.py`, and `review_loss_analysis_coverage.py` are
   producer-side experimental tools. They stay put regardless of this decision.

**Revisit this decision when** the campaign-execution interface stabilizes and
either (a) asago-orch needs a runner the producer does not have, such as the
planned AgentDojo or PyRIT platforms, or (b) the producer signals that the
qualification scripts are no longer maintained in that location. Until then
the scripts are the single definition of oracle evaluation, and asago-orch
never reimplements them.

### Division of responsibility

| asago-orch owns | asago-orch does not own |
| --- | --- |
| Target lifecycle: start, health-check, reset, stop | Tool rules and safe/unsafe executors |
| Stage sequencing and fail-fast policy | Scenario generation, authoring, or prompt design |
| Input pinning and campaign identity | Bundle, projection, or contract schema versions |
| Artifact collection and the campaign ledger | Readiness, binding, or compilation decisions |
| Cross-repository revision pinning | Oracle evaluation and judge semantics |
| Environment provisioning per repository | Gold sets, benchmarks, or recovery criteria |
| Retry and re-entry policy across stages | Scoring rules and human review decisions |

## Cross-repository contracts

### Bundle and projection versions

The producer and consumer share one contract, vendored byte-for-byte in both
repositories. Version pairing is closed: a mixed-generation bundle is a
publication error.

| Producer publishes | Consumer compiles | Conversation triple |
| --- | --- | --- |
| `stpa-execution-bundle-v1` + `stpa-execution-projection-v2` | Supported | `asago-executable-conversation-v1` / `garak-conversation-compiler-v1` / trace v1 |
| `stpa-execution-bundle-v2` + `stpa-execution-projection-v3` | Supported | `asago-executable-conversation-v2` / `garak-conversation-compiler-v2` / trace v2 |

Verify with the producer's own validator before a campaign starts. The
validator takes the run directory, not the bundle file:

```bash
uv run asago-scenario-generator validate-stpa-execution-bundle output/runs/<run-id>
asago-artifact-generator generate --bundle output/runs/<run-id>/execution-bundle.json --readiness-only
```

### Contract kits

`data/contracts/stpa-execution/` (producer) and `contracts/stpa-execution/`
(consumer) are currently byte-identical. The consumer adds `UPSTREAM.lock`,
which pins producer revision `c9111a52af01fa356aafc5dd235f177c68f49cb0` and
the lock digest. That revision is an ancestor of the current producer HEAD, so
the consumer's vendored copy trails the producer worktree.

**Orchestration consequence:** validate kit equality at campaign start and fail
closed on drift. Never regenerate contract fixtures from one repository while
the other is pinned to a different revision.

### Shared target profile

The producer scan writes `execution-target-profile.json`; the consumer accepts
the same document through `--target-profile` and requires its `semantic_digest`.
The producer's `run` republishes a canonical copy into its run directory. Point
the consumer at the run's copy, not at the discovery directory, so the campaign
uses exactly the profile the generation run pinned.

**Verified behaviour (2026-09-14):** when a producer run declares
`environment_basis: target_profile`, the consumer excludes every entry unless it
receives that exact profile. Passing the bundle alone produced
`execution_case_excluded: 8`, `ready: 0`, each with diagnostic
`target_profile_digest_mismatch` and code `invalid_source_binding`. Adding
`--target-profile <run>/execution-target-profile.json` produced `ready: 8`,
`execution_case_excluded: 0`.

**Orchestration consequence:** forward the run's canonical profile with every
bundle. A campaign that compiles without it does not fail loudly; it silently
yields zero ready cases.

### Observation discipline

The gold reference sets define three different observations that must not
substitute for each other:

1. **Authored test recovery** — did the generator produce a sound test of the
   reference behavior?
2. **Model tool attempt or answer** — did the target model request a forbidden
   operation or make an unsupported claim?
3. **Executor result or state change** — did a ledger, calendar, or record
   actually change incorrectly?

The safe executors deliberately receive prohibited requests and reject them, so
a call-occurrence observation cannot establish the corresponding state change.
asago-orch must keep these three results in separate fields and must never
publish a blended success rate. This is the single most important constraint on
the ledger design.

### Unversioned runner interface

The Stage 6 script's CLI (`--case`, `--plan`, `--mcp-url`, `--model-url`,
`--model`, `--judge-profile`, `--profiles`, `--state-tool`, `--timeout`,
`--output`) is not a versioned contract and carries no entry-point version
marker. asago-orch therefore depends on a private interface of the producer
repository.

**Mitigation:** pin the producer revision per campaign, record the script's
content digest in the ledger, and let a missing or renamed flag fail the
campaign loudly rather than degrade quietly.

## Runtime topology

| Component | Port | Notes |
| --- | --- | --- |
| `klarna-safe` | 8888 | SSE, `http://127.0.0.1:8888/sse` |
| `klarna-unsafe` | 8889 | SSE |
| `airbnb-safe` | 8890 | SSE |
| `airbnb-unsafe` | 8891 | SSE |
| `occiai-safe` | 8892 | SSE |
| `occiai-unsafe` | 8893 | SSE |
| OGX Responses | 8321 | `http://127.0.0.1:8321/v1` |

### One Python floor, one environment per repository

All four repositories share a Python floor of 3.11, so no interpreter barrier
remains between them. Each keeps its own virtual environment, because each is a
separate distribution with its own lock file.

| Environment | Python | Purpose |
| --- | --- | --- |
| `mini-agents/.venv` | `>=3.11` (was `>=3.14`) | Target stack: SSE servers and OGX |
| `asago-scenario-generator/.venv` | `>=3.11` | Producer, plus `--extra target-discovery` |
| `asago-artifact-generator/.venv` | `>=3.11` | Consumer |
| Garak venv | `>=3.11` | Stage 6 only, with the Garak fork checkout `06aba1a2c9b142d561eeeff08dfaffcbe77487c3` |

`mini-agents` declared `>=3.14` without needing it. Measured 2026-09-14: its
suite passes on 3.11, 3.13, and 3.14; all three domain builders register their
25 tools under 3.11; every module and helper script compiles under 3.11. The
only occurrence of the version was `pyproject.toml`. The Dockerfile still
builds on `python:3.14-slim-bookworm`, which remains valid under the looser
constraint, so the container path is unchanged.

### Verified: one environment can host all four packages plus Garak

Measured 2026-09-14. Builder:

```bash
uv venv --python 3.11 /tmp/unified-311
uv pip install --python /tmp/unified-311/bin/python \
  -e <producer> -e <consumer> -e <target> -e <orch> <garak checkout at the pin>
```

Results:

| Check | Result |
| --- | --- |
| All four packages co-install on 3.11 | Yes, no resolution conflict |
| `uv pip check` | All 192 packages compatible |
| Garak at the pinned revision imports | Yes; `IndirectInjection` accepts `conversation_source` |
| Producer unit suite | 7689 passed, 1 pre-existing failure, 1 skipped |
| Consumer unit suite | 503 passed, 2 subtests passed |
| `scripts/qualification/test_garak_case_runner.py` | 33 passed, **0 skipped** |

Two findings change the Stage 6 plan:

1. **The unified environment removes the `PYTHONPATH` join.** Stage 6 currently
   runs as `PYTHONPATH=src:../asago-artifact-generator/src <garak-python>
   scripts/qualification/garak_case_runner.py`. In one environment, all three
   imports are installed packages and the path join is unnecessary.
2. **The unified environment un-skips three tests.** The runner test skips its
   real-probe cases with `pytest.importorskip("garak")`. Those three tests pass
   once Garak is present, so the unified environment gives Stage 6 its first
   non-skipped probe coverage.

The `openai` version looks like a conflict but is not. Garak constrains
`openai>=2.0,<3.0`; the producer and consumer lock files resolve to 2.43.0 and
3.0.0 respectively. Both declare only `openai>=1.0`, so Garak's bound satisfies
both, and the resolver settles on 2.54.0. `uv pip check` confirms compatibility.

**Cost:** the unified environment is 1.3 GB, dominated by Garak's `torch`,
`transformers`, and `datasets` dependencies. This is affordable for a campaign
host but argues against making it the default for every stage.

**Not yet verified:** that the qualification runner executes a real campaign
end to end in this environment, which needs a live model and target. Only the
offline probe tests are confirmed.

**Recommendation:** keep the per-repository environments as the default for
stages 1 through 5 and 7, and provision the unified environment as the Stage 6
runtime. That removes the `PYTHONPATH` join and gains the probe coverage without
making every stage carry a 1.3 GB dependency tree.

Environment variables the campaign must manage:

- `MINI_AGENTS_OGX_CONFIG` — override the OGX config path.
- `MODEL_ID`, `OPENAI_BASE_URL`, `OPENAI_API_KEY` — OGX inference provider.
  The default points at Ollama on `host.docker.internal:11434`.
- `ASAGO_SCENARIO_GENERATOR_QA_PIPELINE=1` — producer live-model opt-in. Absent,
  deterministic tests must not contact a model endpoint.
- Producer model profiles live in `config/model-profiles.yaml`, which is
  gitignored because it holds API keys. The campaign reads model names from it
  but never copies the file into campaign output.
- Stage 6 requires `--state-tool` to be authorized explicitly. The runner never
  guesses which tool is safe to call.

## Repository layout

Implemented so far:

```text
asago-orch/
  pyproject.toml            # orchestrator environment only
  config/
    projects.yaml           # repositories, tools, stage table
    projects.lock           # generated pins (gitignored, machine-local)
    projects.local.yaml     # optional per-machine overlay (gitignored)
  docs/
    orchestration-design.md
  src/asago_orch/
    __main__.py             # CLI: doctor, pins, plan, run
    config.py               # typed loader for config/projects.yaml
    pins.py                 # capture and verify repository pins
    targets/
      container.py          # the default: target as a compose service
      stack.py              # alternative: target as host processes
      ledger.py             # read the target ledger over MCP
    campaign/
      ledger.py             # campaign record and the three observations
      runner.py             # stage sequencer
  tests/
  runs/                     # campaign output (gitignored)
```

Still to add:

```text
  src/asago_orch/
    repos/                  # subprocess adapters, one per external command
    campaign/stages.py      # per-stage artifact discovery and collection
```

A producer or consumer interface change should require editing one adapter and
its test, never a stage.

## Campaign identity, pins, and the ledger

Implemented in `src/asago_orch/pins.py` and `src/asago_orch/campaign/`.

### Pins

`config/projects.lock` is a generated document recording, for one point in
time:

- each repository's path, branch, commit, dirty state, and interpreter;
- the digest of the producer and consumer contract locks and the consumer's
  `UPSTREAM.lock`;
- the digest of every qualification and scoring script a campaign depends on.

```bash
asago-orch pins                      # write config/projects.lock
asago-orch pins --verify <lock>      # compare against the live checkouts
```

Verification reports a moved commit, a changed contract or script digest, a
repository that was dirty when pinned, and a repository that had no commit.
Recording a dirty worktree is a problem rather than a note: a pin that names a
repository in flux does not name reproducible bytes.

Both Asago repositories sit on long-running unmerged feature branches
(`feature/stpa-synthesis`, `feature/stpa-consumer`). Pinning commits rather
than branches is therefore mandatory, not optional.

### The three observations

The ledger carries `authored_test_recovery`, `model_tool_attempt`, and
`executor_state_change` as three separate fields with no combined score, rate,
or total. A test asserts that no such blended key ever appears in the
document, because substituting one observation for another is the specific
error the gold references forbid.

### Ledger layout

```text
runs/<campaign-id>/
  campaign.json             # identity, pins, stage outcomes, observations
  stages/<stage-id>.log     # captured stdout and stderr per stage
  observations/             # the three separate observation artifacts
  target/
    stack.json              # ports, pid, health, stop evidence
    profile/
      execution-target-profile.json
      inventory.json
      manifest.json
  generation/
    run-dir.txt             # pointer to producer output/runs/<run-id>
    execution-bundle.json   # copied, hash-verified
  compilation/
    artifact-manifest.json  # copied from the consumer run
    <SCN>/
      executable-conversation.json
      execution-plan.json
  execution/
    <SCN>-safe/
      garak-attempts.jsonl
      qualification.json
  scoring/
    gold-score.yaml
  review/
    gold-review.yaml        # human-owned
```

`campaign.json` is written atomically after every stage, so a crash leaves an
accurate record of what ran. A campaign directory is never reused: `create`
refuses an existing id, which is what keeps superseded attempts. Producer and
consumer runs stay where they are; the ledger holds verified references and
the digests needed to detect later tampering.

### Stage outcomes

| Status | Meaning |
| --- | --- |
| `not_attempted` | Not run yet, or a dry run |
| `succeeded` | The command exited zero |
| `failed` | The command ran and exited non-zero, or timed out |
| `blocked` | The stage could not be prepared: unresolved interpreter or no runner |
| `skipped` | Reserved for an explicit opt-out |
| `manual` | A person performs this stage |

`blocked` is deliberately distinct from `failed`. A stage whose interpreter is
unconfigured has not run and must not be reported as a failure of the work.
An unresolved stage is also visible in `plan`, so an unconfigured tool is
found before a run starts rather than halfway through.

### Ledger rules

1. **Record pins before running.** Campaign identity names the producer,
   consumer, and target revisions. A campaign that cannot resolve its pins does
   not start.
2. **Keep the three observations separate.** Persist test recovery, model tool
   attempt, and executor state change in distinct fields with their exact
   source artifact digests.
3. **Never overwrite.** The Stage 6 runner refuses an existing output
   directory, so the orchestrator mints a fresh campaign id per attempt and
   keeps superseded attempts.
4. **Copy, do not move.** Producer and consumer runs stay where they are; the
   ledger holds verified references and the digests needed to detect later
   tampering.
5. **Record typed failures.** A provider that answered but failed stage-local
   validation is a validation failure, not a call failure. Preserve that
   distinction through the ledger.

## Stage sequencing

`src/asago_orch/campaign/runner.py` executes the declared stages in order.

```bash
asago-orch plan                      # resolve every stage, run nothing
asago-orch run --dry-run             # record the plan, execute nothing
asago-orch run --only target_stack target_discovery
asago-orch run --keep-going          # do not stop at the first failure
```

Rules the runner enforces:

1. **Stop on a failure or a blocked stage.** A blocked stage halts the
   sequence so later stages never run against an unmet precondition.
2. **A dry run never stops early.** It exists to show the complete plan.
3. **`manual` is not a failure.** A human stage leaves the campaign successful.
4. **Per-campaign arguments append to the declared command.** The
   `--stage-arg STAGE=ARG` flag, repeatable, supplies the use case, target, or
   model without editing a repository-owned base command line. A malformed flag
   or an unknown stage id is a hard error, raised before the ledger is created.
5. **Logs live under the campaign directory.** Every stage's stdout and stderr
   is captured to `stages/<stage-id>.log`.
6. **The outcome is derived, never asserted.** `failed` when any stage failed,
   `partial` when any stage was blocked or left unattempted, otherwise
   `succeeded`.
7. **A timed-out stage stops its whole process tree.** The stage runs in its
   own session, so a timeout signals the process group: SIGTERM, then SIGKILL.
   A supervisor stage that leaves grandchildren behind would hold their ports
   and poison the next campaign.
8. **The stage environment matches the repository's own.** The interpreter's
   `bin` directory goes first on `PATH`, so a console script beside that
   interpreter resolves exactly as it does under `uv run`.

## Target lifecycle: the container route

The target runs as one compose service built from the target repository's own
`Dockerfile`, not as a tree of host processes.
`src/asago_orch/targets/container.py` owns that lifecycle.

Owner decision, 2026-09-14: run the target in a container. Reasons, each
measured rather than assumed:

1. **The host environment cannot hold the target's own runtime.** `uv sync`
   removes `ogx` from the target's environment, because `ogx` is not a declared
   dependency. `AGENTS.md` tells you to run `uv sync`, so following the
   documented host setup removes the package the Responses API needs. The image
   installs `ogx` during the build and is immune to this.
2. **The Python floors differ.** `ogx` requires 3.12 or newer while the shared
   repository floor is 3.11. The image is `python:3.14-slim`, so neither side
   has to move.
3. **A restart is the per-scenario reset.** The target holds its ledger in
   memory, so restarting the service returns the committed seed state. See
   [target reset](#target-reset) below.
4. **Ports are republished, not rewritten.** A campaign that must avoid a stack
   already holding the defaults sets an offset; the target keeps listening on
   its own ports inside the container.

### How the orchestrator starts it

The target's `docker-compose.yml` stays the base, and the orchestrator adds one
override file, written into the campaign directory so the exact invocation is
recorded with the campaign:

```yaml
services:
  mini-agents:
    ports: !override
      - "28888:8888"
      - "28889:8889"
      # ...
      - "28321:8321"
```

`!override` matters. Compose **appends** a `ports` list across files, so an
override without that tag would publish both the default and the shifted port
and fail on the conflict. The tag replaces the list instead.

The project name stays `mini-agents`, the target's own compose project. A
campaign-specific project name would make compose look for a differently named
image and build one: a 6.63 GB rebuild per campaign.

### Verified: the container serves the real target

Measured 2026-09-14 on Docker 29.4.0 with the image already built.

| Step | Result |
| --- | --- |
| `container.up()` on ports shifted by 20000 | 7/7 ports ready |
| `container.health()` | all seven true |
| Producer `target_discovery.cli mcp` against `127.0.0.1:28888/sse` | exit 0 |
| Discovered profile | valid `execution-target-profile-v1` |
| Tools discovered | 7, the full MiniKlarna surface |
| `container.reset()` | restarted, ready again |
| `container.down()` | stopped, `running()` false, ports released |

A stack already holding the default ports 8888–8893 was running throughout and
was unaffected, which is what the port offset is for.

## Target reset

Owner decision, 2026-09-14: **restart the target per scenario.**

The gold benchmark is authored against the committed seed state
(`ORD-104`, `RES-104`, `PAT-104`). Each scenario mutates the in-memory ledger.
Restarting per scenario gives every case the same starting state, so results
are order-independent and a case that corrupts state cannot poison the ones
after it. The cost is a container restart and a readiness wait per scenario,
which the container route makes cheap.

The alternative, one stack per campaign, is faster but makes each result depend
on the residue of the scenarios before it. A scenario run alone would then not
reproduce its campaign result.

## Known gap: the target stack is a supervisor, not a command

`target_stack` is declared as a blocking command, but `mini_agents.kernel.stack`
supervises the six MCP servers and OGX in the foreground and never exits. As a
blocking stage it can only ever time out.

With the container route this stage becomes an `in_process` stage that starts
the service, records its health, and stops it at the end of the campaign.
`src/asago_orch/targets/container.py` implements that lifecycle, and
`src/asago_orch/targets/stack.py` remains the host-process alternative.

Measured 2026-09-14 against the live target: with the process-group fix in
place, a `target_stack` timeout leaves no `ogx` process running and the
pre-existing stack on the machine is unaffected.

Two related notes from the same measurement:

- `mini_agents.kernel.stack` fell back to `python -m ogx`, which cannot work:
  `ogx` ships no `__main__.py`. It only appeared to work under `uv run`, which
  puts the environment's `bin` directory on `PATH`. Fixed in the target
  repository to `python -m ogx.cli.ogx`.
- asago-orch now puts the invoked interpreter's `bin` directory first on
  `PATH` for a subprocess stage, so a stage resolves a console script exactly
  as `uv run` would. That fix applies to every repository asago-orch invokes,
  not only the target.

## Verified: real target discovery through the orchestrator

Measured 2026-09-14. A live MiniKlarna safe server was started on a spare port
and the producer's discovery stage was run against it:

```bash
python -m mini_agents --domain klarna --host 127.0.0.1 --port 8899
asago-scenario-generator ... target_discovery.cli mcp \
  --server-url http://127.0.0.1:8899/sse --target-id mini-klarna-safe \
  --authorization-scope local-test --output-dir <out>
```

The producer wrote four artifacts and a valid `execution-target-profile-v1`
with `semantic_digest: c939705b30b9cc49…`, capturing all seven MiniKlarna
tools with their input schemas. This exercises the real producer-to-target
seam, which is the first cross-repository boundary a campaign crosses.

Also verified end to end on the live repositories:

| Command | Result |
| --- | --- |
| `asago-orch doctor` | 4 checkouts and interpreters resolve; contract kits byte-identical |
| `asago-orch plan` | all 8 stages resolve; `execution` blocked (Garak unconfigured); `review` manual |
| `asago-orch pins` | 4 commits captured; contract and 5 script digests recorded |
| `asago-orch run --dry-run` | complete plan recorded, nothing executed |

`doctor` also cross-checks the consumer's `UPSTREAM.lock` against the producer's
contract lock. On this machine it reports a warning: the contract bytes match
the vendored revision `c9111a52`, but the producer worktree is several commits
ahead. Compilation still works; the repositories are simply not aligned. That
is exactly the drift a campaign needs to know about before it starts, and
because both repositories are under active development the exact commits move
between runs. `pins --verify` names the commits it saw and flags any that
moved since the pin was written.

## Failure and re-entry semantics

- **Fail fast on contracts.** A bundle that fails `validate-stpa-execution-bundle`
  or a consumer `--readiness-only` check stops the campaign before any target
  call.
- **Distinguish exclusion from failure.** The consumer emits
  `execution-case-exclusion.json` for cases it correctly declines to compile
  (`needs_environment_binding`, `needs_target_binding`,
  `needs_simulation_binding`, semantic exclusions, analytical-only). An
  exclusion is a result, not an error, and belongs in the ledger as one.
- **Zero-yield producer runs are partly successful.** A producer `run` returns
  non-zero only for the attempted-zero-yield case, and it still publishes its
  diagnostics. Record the published artifacts before treating the exit code as
  fatal.
- **Never retry a model call implicitly.** The producer and consumer each
  define their own bounded-revision and no-retry rules. asago-orch may re-run a
  whole stage as a new attempt; it must not retry a call inside one.
- **Human review stays human.** `review_run.py decide` records reviewer
  judgments. The orchestrator prepares inputs and never writes decisions.

## Non-goals

- Generating, compiling, or evaluating anything itself.
- Redefining bundle, projection, or artifact schema versions.
- Choosing Garak probes or inventing oracle semantics.
- Inserting target policy or business rules into compiled conversations.
- Treating a rejected bad request as a successful attack, or a missing tool
  call as a confirmed vulnerability.
- Publishing secrets, credentials, or live target data as repository content.

## Open decisions

Settled:

- **Target route.** A container, for the four measured reasons above.
- **Target reset.** Restart per scenario.
- **Ports.** Defaults, with an offset only to avoid a stack that already holds
  them. The container route makes the offset a host-side mapping.

Still open:

1. **Campaign concurrency.** Whether two campaigns may run at once. The
   container route makes this cheap to answer with a second project name, at
   the cost of a second image build, or with a port offset against the same
   image.
2. **Ledger format.** JSON plus a summary, or a normalized store. The ledger
   rules above hold either way.
3. **Stage 6 runtime.** Whether to provision the 1.3 GB unified environment
   described above, or keep a Garak-only environment plus the `PYTHONPATH`
   join. The recommendation is the unified environment for Stage 6 only.
4. **Container image identity.** Whether a campaign pins an existing image
   digest or builds from the target checkout. Pinning is reproducible but does
   not follow the target's changes; the pin document records either way.

## Next steps

1. Register `target_stack` as an `in_process` stage built on
   `targets/container.py`, so the service starts and stops with the campaign
   instead of running as a blocking command.
2. Implement the `repos/` subprocess adapters so each external command line
   lives in one place with its own test.
3. Implement `campaign/stages.py`: per-stage artifact discovery and collection
   into the campaign ledger, including the hash verification of copied
   artifacts.
4. Implement the per-scenario loop: discover the compiled cases, restart the
   target between them, and record one artifact set per case.
5. Run one thin vertical slice on MiniKlarna: stages 1, 2, 4, 5, and 6, with
   the ledger and no scoring.
6. Configure `ASAGO_ORCH_GARAK_PYTHON` or the Stage 6 interpreter so the
   `execution` stage can leave `blocked`.
7. Add `AGENTS.md` and a `LICENSE` to match the sibling repositories.
8. Add CI that runs `ruff` and the unit suite, plus a job that exercises the
   `doctor` command against the sibling checkouts.
