# Asago orchestration guide

`asago-orch` runs the full pipeline (`discover → generate → author → adapt → execute → evaluate`, then `score` when the use case has a gold set) and owns order, run records, qualification tooling (`src/asago_orch/qualification/`), execution, and scoring; components own semantics in the repositories named by `config/projects.yaml`.

- Change producer, consumer, and target behavior in the owning repository. Before editing a sibling checkout, read its `CLAUDE.md` and run its own gates there.
- Keep `data/gold/` reachable only by `score`; generation and authoring receive use-case information because gold input contaminates recovery scores.
- Treat every executed scenario as producer output in the scenario-generator format; keep hand-written and reference-task inputs outside end-to-end runs.
- Run the full pipeline by default: every stage the use case's inputs support. Gold scoring is development support, so a use case without a gold set ends at `evaluate`. Isolate a stage only by reusing a saved run with `--from` and `--reuse`.
- Treat runs as immutable records; start a new run instead of editing one, and keep `runs/legacy/` read-only. `runs/` is gitignored, so run evidence exists only on this machine.
- When the loop guard blocks a stage, change the failing input or code; use `--retry` only with a stated reason.
- Mirror contract changes from their authority: the producer owns `scenario-handoff`, `target-profile`, `policy-coverage`, and `attack-flow`, the consumer owns `artifact-package`, `execution-receipt`, `midojo-delivery`, `runtime-context`, `runtime-contract`, and `tool-bundle`. Installed packages carry seven of them, so orch keeps no copy: `asago_package` carries `artifact-package`, `capability-gap` and `runtime-contract`, `asago_bundle_core` carries `execution-receipt` and `tool-bundle`, `asago_injection_spec` carries `midojo-delivery`, and `asago_contracts_core` carries `scenario-handoff`. Copy the four directories orch still holds (`runtime-context`, `policy-coverage`, `attack-flow`, `model-profile`) byte-identically from their authority, then pass `uv run asago-orch doctor`. The report kit is no mirror: `asago-report-kit` is a producer workspace member that orch depends on by path, and the reporting package imports `asago_report_kit`.
- Read the producer's private-model approval rules, archived at `~/workspace/asago/asago-notes/docs/archive/producer/docs/development/private-live-model-approval.md`, before private model use.
- Read credentials from the local profile without printing or committing them.
- Run only against targets whose config marks them as authorised (`authorized_as: mock` or `test_instance` in `target.yaml`); a run refuses any other target.
- Keep tests offline and deterministic; run `uv run pytest -q` and Ruff before committing.
- Before merging into `main`, build both runtimes (`scripts/setup-midojo.sh`, then `scripts/setup-garak.sh`, which needs the MiDojo checkout) and pass `ASAGO_ORCH_REQUIRE_MIDOJO=1 uv run pytest -q -m midojo`; a plain run skips those tests without the pinned Garak interpreter, the consumer's adapter and the target's environment.
- Stage only your own paths in every repository (the consumer's untracked `.codex/` is not yours). Push only with explicit approval.

## Key concepts

- **Pipeline run** — one run of the stages in order, recorded under `runs/<id>/` and never edited.
- **Stage attempt** — one try of one stage inside a run; a retry adds an attempt and keeps the first.
- **Injection spec** (`InjectionSpec`) — the compiled test the consumer writes from a planted package, in MiDojo's document shape; orch passes it through and never edits it.
- **Driver** — the client that runs an injection spec: the Garak route `garak.midojo.InjectionSpecProbe`.
- **Execution item** — one testing tool running one artifact package, with its own receipt.
- **Execution receipt** (`execution-receipt-v1`, `execution-receipt.json`) — orch's record of a package's execution by a testing tool. Orch composes and writes `execution-receipt.json` from the launcher's `receipt.json` and the tool adapter's parsed evidence; every reader of execution evidence reads it.
- **Oracle** — a package's rule for the unsafe outcome: a tool-call condition or a rubric judge.
- **Gold expectation** — the reference result that only `score` may read.
- **System under test** — the target, its tool servers and its business ledger; orch starts and resets it.

| Need | Read |
| --- | --- |
| Architecture | `docs/orchestration-design.md` |
| Discover, execute, or probe tooling | `docs/qualification.md` |
| Recovery, loss stages, leakage | `docs/scoring.md` |
| Diagnosing a run | `runs/<id>/stages/<stage>/stage.json`, then `author/output/<SCN>.failure-evidence.json` (`terminal`), `execute/output/comparison.json` (each tool's outcome and reason per scenario), `execute/output/<tool>/<SCN>/execution-receipt.json` (`incomplete_reason`; the launcher's `receipt.json` beside it keeps the reason in `runtime_failure_reason`; old runs without `execute/output/manifest.json`: `execute/output/<SCN>/`), `score/output/score.md` |
| Current work and open decisions | the newest `docs/history/*-handoff.md` |
| Past decisions | `docs/history/` when a task asks about history |

Use `README.md`, `asago-orch <command> --help`, and `config/projects.yaml` for current commands, flags, and stage inputs.
