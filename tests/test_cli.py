from typer.testing import CliRunner

from asago_orch.cli import app

runner = CliRunner()


def test_help_for_every_command():
    for argv in (["--help"], ["run", "--help"], ["summary", "--help"]):
        result = runner.invoke(app, argv)
        assert result.exit_code == 0, result.output
    assert "--from" in runner.invoke(app, ["run", "--help"]).output


def test_run_prints_funnel_and_exit_code(env):
    ok = runner.invoke(app, ["run", "--config", str(env.config), "--out", str(env.out)])
    assert ok.exit_code == 0, ok.output
    assert "garak detected" in ok.output
    assert (env.out / "summary.json").exists()


def test_run_defaults_to_report_and_can_rerender_alone(env):
    result = runner.invoke(app, ["run", "--config", str(env.config), "--out", str(env.out)])
    assert result.exit_code == 0
    assert (env.out / "07-report/report.html").exists()
    args = ["run", "--config", str(env.config), "--out", str(env.out), "--from", "report"]
    only = runner.invoke(app, args)
    assert only.exit_code == 0 and env.calls()[-1].startswith("report")


def test_refusal_exits_3_and_reports(env):
    env.behave(adequacy="no_scenarios")
    result = runner.invoke(app, ["run", "--config", str(env.config), "--out", str(env.out)])
    assert result.exit_code == 3
    assert "Stopped at analyse" in result.output


def test_bad_stage_and_order_are_rejected(env):
    args = ["run", "--config", str(env.config), "--out", str(env.out)]
    assert runner.invoke(app, [*args, "--from", "nope"]).exit_code == 2
    assert runner.invoke(app, [*args, "--from", "export", "--to", "map"]).exit_code == 2


def test_summary_command(env):
    runner.invoke(app, ["run", "--config", str(env.config), "--out", str(env.out)])
    (env.out / "summary.json").unlink()
    result = runner.invoke(app, ["summary", str(env.out)])
    assert result.exit_code == 0 and (env.out / "summary.json").exists()
