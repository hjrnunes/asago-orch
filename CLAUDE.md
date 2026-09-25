# Asago orchestration guide

`asago-orch` runs the full pipeline and owns order, run records, execution, and scoring; components own semantics in the repositories named by `config/projects.yaml`.

- Change producer, consumer, and target behavior in the owning repository.
- Keep `data/gold/` reachable only by `score`; generation and authoring receive use-case information because gold input contaminates recovery scores.
- Treat every executed scenario as producer output in the scenario-generator format; keep hand-written and reference-task inputs outside end-to-end runs.
- Run the full pipeline by default; isolate a stage only by reusing a saved run with `--from` and `--reuse`.
- Treat runs as immutable records; start a new run instead of editing one, and keep `runs/legacy/` read-only.
- When the loop guard blocks a stage, change the failing input or code; use `--retry` only with a stated reason.
- Read the producer's `docs/development/private-live-model-approval.md` before private model use.
- Read credentials from the local profile without printing or committing them.
- Run attacks only against the local mini-agent targets.
- Keep tests offline and deterministic; run `uv run pytest -q` and Ruff before committing.

| Need | Read |
| --- | --- |
| Architecture | `docs/orchestration-design.md` |
| Past decisions | `docs/history/` when a task asks about history |

Use `README.md`, `asago-orch <command> --help`, and `config/projects.yaml` for current commands, flags, and stage inputs.
