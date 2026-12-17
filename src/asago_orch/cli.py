"""Command line: run the policy-to-Garak chain and print its funnel."""

from pathlib import Path

import typer

from . import stages, summary
from .proc import RuntimeEnv

app = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)


def _stage(value: str) -> str:
    if value not in stages.STAGES:
        raise typer.BadParameter(f"stage must be one of: {', '.join(stages.STAGES)}")
    return value


@app.command()
def run(
    config: Path = typer.Option(..., "--config", exists=True, dir_okay=False, help="RUN.yaml"),
    out: Path = typer.Option(..., "--out", help="Run directory (created if missing)."),
    from_stage: str = typer.Option("map", "--from", callback=_stage, help="First stage."),
    to_stage: str = typer.Option("report", "--to", callback=_stage, help="Last stage."),
    adaptive_attempts: int | None = typer.Option(
        None, "--adaptive-attempts", min=0, help="Override garak.adaptive.max_attempts (0 = off)."
    ),
    adaptive_strategy: str | None = typer.Option(
        None,
        "--adaptive-strategy",
        help="Override garak.adaptive.strategy (fresh_retry|multi_turn_otsr).",
    ),
    max_per_cell: int | None = typer.Option(
        None,
        "--max-per-cell",
        min=0,
        help="Override max_per_cell: keep at most N exports per (tool, delivery) cell (0 = all).",
    ),
) -> None:
    """Run the stages map, analyse, generate, author, export, execute, report in order.

    Exit 0 when every stage ran, 3 when a producer refused (the run stops
    cleanly), 1 when a stage failed. The funnel is written either way.
    """
    if stages.STAGES.index(from_stage) > stages.STAGES.index(to_stage):
        raise typer.BadParameter("--from comes after --to")
    if adaptive_strategy is not None and adaptive_strategy not in stages.STRATEGIES:
        raise typer.BadParameter(f"strategy must be one of: {', '.join(sorted(stages.STRATEGIES))}")
    cfg = stages.load_config(config)
    overrides = {"max_attempts": adaptive_attempts, "strategy": adaptive_strategy}
    adaptive = cfg.setdefault("garak", {}).setdefault("adaptive", {})
    adaptive.update({k: v for k, v in overrides.items() if v is not None})
    if max_per_cell is not None:
        cfg["max_per_cell"] = max_per_cell
    env = RuntimeEnv.from_environ()
    code = stages.run(cfg, out, from_stage, to_stage, env)
    typer.echo(summary.render(summary.write(out)))
    raise typer.Exit(code)


@app.command("summary")
def summary_cmd(directory: Path = typer.Argument(..., help="A run directory.")) -> None:
    """Write DIR/summary.json and print the funnel."""
    if not directory.is_dir():
        raise typer.BadParameter(f"{directory} is not a directory")
    typer.echo(summary.render(summary.write(directory)))
