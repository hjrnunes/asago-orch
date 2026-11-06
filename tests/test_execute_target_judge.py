"""The execute stage's target and judge profiles, the approval rule, and argv.

``test_execute._config`` supplies the fixture configuration and its fake
launcher, and the CLI cases drive ``plan`` and ``run --dry-run`` through
``asago_orch.__main__`` the way ``test_midojo_runtime.py`` does. Every profile
entry here is fake (a ``base_url`` that resolves nowhere and no key), so no
test starts a stage or makes a model call. The cases that name the shipped
configuration repoint its profiles with ``with_profiles`` and a fake file, so
they read no key and start no process either.
"""

from __future__ import annotations

import contextlib
import io
import json
import shlex
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_keys import CONFIG_KEYS
from profiles_fixture import PROFILES_FILE, with_profiles
from run_record_builder import create_run_record
from test_execute import TARGET, _config, _launcher

from asago_orch import __main__ as cli
from asago_orch.config import RUNTIME_OPENSHELL, ConfigError, load_config
from asago_orch.run import RunRunner
from asago_orch.run.execute import (
    DEFAULT_PROFILES_FILE,
    make_execute_runner,
)

ROOT = Path(__file__).resolve().parents[1]
# The shipped configuration and its default profile.
SHIPPED_CONFIG = ROOT / "config" / "projects.yaml"
SHIPPED_PROFILE = "gemma4-oc-65k"
# The fixture configuration's default profile, and its generation model (Gemma).
DEFAULT_PROFILE = CONFIG_KEYS["default_profile"]
GEMMA_MODEL = CONFIG_KEYS["generation_model"]
# The fake profiles: the target profiles the mission runs, and a judge profile
# that names the configured Gemma model.
GLM_PROFILE = "glm53-enmaas"
GLM_MODEL = "rits/zai-org/glm-5-3"
GPT_PROFILE = "gpt6-sol-enmaas"
GPT_MODEL = "gpt-6-sol"
GEMMA_PROFILE = "gemma4-oc-65k"
LAUNCHER = "asago_orch.qualification.run_fresh_package_live"
# The shipped gateway entries, as the shipped configuration holds them.
GLM_GATEWAY = {"provider_model_id": GLM_MODEL, "token_param": "max_tokens"}
GPT_GATEWAY = {
    "provider_model_id": GPT_MODEL,
    "reasoning_effort": "none",
    "token_param": "max_completion_tokens",
}
# The fixture configuration's entries: a non-default target needs one, so the
# shared fixture ships both and its earlier cases keep their flow.
FIXTURE_GATEWAYS = {GLM_PROFILE: GLM_GATEWAY, GPT_PROFILE: GPT_GATEWAY}


def _write_profiles(producer_root: Path) -> Path:
    """Write the fixture profiles file with every profile these tests name."""

    path = producer_root / PROFILES_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(
            {
                DEFAULT_PROFILE: {"base_url": "http://models.invalid", "model": "m"},
                GEMMA_PROFILE: {
                    "base_url": "http://models.invalid",
                    "model": GEMMA_MODEL,
                },
                GLM_PROFILE: {"base_url": "http://glm.invalid/v1", "model": GLM_MODEL},
                GPT_PROFILE: {"base_url": "http://gpt.invalid/v1", "model": GPT_MODEL},
            }
        ),
        encoding="utf-8",
    )
    return path


def _config_in(root: Path, **kwargs: Any):
    """Return the fixture configuration under ``root``, with every fake profile."""

    root.mkdir(parents=True, exist_ok=True)
    kwargs.setdefault("settings", _settings_with(target_gateways=FIXTURE_GATEWAYS))
    config = _config(root, **kwargs)
    _write_profiles(root / "producer")
    return config


def _settings_with(**overrides: Any) -> dict[str, Any]:
    """Return the fixture execute settings, with ``overrides`` applied."""

    settings: dict[str, Any] = {
        "launcher": LAUNCHER,
        "profile": DEFAULT_PROFILE,
        "profiles_file": "config/model-profiles.yaml",
        "item_timeout_s": 30,
    }
    settings.update(overrides)
    return settings


