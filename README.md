# asago-orch

`asago-orch` is the hub for the Asago scenario-evaluation pipeline. It runs
the configured stages in order, records each attempt, captures repository pins,
and reuses verified outputs from earlier runs.

Check the environment and target bundle:

```bash
uv run asago-orch doctor --target airbnb
```

## Ownership

The hub owns pipeline order, stage selection, subprocess invocation, in-process
boundaries, run records, output reuse, and the execution and scoring seams.
Target adapters live under `src/asago_orch/targets/`. The
`asago-scenario-generator` produces scenario meaning, the
`asago-artifact-generator` authors target-free artifacts, and `mini-agents`
provides the local evaluation targets.

The current pipeline is `discover → generate → author → execute → score`.
`discover` starts only the selected safe target through the producer's
`run_recipe.py`, runs `asago-target-scan` and
`capture_runtime_context.py`, then stops the target. It writes discovery and
capture evidence plus top-level `execution-target-profile.json` and
`runtime-context.json`; its model profiles come from the discover settings.
`author` fans out one consumer invocation per sorted
`scenarios/<SCN-ID>.yaml` handoff and requires its matching `.feature` file.
`execute` runs the producer's `scripts/qualification/run_fresh_package_live.py`
once per author package (`<SCN-ID>/manifest.json`, in name order) against the
selected target, with the pinned Garak runtime. The launcher starts and stops
the gateway and target itself. Each launcher run directory is
`stages/execute/output/<SCN-ID>/`, and `stages/execute/output/summary.json`
counts packages by execution status and detector outcome. A package counts as
executed when its `receipt.json` exists, whatever the detector outcome; a
package without a receipt fails the stage after the remaining packages run.
Unresolved scenarios have no package directory and are not executed.
`doctor` checks the configured authority and mirror contract files and lock
digests, plus the Garak checkout revision. The hub currently blocks `score`
because its in-process runner is not implemented.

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

Build the pinned Garak runtime that `execute` passes to the launcher:

```bash
./scripts/setup-garak.sh
```

The script reads `tools.garak` from `config/projects.yaml`. It creates
`.runtime/garak/checkout` at the pinned revision, with `origin` set to the
trustyai-explainability GitHub repository, and `.runtime/garak/venv` (Python
3.12, `uv`) with Garak installed editable from that checkout under
`config/garak-constraints.txt`. The Garak child process imports only `garak`
and its `openai` dependency. The script is idempotent. Set `GARAK_SOURCE` to a
local clone that contains the revision to avoid a network fetch. Override the
paths with `ASAGO_ORCH_GARAK_CHECKOUT` and `ASAGO_ORCH_GARAK_PYTHON`.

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
Pass the same `--target` as the reused run; the author stage in that run must
have succeeded.
Override the guard for one deliberate retry:
`uv run asago-orch run --retry --to author [stage arguments]`.

## Run records

Every run gets a new identifier. The hub never edits an existing run:

```text
runs/<run-id>/{run.json,stages/<stage>/{stage.json,output/,log.txt}}
```

`run.json` records configuration, pins, statuses, and outcome. Each
`stage.json` records the command, inputs, output digest, timing, failure, and
attempt fingerprint. Reuse copies only successful or reused predecessors and
verifies their tree digests while recording the source config digest and owner
pin, so current code and configuration can differ.

## Loop guard

The hub fingerprints each executed attempt from the stage id, unresolved
command template plus stage arguments, read-stage output tree digests, and the
owner repository's commit, dirty flag, and dirty-worktree diff digest. The
`execute` fingerprint also includes the same state for the producer and target
repositories, plus the configured tool revisions, because it runs their code. A
failed attempt also records its failure kind and exit code; per-item stages
record the failed item ids and exit codes. Before execution, it scans
`runs/*/stages/*/stage.json`; two matching failures block the third attempt
with `failure.kind=loop_guard`. Successful, blocked, reused, and not-attempted
records do not count. Pass `--retry` only with a stated reason.

## Target bundles and gold isolation

`data/targets/` pins the shared SSSOM, risk extractions, runtime contract, and
target-specific use-case and qualification-facts files. Loss analysis and
capability profiles remain producer-derived. Use `--target klarna`,
`--target airbnb`, or `--target occiai` to select a bundle.

The hub keeps path-based gold isolation and adds a content-based guard. Before
each non-score stage, the guard compares bundle and upstream files with the
configured answer corpus by raw digest, canonical JSON/YAML digest, large
subtrees, and long strings. A match blocks the stage without printing answer
content. An upstream subtree or long string made only of values from the
target bundle does not count, because the stage already received that content;
bundle files and whole-file matches get no such allowance. The score stage
remains exempt.

`data/gold/` is a scoring input. Only the `score` stage may reference it.
Configuration rejects `{gold}` in other stages, and runtime checks reject
direct gold paths. Generation and authoring receive use-case information and
other supplied non-gold inputs, not the benchmark.

See [the current orchestration design](docs/orchestration-design.md) for
ownership, records, pins, adapters, and next steps.
