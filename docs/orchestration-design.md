# Orchestration design

This document describes the current `asago-orch` design. The hub provides the
pipeline boundary without taking ownership of component semantics.

## Pipeline and ownership

The configured pipeline is:

```text
discover → generate → author → execute → score
```

The hub owns order, stage selection, subprocess invocation, in-process runner
boundaries, run records, output verification, execution, and scoring seams.
The producer owns scenario meaning. The consumer owns concrete artifacts. The
target repository owns the local mini-agent systems under test.

`discover` starts only the selected safe target with the producer's
`run_recipe.py`, runs `asago-target-scan` and
`capture_runtime_context.py`, then stops the target. It keeps `discovery/` and
`capture/` evidence and publishes top-level
`execution-target-profile.json` and `runtime-context.json`; model profile
settings are stage configuration.
`generate` invokes the producer. `author` invokes the consumer once per
sorted `scenarios/<SCN-ID>.yaml` handoff and checks the paired `.feature`
file. `execute` and `score` belong to the hub, but their runners are not
implemented, so the current pipeline records them as blocked.

Target adapters are present in `src/asago_orch/targets/`. They provide the
container and host-process lifecycle plus ledger access. The future `execute`
runner wires them into the pipeline.

## Configuration and pins

`config/projects.yaml` declares repositories, interpreters, tools, stage
owners, commands, stage reads, and explicit shared-contract authority/mirror
file pairs. `doctor` checks mirror bytes and the digests recorded by both
contract locks. Consumer-owned `artifact-package` has no mirror. `path_env`
entries and the optional gitignored `config/projects.local.yaml` support local
checkout layouts.

At run creation, the hub captures each repository's path, commit, branch, and
dirty state. The run also records the configuration digest, contract-lock
digests, and configured tool revisions. A dirty owner repository contributes a
SHA-256 digest of `git diff HEAD` to each owned stage's attempt fingerprint.

`data/targets/` contains gold-free, pinned input bundles for `klarna`, `airbnb`,
and `occiai`. Each manifest maps the producer's use case, risk extraction,
shared SSSOM, qualification facts, and consumer runtime contract. The producer
continues to derive loss analysis and capability profiles. `--target <id>`
resolves `{target:<key>}` placeholders to absolute bundle paths, and `run.json`
records the selected target and every bundle-file digest.

## Run records and immutability

The hub creates a new run directory for every invocation:

```text
runs/<run-id>/
  run.json
  stages/<stage>/
    stage.json
    output/
    log.txt
```

The hub writes `run.json` and `stage.json` atomically. A stage record keeps its
resolved command, declared inputs, output tree digest, timing, status, and
typed failure. Foreach stages record each item as `{id, argv, exit_code,
log_path}` and continue after item failures. A run directory is never reused
or edited to represent a new attempt. `runs/legacy/` is read-only historical
evidence and is excluded from loop-guard scanning. `plan` resolves commands
without creating a run directory.

## Resume by verified copy

`--from` selects an inclusive later range. It requires `--reuse` when the
selected range does not start at `generate`. Resume copies every predecessor
output and records the source config digest and owner repository pin in each
`reused_from` reference. It verifies the source digest before copying and the
destination digest after copying, so current code and configuration may differ.
Copied stages receive `reused` records with a source run reference. The hub
never moves or edits the source outputs.

## Loop guard

Before an executable stage attempt, the hub hashes canonical JSON containing:

- The stage id.
- The unresolved configured `argv` template followed by its `--stage-arg` values.
- The output tree digest for each declared read stage.
- The owner repository's commit, dirty flag, and dirty-worktree diff digest.

The final `stage.json` stores this `fingerprint`. Failed attempts also store
`failure_signature` as `{kind, exit_code}`, using `null` when no exit code
exists; foreach failures include their sorted failed item ids and exit codes.
The hub scans `runs/*/stages/*/stage.json`, ignores unreadable or historical
records, and counts only executed failures.

If two earlier attempts share a fingerprint and failure signature, the next
attempt is recorded as `blocked` with `failure.kind` set to `loop_guard`.
The stage command does not run. A success with the same fingerprint does not
reset the failure count; the rule counts matching failures. `--retry` overrides
the guard for that invocation and records `loop_guard_override: true`.

## Gold isolation

`data/gold/` reaches only `score`. The configuration loader rejects a gold
placeholder on another stage, and runtime validation rejects direct gold paths.
Generation and authoring use supplied use-case information and non-gold
inputs. This isolation keeps recovery scores focused on discovery rather than
leaking reference answers into earlier stages.

The content guard's answer corpus includes only the configured gold answer
globs: gold cases, Klarna benchmark and replay answers, pinned loss analysis,
reviewed obligation bindings, and OcciAI capability cases. It excludes target
descriptions such as seeded state and observations, plus evidence, manifests,
README files, and verifier/build tooling. Before every non-score stage, the
guard checks raw and canonical file digests, large structured subtrees, and
long string values. A match records `failure.kind=gold_guard`; score is exempt.
Upstream outputs may repeat bundle content they were given. For example, a
derived loss can cite the same supplied risk IDs as a pinned answer. The guard
therefore ignores an upstream subtree whose values all appear in the target
bundle, and an upstream long string that appears in the bundle. Bundle files
are the trusted root and get no allowance, and whole-file matches always count.

## Next

The next implementation steps are:

1. Implement hub-owned target execution with Garak and preserve separate
   authored-recovery, model-attempt, and executor-state observations.
2. Implement scoring and leakage checks against the gold input.
3. Collect per-stage and per-scenario artifacts with verified digests.
