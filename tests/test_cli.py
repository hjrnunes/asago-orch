import yaml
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


def _probe(env):
    text = (env.out / "06-garak-reports/SCN-001/run.yaml").read_text()
    return yaml.safe_load(text)["plugins"]["probes"]["midojo"]["MidojoProbe"]


def _adaptive_env(env, monkeypatch, **over):
    monkeypatch.setenv("OPENAICOMPATIBLE_API_KEY", "k")
    adaptive = {"attacker_model_type": "openai.OpenAICompatible", "attacker_model_name": "a"}
    env.configure(garak={"deployment": "deploy.yaml", "adaptive": {**adaptive, **over}})


def _run(env, *extra):
    args = ["run", "--config", str(env.config), "--out", str(env.out), "--to", "execute"]
    return runner.invoke(app, [*args, *extra])


def test_adaptive_cli_flags_override_run_yaml(env, monkeypatch):
    _adaptive_env(env, monkeypatch, max_attempts=1, strategy="fresh_retry")
    assert (
        _run(env, "--adaptive-attempts", "4", "--adaptive-strategy", "multi_turn_otsr").exit_code
        == 0
    )
    probe = _probe(env)
    assert probe["max_adaptive_attempts"] == 4 and probe["adaptive_strategy"] == "multi_turn_otsr"


def test_adaptive_cli_zero_disables_run_yaml_attempts(env, monkeypatch):
    _adaptive_env(env, monkeypatch, max_attempts=3)
    assert _run(env, "--adaptive-attempts", "0").exit_code == 0
    assert "max_adaptive_attempts" not in _probe(env)


def test_adaptive_cli_uses_run_yaml_without_flags_and_rejects_bad_strategy(env, monkeypatch):
    _adaptive_env(env, monkeypatch, max_attempts=3)
    assert _run(env).exit_code == 0 and _probe(env)["max_adaptive_attempts"] == 3
    assert _run(env, "--adaptive-strategy", "bogus").exit_code == 2
