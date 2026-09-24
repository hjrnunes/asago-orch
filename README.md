# asago-orch

`asago-orch` is the hub for the Asago scenario-evaluation pipeline. It runs
the configured stages in order, records each attempt, captures repository pins,
and keeps stage outputs together in an immutable run directory.

## Ownership

The hub owns pipeline order, stage selection, subprocess invocation, in-process
boundaries, run records, output reuse, and the execution and scoring seams.
Target adapters live under `src/asago_orch/targets/`. The
`asago-scenario-generator` produces scenario meaning, the
`asago-artifact-generator` authors target-free artifacts, and `mini-agents`
provides the local evaluation targets.

The fixed pipeline is `generate → author → execute → score`. The first two
stages run configured component commands. The hub currently blocks `execute`
and `score` because their in-process runners are not implemented.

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
uv run asago-orch plan --from generate --to author
```

Run the full pipeline with the producer inputs required today. The configured
`output_dir` is supplied by the hub; the remaining component inputs use
`--stage-arg` until the handoff bindings are wired.

```bash
uv run asago-orch run \
  --stage-arg generate=--use-case --stage-arg generate=@use-case.txt \
  --stage-arg generate=--risk-extraction --stage-arg generate=risk-extraction.json \
  --stage-arg generate=--qualification-facts --stage-arg generate=qualification-facts.yaml \
  --stage-arg generate=--taxonomy-inputs --stage-arg generate=obligation-inputs.yaml \
  --stage-arg generate=--profile --stage-arg generate=gemma4-oc \
  --stage-arg generate=--profiles-file --stage-arg generate=config/model-profiles.yaml \
  --stage-arg author={input:generate}/scenarios/SCN-001.yaml \
  --stage-arg author=--inventory --stage-arg author=inventory.json \
  --stage-arg author=--runtime-contract --stage-arg author=runtime-contract.json
```

Stop after authoring: `uv run asago-orch run --to author [stage arguments]`.
Resume with verified reuse:
`uv run asago-orch run --from execute --to score --reuse runs/<run-id>`.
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
owner repository's commit, dirty flag, and dirty-worktree diff digest. A failed
attempt also records its failure kind and exit code. Before execution, it scans
`runs/*/stages/*/stage.json`; two matching failures block the third attempt
with `failure.kind=loop_guard`. Successful, blocked, reused, and not-attempted
records do not count. Pass `--retry` only with a stated reason.

## Gold isolation

`data/gold/` is a scoring input. Only the `score` stage may reference it.
Configuration rejects `{gold}` in other stages, and runtime checks reject
direct gold paths. Generation and authoring receive use-case information and
other supplied non-gold inputs, not the benchmark.

See [the current orchestration design](docs/orchestration-design.md) for
ownership, records, pins, adapters, and next steps.