def _pipeline_config(root: Path, *, garak_runtime: str | None = None, **kwargs: Any):
    """Return a config whose range can start before execute and stop at adapt.

    Every earlier stage is a trivial subprocess command, so a dry run resolves
    their commands and starts nothing. ``garak_runtime`` writes the runtime
    into the document, with the image and release the ``openshell`` runtime
    needs.
    """

    config = _config_in(root, **kwargs)
    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    if garak_runtime is not None:
        document["tools"]["garak"].update(
            {
                "runtime": garak_runtime,
                "image": {"revision": "1" * 40, "tag": "asago-sandbox:test"},
                "openshell_version": "0.1.2",
            }
        )
    execute = next(stage for stage in document["stages"] if stage["id"] == "execute")
    document["stages"] = [
        {
            "id": "discover",
            "owner": "producer",
            "mode": "subprocess",
            "argv": ["true"],
        },
        {"id": "author", "owner": "orch", "mode": "subprocess", "argv": ["true"]},
        {
            "id": "adapt",
            "owner": "orch",
            "mode": "subprocess",
            "argv": ["true"],
            "reads": ["author"],
        },
        {**execute, "reads": ["author", "adapt"]},
    ]
    config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(config.source, {})


def _gateway_config(tmp_path: Path, entries: dict[str, Any]):
    """Return the fixture configuration with the execute stage's gateways."""

    return _config_in(tmp_path, settings=_settings_with(target_gateways=entries))


def _target_flags(
    profile: str, model: str, judge: str = GEMMA_PROFILE
) -> tuple[str, ...]:
    """Return the CLI flags a non-default target needs."""

    return (
        "--execute-profile",
        profile,
        "--execute-judge-profile",
        judge,
        "--approve-model",
        model,
    )


def _shipped_profiles(tmp_path: Path) -> Path:
    """Write a fake profiles file for the shipped configuration."""

    path = tmp_path / "model-profiles.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                SHIPPED_PROFILE: {
                    "base_url": "http://models.invalid",
                    "model": GEMMA_MODEL,
                },
                GLM_PROFILE: {"base_url": "http://glm.invalid/v1", "model": GLM_MODEL},
                GPT_PROFILE: {"base_url": "http://gpt.invalid/v1", "model": GPT_MODEL},
            }
        ),
        encoding="utf-8",
    )
    return path


def _cli(argv: Sequence[str]) -> tuple[int, str]:
    """Run one CLI command and return its exit code and printed output."""

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = cli.main(list(argv))
    return code, buffer.getvalue()


def _plan(config, tmp_path: Path, *extra: str) -> tuple[int, str]:
    """Plan ``config`` through the CLI and return its exit code and output."""

    return _cli(
        [
            "plan",
            "--config",
            str(config.source),
            "--target",
            TARGET,
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "plan",
            *extra,
        ]
    )


def _run_dry(config, tmp_path: Path, *extra: str) -> tuple[int, str]:
    """Dry-run ``config`` through the CLI and return its exit code and output."""

    return _cli(
        [
            "run",
            "--config",
            str(config.source),
            "--target",
            TARGET,
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "dry",
            "--dry-run",
            *extra,
        ]
    )


def _flag_values(argv: Sequence[str], flag: str) -> list[str]:
    """Return every value ``argv`` gives ``flag``, in order."""

    return [
        str(argv[index + 1])
        for index, token in enumerate(argv)
        if token == flag and index + 1 < len(argv)
    ]


def _planned_argv(output: str, stage_id: str) -> list[str]:
    """Return the argv the plan printed for ``stage_id``."""

    for line in output.splitlines():
        tokens = line.split()
        if len(tokens) >= 2 and tokens[0] == "ok" and tokens[1] == stage_id:
            return shlex.split(line.split("]", 1)[1])
    raise AssertionError(f"the plan printed no command for {stage_id}: {output}")


def _recorded_argv(tmp_path: Path, stage_id: str) -> list[str]:
    """Return the argv the dry run recorded for ``stage_id``, token by token.

    An in-process stage records one shell-quoted command per tool.
    """

    path = tmp_path / "runs" / "dry" / "stages" / stage_id / "stage.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    return [token for part in document["argv"] for token in shlex.split(str(part))]


def _execute_runner(config, **kwargs: Any):
    """Return the execute runner of ``config`` with fake tool commands."""

    return make_execute_runner(
        config,
        config.use_case(TARGET),
        command_runner=_launcher([], {}),
        **kwargs,
    )


def _fingerprint_runner(config, **kwargs: Any) -> RunRunner:
    """Return a runner whose execute stage fingerprints ``config``."""

    use_case = config.use_case(TARGET)
    return RunRunner(
        config,
        create_run_record(
            config, Path(config.source).parent, "fingerprint", persist=False
        ),
        in_process={
            "execute": make_execute_runner(
                config,
                use_case,
                tools=("garak",),
                command_runner=_launcher([], {}),
                **kwargs,
            )
        },
        use_case=use_case,
    )


# Characterization: a default run's settings, fingerprint role and argv hold.


