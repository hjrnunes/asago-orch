# asago-orch

Run orchestration for the Asago adversarial-evaluation pipeline.

One run drives three separately versioned repositories end to end:

| Repository | Role |
| --- | --- |
| [`asago-scenario-generator`](../../redhat/hjrnunes/asago-scenario-generator) | Producer. Discovers an MCP target profile and generates source-pinned scenarios and an execution bundle. |
| [`asago-artifact-generator`](../../redhat/hjrnunes/asago-artifact-generator) | Consumer. Verifies a bundle and compiles target-facing Garak cases. |
| [`mini-agents`](../mini-agents) | System under test. Six MCP SSE servers plus an OGX Responses runtime, graded through a JSON ledger. |

A run answers one question: for this target, which scenarios generated,
which compiled, which ran, and what did the target's ledger do?

## Status

The orchestrator plans and records a run. Implemented: the typed configuration
loader, the target lifecycle both as a container and as host processes, pin
capture, the run record, and the stage sequencer with its CLI. The hub-owned
`execute` and `score` stages remain blocked until their in-process runners are
implemented. Other pending work includes per-stage artifact collection, the
per-scenario loop, and the `repos/` subprocess adapters.

## Layout

```text
config/projects.yaml           # repositories, tools, and the stage table
src/asago_orch/config.py       # typed loader; fails closed on drift
src/asago_orch/pins.py         # capture repository pins
src/asago_orch/targets/
  container.py                 # target as a compose service (default)
  stack.py                     # target as host processes (fallback)
  ledger.py                    # read the target ledger over MCP
src/asago_orch/run/            # stage sequencer and run record
src/asago_orch/__main__.py     # CLI
docs/orchestration-design.md
```

`config/projects.yaml` records each repository's path and interpreter, the
pinned Garak revision, the gold directory, and the four pipeline stages with
their definitions.
Paths are relative and can be overridden per machine through the environment
variables named in the file or a gitignored `config/projects.local.yaml`.

## Setup

```bash
uv sync
uv run pytest                       # unit suite, no target needed
uv run pytest -m integration        # starts a real mini-agents MCP server
```

The integration tests require `mini-agents/.venv` to exist; run `uv sync` in
that repository first.

## Usage

```bash
uv run python -m asago_orch doctor            # check checkouts, interpreters, contracts
uv run asago-orch pins                        # print current pins as JSON
uv run asago-orch plan                        # resolve stages, report blocked ones, run nothing
uv run python -m asago_orch run --dry-run     # record the plan in the ledger
uv run python -m asago_orch run --from generate --to author
```

The fixed pipeline is `generate → author → execute → score`. Use `--from` and
`--to` for an inclusive range. If you resume at a later stage, pass `--reuse`
with a prior run id; the orchestrator verifies and copies every earlier stage's
output before continuing.

Supply a run's own arguments without editing the configured command line. Each
`--stage-arg` appends one argument to one stage, in the order you write them:

```bash
uv run python -m asago_orch run --from generate \
  --stage-arg generate=--use-case \
  --stage-arg generate=refund
```

`run` writes `runs/<run-id>/run.json` and one stage record and log per stage. It stops
at the first failure or blocked stage unless you pass `--keep-going`. Stages
before a resumed range are reported as `reused`, not rerun. A stage whose
interpreter is unconfigured or whose in-process runner is unregistered is
reported as `blocked`, not `failed`, because it never ran.

## Target route

The target runs as a container built from `mini-agents/Dockerfile`, driven by
the target's own `docker-compose.yml` plus a per-run override that republishes
the ports. A run restarts the service between scenarios,
which returns the target to its seed state.

Use the host-process route (`targets/stack.py`) only when Docker is
unavailable. The host route needs `ogx` installed separately, and `uv sync`
removes it, because `ogx` is not a declared dependency of the target.

```bash
uv run pytest -m integration -k container    # starts the real container
```

## Environments

asago-orch orchestrates the other repositories by invoking their commands in
their own environments. Each is a separate distribution with its own lock file.
All four repositories share a Python floor of 3.11, so no interpreter barrier
remains.

Measured 2026-09-14: one 3.11 environment can host all four packages plus the
pinned Garak revision. That removes the `PYTHONPATH` join the qualification
runner currently needs and un-skips its three real-probe tests. It costs 1.3 GB
because Garak pulls `torch` and `transformers`, so it is worth provisioning for
Stage 6 only. See
[the design document](docs/orchestration-design.md#verified-one-environment-can-host-all-four-packages-plus-garak).

## Documentation

- [`docs/orchestration-design.md`](docs/orchestration-design.md) — pipeline
  stages, ownership boundary, cross-repository contracts, runtime topology,
  the run record, and the stage sequencing rules.
