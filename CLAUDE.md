# asago-orch

A small sequential runner for the Policy-to-Garak loop. It shells out to the
standalone CLIs and keeps no pipeline logic of its own.

- `src/asago_orch/cli.py`: `run` and `summary` commands.
- `src/asago_orch/stages.py`: the seven stages and the run directory layout.
- `src/asago_orch/garak_runner.py`: merges the static Garak deployment config with one scenario.
- `src/asago_orch/summary.py`: the funnel (`summary.json` and a table).

Rules:

- Dependencies stay at stdlib, `pyyaml` and `typer`. Do not import the other Asago packages; call their CLIs.
- Do not add process supervision, port allocation, key handling or scoring. The caller owns the target stack (see `compose.yaml`).
- Keep `src/asago_orch/` under about 800 lines.
- Tests are offline and use stub executables. Run `uv run pytest -q`, `uv run ruff check src tests` and `uv run ruff format --check src tests`.
- The previous evaluation harness lives at the git tag `archive/eval-harness-v1`.