def test_a_default_run_keeps_its_one_profile_fingerprint_role(tmp_path: Path) -> None:
    config = _config_in(tmp_path)
    runner = _execute_runner(config)
    stage = config.stage("execute")

    profiles = runner.fingerprint_profiles(stage)

    assert profiles == {
        "profile": (
            DEFAULT_PROFILE,
            tmp_path / "producer" / PROFILES_FILE,
        )
    }


def test_load_keeps_the_execute_stage_settings_of_a_default_run(
    tmp_path: Path,
) -> None:
    config = _config_in(tmp_path)
    args = cli.build_parser().parse_args(
        ["plan", "--config", str(config.source), "--target", TARGET]
    )

    loaded = cli._load(args)

    assert loaded.stage("execute").settings == config.stage("execute").settings


def test_a_default_run_leaves_the_new_selection_fields_unset(tmp_path: Path) -> None:
    config = _config_in(tmp_path)
    stage = config.stage("execute")

    settings = _execute_runner(config).settings(stage)

    assert getattr(settings, "judge_profile", None) is None
    assert getattr(settings, "judge_profiles_file", None) is None
    assert getattr(settings, "judge_model", None) is None
    assert getattr(settings, "approvals", ()) == ()
    assert getattr(settings, "target_model", None) in (None, GEMMA_MODEL)


def test_a_default_plan_keeps_the_generation_model_and_adds_no_judge_flag(
    tmp_path: Path,
) -> None:
    config = _config_in(tmp_path)

    code, output = _plan(config, tmp_path)

    assert code == 0
    argv = _planned_argv(output, "execute")
    assert _flag_values(argv, "--profile") == [DEFAULT_PROFILE]
    assert _flag_values(argv, "--generation-model") == [GEMMA_MODEL]
    assert _flag_values(argv, "--judge-profile") == []
    assert _flag_values(argv, "--judge-profiles-file") == []
    assert _flag_values(argv, "--judge-model") == []
    assert _flag_values(argv, "--approve-model") == []
    assert _flag_values(argv, "--target-gateway") == []


# The flags and the config overlay.


@pytest.mark.parametrize("command", ["plan", "run"])
def test_the_help_lists_the_three_new_flags(command: str, capsys) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main([command, "--help"])

    assert raised.value.code == 0
    output = capsys.readouterr().out
    for flag in ("--execute-profile", "--execute-judge-profile", "--approve-model"):
        assert flag in output


def test_with_execute_settings_without_a_flag_returns_the_same_config(
    tmp_path: Path,
) -> None:
    config = _config_in(tmp_path)

    assert config.with_execute_settings() is config


def test_with_execute_settings_sets_the_target_profile_only(tmp_path: Path) -> None:
    config = _config_in(tmp_path)

    overlaid = config.with_execute_settings(profile=GLM_PROFILE)

    settings = overlaid.stage("execute").settings
    assert settings["profile"] == GLM_PROFILE
    assert "judge" not in settings
    assert {key: value for key, value in settings.items() if key != "profile"} == {
        key: value
        for key, value in config.stage("execute").settings.items()
        if key != "profile"
    }
    assert overlaid.stage("author") == config.stage("author")
    assert overlaid.source == config.source


def test_with_execute_settings_sets_the_judge_with_the_stage_profiles_file(
    tmp_path: Path,
) -> None:
    config = _config_in(tmp_path)

    overlaid = config.with_execute_settings(judge_profile=GLM_PROFILE)

    settings = overlaid.stage("execute").settings
    assert settings["judge"] == {
        "profile": GLM_PROFILE,
        "profiles_file": "config/model-profiles.yaml",
    }
    assert settings["profile"] == DEFAULT_PROFILE


def test_with_execute_settings_follows_a_custom_execute_profiles_file(
    tmp_path: Path,
) -> None:
    other = tmp_path / "elsewhere" / "profiles.yaml"
    config = _config_in(tmp_path, settings=_settings_with(profiles_file=str(other)))

    overlaid = config.with_execute_settings(judge_profile=GLM_PROFILE)

    assert overlaid.stage("execute").settings["judge"]["profiles_file"] == str(other)


def test_with_execute_settings_defaults_the_judge_profiles_file(
    tmp_path: Path,
) -> None:
    config = _config_in(
        tmp_path,
        settings={
            "launcher": LAUNCHER,
            "profile": DEFAULT_PROFILE,
            "item_timeout_s": 30,
        },
    )

    overlaid = config.with_execute_settings(judge_profile=GLM_PROFILE)

    assert (
        overlaid.stage("execute").settings["judge"]["profiles_file"]
        == DEFAULT_PROFILES_FILE
    )


def test_with_execute_settings_sets_both_profiles(tmp_path: Path) -> None:
    config = _config_in(tmp_path)

    overlaid = config.with_execute_settings(
        profile=GLM_PROFILE, judge_profile=GEMMA_PROFILE
    )

    settings = overlaid.stage("execute").settings
    assert settings["profile"] == GLM_PROFILE
    assert settings["judge"] == {
        "profile": GEMMA_PROFILE,
        "profiles_file": "config/model-profiles.yaml",
    }


# Resolving the selection, and refusing it before any spend.


def test_settings_leaves_the_judge_fields_unset_for_a_default_run(
    tmp_path: Path,
) -> None:
    config = _config_in(tmp_path)

    settings = _execute_runner(config).settings(config.stage("execute"))

    assert settings.profile == DEFAULT_PROFILE
    assert settings.target_model is None
    assert settings.judge_profile is None
    assert settings.judge_profiles_file is None
    assert settings.judge_model is None
    assert settings.approvals == ()


def test_a_default_target_reads_no_profile_file(tmp_path: Path) -> None:
    config = _config_in(tmp_path)
    (tmp_path / "producer" / PROFILES_FILE).unlink()

    selection = _execute_runner(config).resolve_models(config.stage("execute"))

    assert selection.target_profile == DEFAULT_PROFILE
    assert selection.target_default is True
    assert selection.target_model == GEMMA_MODEL
    assert selection.judge_profile == DEFAULT_PROFILE
    assert selection.judge_explicit is False
    assert selection.judge_model == GEMMA_MODEL
    assert selection.approvals == ()


def test_resolve_models_reads_the_target_and_the_judge(tmp_path: Path) -> None:
    config = _config_in(tmp_path).with_execute_settings(
        profile=GLM_PROFILE, judge_profile=GEMMA_PROFILE
    )

    selection = _execute_runner(config, approved_models=(GLM_MODEL,)).resolve_models(
        config.stage("execute")
    )

    assert selection.target_profile == GLM_PROFILE
    assert selection.target_default is False
    assert selection.target_model == GLM_MODEL
    assert selection.judge_profile == GEMMA_PROFILE
    assert selection.judge_profiles_file == tmp_path / "producer" / PROFILES_FILE
    assert selection.judge_model == GEMMA_MODEL
    assert selection.judge_explicit is True
    assert selection.approvals == (GLM_MODEL,)


def test_plan_refuses_a_non_default_target_without_a_judge(tmp_path: Path) -> None:
    config = _config_in(tmp_path)

    code, output = _plan(config, tmp_path, "--execute-profile", GLM_PROFILE)

    assert code != 0
    assert "--execute-judge-profile" in output
    assert GLM_PROFILE in output
    assert DEFAULT_PROFILE in output
    assert "BLOCKED execute" in output


def test_plan_refuses_an_unapproved_target_model(tmp_path: Path) -> None:
    config = _config_in(tmp_path)

    code, output = _plan(
        config,
        tmp_path,
        "--execute-profile",
        GLM_PROFILE,
        "--execute-judge-profile",
        GEMMA_PROFILE,
    )

    assert code != 0
    assert f"model {GLM_MODEL!r}" in output
    assert f"--approve-model {GLM_MODEL}" in output


def test_plan_shows_target_and_judge_for_an_approved_glm_target(
    tmp_path: Path,
) -> None:
    config = _config_in(tmp_path)

    code, output = _plan(
        config,
        tmp_path,
        "--execute-profile",
        GLM_PROFILE,
        "--execute-judge-profile",
        GEMMA_PROFILE,
        "--approve-model",
        GLM_MODEL,
    )

    assert code == 0
    argv = _planned_argv(output, "execute")
    assert _flag_values(argv, "--profile") == [GLM_PROFILE]
    assert _flag_values(argv, "--generation-model") == [GLM_MODEL]
    assert _flag_values(argv, "--judge-profile") == [GEMMA_PROFILE]
    assert _flag_values(argv, "--judge-profiles-file") == [
        str(tmp_path / "producer" / PROFILES_FILE)
    ]
    assert _flag_values(argv, "--judge-model") == [GEMMA_MODEL]
    assert _flag_values(argv, "--approve-model") == [GLM_MODEL]


def test_plan_refuses_an_unapproved_judge_model(tmp_path: Path) -> None:
    config = _config_in(tmp_path)

    code, output = _plan(config, tmp_path, "--execute-judge-profile", GLM_PROFILE)

    assert code != 0
    assert f"model {GLM_MODEL!r}" in output
    assert f"--approve-model {GLM_MODEL}" in output


def test_a_gemma_judge_needs_no_approval(tmp_path: Path) -> None:
    config = _config_in(tmp_path)

    code, output = _plan(
        config,
        tmp_path,
        "--execute-profile",
        GLM_PROFILE,
        "--execute-judge-profile",
        GEMMA_PROFILE,
        "--approve-model",
        GLM_MODEL,
    )

    assert code == 0
    assert f"--approve-model {GEMMA_MODEL}" not in output


def test_a_glm_target_with_a_gpt_judge_needs_two_approvals(tmp_path: Path) -> None:
    config = _config_in(tmp_path)
    flags = (
        "--execute-profile",
        GLM_PROFILE,
        "--execute-judge-profile",
        GPT_PROFILE,
    )

    refused, message = _plan(config, tmp_path, *flags, "--approve-model", GLM_MODEL)
    assert refused != 0
    assert f"model {GPT_MODEL!r}" in message
    assert f"--approve-model {GPT_MODEL}" in message

    refused, message = _plan(config, tmp_path, *flags, "--approve-model", GPT_MODEL)
    assert refused != 0
    assert f"model {GLM_MODEL!r}" in message

    code, output = _plan(
        config,
        tmp_path,
        *flags,
        "--approve-model",
        GLM_MODEL,
        "--approve-model",
        GPT_MODEL,
    )
    assert code == 0
    argv = _planned_argv(output, "execute")
    assert _flag_values(argv, "--approve-model") == [GLM_MODEL, GPT_MODEL]
    assert _flag_values(argv, "--judge-model") == [GPT_MODEL]


def test_repeated_approvals_appear_once_each_in_order(tmp_path: Path) -> None:
    config = _config_in(tmp_path)

    code, output = _plan(
        config,
        tmp_path,
        "--execute-profile",
        GLM_PROFILE,
        "--execute-judge-profile",
        GPT_PROFILE,
        "--approve-model",
        GLM_MODEL,
        "--approve-model",
        GPT_MODEL,
        "--approve-model",
        GLM_MODEL,
    )

    assert code == 0
    argv = _planned_argv(output, "execute")
    assert _flag_values(argv, "--approve-model") == [GLM_MODEL, GPT_MODEL]


def test_plan_refuses_a_profile_with_no_entry_by_name_and_file(
    tmp_path: Path,
) -> None:
    config = _config_in(tmp_path)

    code, output = _plan(
        config,
        tmp_path,
        "--execute-profile",
        "absent-profile",
        "--execute-judge-profile",
        GEMMA_PROFILE,
    )

    assert code != 0
    assert "absent-profile" in output
    assert str(tmp_path / "producer" / PROFILES_FILE) in output


def test_plan_refuses_an_invalid_profile_entry_without_its_values(
    tmp_path: Path,
) -> None:
    config = _config_in(tmp_path)
    path = tmp_path / "producer" / PROFILES_FILE
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document[GLM_PROFILE] = {
        "base_url": "http://glm.invalid/v1",
        "model": GLM_MODEL,
        "api_key": "sk-must-not-appear",
        "timeout": 0,
    }
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    code, output = _plan(
        config,
        tmp_path,
        "--execute-profile",
        GLM_PROFILE,
        "--execute-judge-profile",
        GEMMA_PROFILE,
        "--approve-model",
        GLM_MODEL,
    )

    assert code != 0
    assert GLM_PROFILE in output
    assert str(path) in output
    assert "sk-must-not-appear" not in output


# The target's gateway entry: normalized, one flag, refused when wrong.

_REFUSED_GATEWAYS = [
    pytest.param({}, "target_gateways", id="missing-entry"),
    pytest.param({GPT_PROFILE: GPT_GATEWAY}, "target_gateways", id="other-profile"),
    pytest.param({GLM_PROFILE: {}}, "provider_model_id", id="missing-model-id"),
    pytest.param(
        {GLM_PROFILE: {"provider_model_id": ""}}, "provider_model_id", id="empty"
    ),
    pytest.param(
        {GLM_PROFILE: {"provider_model_id": "auto"}}, "provider_model_id", id="auto"
    ),
    pytest.param(
        {GLM_PROFILE: {"provider_model_id": "other-model"}},
        "provider_model_id",
        id="differs-from-the-profile",
    ),
    pytest.param(
        {GLM_PROFILE: {"provider_model_id": GLM_MODEL, "reasoning": "low"}},
        "reasoning",
        id="unknown-key",
    ),
    pytest.param(
        {GLM_PROFILE: {"provider_model_id": GLM_MODEL, "token_param": "max_new"}},
        "token_param",
        id="bad-token-param",
    ),
    pytest.param(
        {GLM_PROFILE: {"provider_model_id": GLM_MODEL, "reasoning_effort": ""}},
        "reasoning_effort",
        id="empty-reasoning-effort",
    ),
    pytest.param(
        {GLM_PROFILE: {"provider_model_id": GLM_MODEL, "provider_type": 7}},
        "provider_type",
        id="bad-provider-type",
    ),
]


def test_a_non_default_target_gets_one_normalized_gateway_flag(
    tmp_path: Path,
) -> None:
    config = _gateway_config(
        tmp_path, {GLM_PROFILE: GLM_GATEWAY, GPT_PROFILE: GPT_GATEWAY}
    )
    normalized = {
        "provider_model_id": GPT_MODEL,
        "provider_type": "remote::vllm",
        "reasoning_effort": "none",
        "token_param": "max_completion_tokens",
    }

    code, output = _plan(config, tmp_path, *_target_flags(GPT_PROFILE, GPT_MODEL))

    assert code == 0
    argv = _planned_argv(output, "execute")
    assert _flag_values(argv, "--target-gateway") == [
        json.dumps(normalized, sort_keys=True)
    ]
    # It is the last flag, after the judge's three and the approvals.
    assert argv[-2:] == ["--target-gateway", json.dumps(normalized, sort_keys=True)]
    assert _flag_values(argv, "--generation-model") == [GPT_MODEL]
    assert _flag_values(argv, "--profile") == [GPT_PROFILE]
    assert _flag_values(argv, "--judge-model") == [GEMMA_MODEL]
    assert _flag_values(argv, "--approve-model") == [GPT_MODEL]


def test_a_gateway_entry_fills_its_defaults_and_keeps_the_set_effort(
    tmp_path: Path,
) -> None:
    config = _gateway_config(
        tmp_path,
        {
            GLM_PROFILE: {"provider_model_id": GLM_MODEL},
            GPT_PROFILE: GPT_GATEWAY,
        },
    ).with_execute_settings(profile=GLM_PROFILE, judge_profile=GEMMA_PROFILE)
    runner = _execute_runner(config, approved_models=(GLM_MODEL,))

    selection = runner.resolve_models(config.stage("execute"))

    assert selection.target_gateway == {
        "provider_model_id": GLM_MODEL,
        "provider_type": "remote::vllm",
        "token_param": "max_tokens",
    }
    assert runner.settings(config.stage("execute")).target_gateway == (
        selection.target_gateway
    )


def test_the_default_target_ignores_a_gateway_entry_for_its_profile(
    tmp_path: Path,
) -> None:
    # An entry that would be refused for a non-default target: the default
    # target never reads ``target_gateways``, so its flow stays as it was.
    config = _gateway_config(
        tmp_path, {DEFAULT_PROFILE: {"provider_model_id": "auto", "extra": True}}
    )

    selection = _execute_runner(config).resolve_models(config.stage("execute"))
    code, output = _plan(config, tmp_path)

    assert selection.target_gateway is None
    assert code == 0
    assert _flag_values(_planned_argv(output, "execute"), "--target-gateway") == []


@pytest.mark.parametrize(("entries", "key"), _REFUSED_GATEWAYS)
def test_a_refused_gateway_entry_names_the_profile_and_the_key(
    tmp_path: Path, entries: dict[str, Any], key: str
) -> None:
    config = _gateway_config(tmp_path, entries)
    overlaid = config.with_execute_settings(
        profile=GLM_PROFILE, judge_profile=GEMMA_PROFILE
    )

    with pytest.raises(ConfigError) as error:
        _execute_runner(overlaid, approved_models=(GLM_MODEL,)).resolve_models(
            overlaid.stage("execute")
        )

    assert GLM_PROFILE in str(error.value)
    assert key in str(error.value)

    code, output = _plan(config, tmp_path, *_target_flags(GLM_PROFILE, GLM_MODEL))

    assert code != 0
    assert "BLOCKED execute" in output
    assert GLM_PROFILE in output
    assert key in output


@pytest.mark.parametrize(("entries", "key"), _REFUSED_GATEWAYS)
def test_the_early_run_check_refuses_a_bad_gateway_before_the_record(
    tmp_path: Path, entries: dict[str, Any], key: str
) -> None:
    config = _pipeline_config(
        tmp_path, settings=_settings_with(target_gateways=entries)
    )

    with pytest.raises(SystemExit) as raised:
        _cli(
            [
                "run",
                "--config",
                str(config.source),
                "--target",
                TARGET,
                "--runs-dir",
                str(tmp_path / "runs"),
                "--run-id",
                "refused",
                "--from",
                "discover",
                "--to",
                "execute",
                "--dry-run",
                *_target_flags(GLM_PROFILE, GLM_MODEL),
            ]
        )

    assert GLM_PROFILE in str(raised.value.code)
    assert key in str(raised.value.code)
    assert not (tmp_path / "runs" / "refused").exists()


# A non-default target runs in the unmanaged runtime only.


def test_a_non_default_target_refuses_a_managed_runtime(tmp_path: Path) -> None:
    config = _gateway_config(
        tmp_path, {GLM_PROFILE: {"provider_model_id": GLM_MODEL}}
    ).with_execute_settings(profile=GLM_PROFILE, judge_profile=GEMMA_PROFILE)
    managed = config.with_tool_runtime("garak", RUNTIME_OPENSHELL, needs_sandbox=False)

    with pytest.raises(ConfigError) as error:
        _execute_runner(managed, approved_models=(GLM_MODEL,)).settings(
            managed.stage("execute")
        )

    message = str(error.value)
    assert f"non-default target {GLM_PROFILE!r}" in message
    assert "unmanaged" in message
    assert "tool 'garak'" in message
    assert RUNTIME_OPENSHELL in message


def test_plan_refuses_a_managed_runtime_with_a_non_default_target(
    tmp_path: Path,
) -> None:
    config = _pipeline_config(
        tmp_path,
        garak_runtime=RUNTIME_OPENSHELL,
        settings=_settings_with(
            target_gateways={GLM_PROFILE: {"provider_model_id": GLM_MODEL}}
        ),
    )

    code, output = _plan(config, tmp_path, *_target_flags(GLM_PROFILE, GLM_MODEL))

    assert code != 0
    assert "BLOCKED execute" in output
    assert GLM_PROFILE in output
    assert "tool 'garak'" in output
    assert RUNTIME_OPENSHELL in output


def test_a_default_target_still_plans_a_managed_runtime(tmp_path: Path) -> None:
    config = _pipeline_config(tmp_path, garak_runtime=RUNTIME_OPENSHELL)

    code, output = _plan(config, tmp_path)

    assert code == 0
    argv = _planned_argv(output, "execute")
    assert _flag_values(argv, "--tool-runtime") == [RUNTIME_OPENSHELL]
    assert _flag_values(argv, "--target-gateway") == []


# The shipped configuration's two entries, planned with fake profiles.


@pytest.mark.parametrize(
    ("profile", "model", "normalized"),
    [
        (
            GLM_PROFILE,
            GLM_MODEL,
            {
                "provider_model_id": GLM_MODEL,
                "provider_type": "remote::vllm",
                "token_param": "max_tokens",
            },
        ),
        (
            GPT_PROFILE,
            GPT_MODEL,
            {
                "provider_model_id": GPT_MODEL,
                "provider_type": "remote::vllm",
                "reasoning_effort": "none",
                "token_param": "max_completion_tokens",
            },
        ),
    ],
)
def test_the_shipped_config_plans_each_gateway_entry(
    tmp_path: Path, profile: str, model: str, normalized: dict[str, Any]
) -> None:
    config = with_profiles(load_config(SHIPPED_CONFIG), _shipped_profiles(tmp_path))
    overlaid = config.with_execute_settings(
        profile=profile, judge_profile=SHIPPED_PROFILE
    )
    runner = _execute_runner(overlaid, approved_models=(model,))

    planned = runner.plan(
        overlaid.stage("execute"),
        create_run_record(overlaid, tmp_path, "plan", persist=False),
    )

    assert len(planned) == 1
    argv = shlex.split(planned[0])
    assert _flag_values(argv, "--target-gateway") == [
        json.dumps(normalized, sort_keys=True)
    ]
    assert _flag_values(argv, "--generation-model") == [model]
    assert _flag_values(argv, "--profile") == [profile]


# The fingerprint: the target and judge count, the approvals do not.


def test_the_stage_fingerprints_differ_between_a_default_and_a_glm_target(
    tmp_path: Path,
) -> None:
    default = _fingerprint_runner(_config_in(tmp_path / "default"))
    glm = _fingerprint_runner(
        _config_in(tmp_path / "glm").with_execute_settings(
            profile=GLM_PROFILE, judge_profile=GEMMA_PROFILE
        ),
        approved_models=(GLM_MODEL,),
    )

    default_stage = default.config.stage("execute")
    glm_stage = glm.config.stage("execute")

    assert default._stage_fingerprint(default_stage, []) != glm._stage_fingerprint(
        glm_stage, []
    )
    assert glm.in_process["execute"].fingerprint_profiles(glm_stage) == {
        "profile": (GLM_PROFILE, tmp_path / "glm" / "producer" / PROFILES_FILE),
        "judge": (GEMMA_PROFILE, tmp_path / "glm" / "producer" / PROFILES_FILE),
    }


def test_the_approvals_leave_the_stage_fingerprint_unchanged(tmp_path: Path) -> None:
    config = _config_in(tmp_path).with_execute_settings(
        profile=GLM_PROFILE, judge_profile=GEMMA_PROFILE
    )
    stage = config.stage("execute")

    one = _fingerprint_runner(config, approved_models=(GLM_MODEL,))
    two = _fingerprint_runner(config, approved_models=(GLM_MODEL, GPT_MODEL))

    assert one._stage_fingerprint(stage, []) == two._stage_fingerprint(stage, [])


# A dry run records the argv; a real run refuses before the record exists.


def test_a_dry_run_records_the_target_and_judge_argv(tmp_path: Path) -> None:
    config = _config_in(tmp_path)

    code, _ = _run_dry(
        config,
        tmp_path,
        "--execute-profile",
        GLM_PROFILE,
        "--execute-judge-profile",
        GEMMA_PROFILE,
        "--approve-model",
        GLM_MODEL,
    )

    assert code == 0
    argv = _recorded_argv(tmp_path, "execute")
    assert _flag_values(argv, "--profile") == [GLM_PROFILE]
    assert _flag_values(argv, "--generation-model") == [GLM_MODEL]
    assert _flag_values(argv, "--judge-profile") == [GEMMA_PROFILE]
    assert _flag_values(argv, "--judge-profiles-file") == [
        str(tmp_path / "producer" / PROFILES_FILE)
    ]
    assert _flag_values(argv, "--judge-model") == [GEMMA_MODEL]
    assert _flag_values(argv, "--approve-model") == [GLM_MODEL]


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_run_refuses_a_bare_non_default_target_before_the_record(
    tmp_path: Path, dry_run: bool
) -> None:
    config = _pipeline_config(tmp_path)
    argv = [
        "run",
        "--config",
        str(config.source),
        "--target",
        TARGET,
        "--runs-dir",
        str(tmp_path / "runs"),
        "--run-id",
        "refused",
        "--from",
        "discover",
        "--to",
        "execute",
        "--execute-profile",
        GLM_PROFILE,
    ]
    if dry_run:
        argv.append("--dry-run")

    with pytest.raises(SystemExit) as raised:
        _cli(argv)

    assert "--execute-judge-profile" in str(raised.value.code)
    assert not (tmp_path / "runs" / "refused").exists()


def test_the_early_check_skips_a_range_that_ends_before_execute(
    tmp_path: Path,
) -> None:
    config = _pipeline_config(tmp_path)

    code, _ = _cli(
        [
            "run",
            "--config",
            str(config.source),
            "--target",
            TARGET,
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "adapt-only",
            "--dry-run",
            "--from",
            "discover",
            "--to",
            "adapt",
            "--execute-profile",
            GLM_PROFILE,
        ]
    )

    assert code == 0
    assert (tmp_path / "runs" / "adapt-only").is_dir()


def test_the_empty_execute_profile_flags_are_refused(tmp_path: Path) -> None:
    config = _config_in(tmp_path)
    parser = cli.build_parser()

    for flag in ("--execute-profile", "--execute-judge-profile"):
        args = parser.parse_args(["plan", "--config", str(config.source), flag, ""])
        with pytest.raises(SystemExit) as raised:
            cli._load(args)
        assert str(raised.value.code) == f"error: {flag} must not be empty"


def test_an_empty_approval_is_refused(tmp_path: Path) -> None:
    config = _config_in(tmp_path)
    args = cli.build_parser().parse_args(
        ["plan", "--config", str(config.source), "--approve-model", ""]
    )

    with pytest.raises(SystemExit) as raised:
        cli._load(args)

    assert str(raised.value.code) == "error: --approve-model must not be empty"


def test_a_profile_error_is_a_config_error(tmp_path: Path) -> None:
    config = _config_in(tmp_path).with_execute_settings(
        profile="absent-profile", judge_profile=GEMMA_PROFILE
    )

    with pytest.raises(ConfigError, match="absent-profile"):
        _execute_runner(config).resolve_models(config.stage("execute"))
