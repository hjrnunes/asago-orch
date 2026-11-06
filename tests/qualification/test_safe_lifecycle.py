from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from asago_orch.qualification import safe_lifecycle
from asago_orch.qualification.safe_lifecycle import (
    GATEWAY_CONSOLE_ENV,
    TOOL_SESSION_ENV,
    PortInUseError,
    SafeService,
    build_safe_gateway_config,
    cleanup_captured_identities,
    gateway_service,
    load_persisted_identity,
    render_safe_gateway_config,
    scrub_service_log,
    select_free_port,
    start_safe_service,
    stop_safe_service,
    verify_persisted_identity,
)
from asago_orch.yaml_errors import InvalidYAMLError

# The shipped ``safe_gateway_port``.
SAFE_GATEWAY_PORT = 8321
# The run's target, as the gateway config names it.
CONNECTORS = {"klarna": "http://127.0.0.1:18088/sse"}
# The gateway config mini-agents ships at 49f2012 and its default render.
SAFE_GATEWAY_FIXTURE = Path(__file__).parent / "fixtures" / "safe_gateway"
# The orch checkout, whose shipped configuration names the gateway entries.
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_cleanup_signals_only_current_matching_identities() -> None:
    signaled: list[int] = []
    result = cleanup_captured_identities(
        [
            {"pid": 10, "command": "safe", "identity": "a"},
            {"pid": 11, "command": "changed", "identity": "b"},
        ],
        current_identity=lambda pid: (
            {"pid": pid, "command": "safe", "identity": "a"}
            if pid == 10
            else {"pid": pid, "command": "different", "identity": "other"}
        ),
        stop=lambda pid: signaled.append(pid),
    )

    assert signaled == [10]
    assert result["stopped"] == [10]
    assert result["refused"] == [11]


def test_the_gateway_service_runs_the_checkout_s_ogx_on_its_port(
    tmp_path: Path,
) -> None:
    config = tmp_path / "state" / "gateway-safe.yaml"

    bare = gateway_service(tmp_path, gateway_config=config, port=SAFE_GATEWAY_PORT)

    assert bare == SafeService(
        name="gateway",
        port=SAFE_GATEWAY_PORT,
        start=("ogx", "run", str(config), "--insecure"),
        stop=("pid", str(SAFE_GATEWAY_PORT)),
        healthcheck=("port", str(SAFE_GATEWAY_PORT)),
        cwd=str(tmp_path),
        unset_env=GATEWAY_CONSOLE_ENV,
    )
    ogx = tmp_path / ".venv" / "bin" / "ogx"
    ogx.parent.mkdir(parents=True)
    ogx.write_text("")
    moved = gateway_service(tmp_path, gateway_config=config, port=18321)
    assert moved.start == (str(ogx), "run", str(config), "--insecure")
    assert moved.port == 18321


def test_the_gateway_service_refuses_a_port_that_is_not_a_port(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError) as error:
        gateway_service(tmp_path, gateway_config=tmp_path / "g.yaml", port=70000)

    assert str(error.value) == "gateway port must be an integer between 1 and 65535"


_SOURCE_CONNECTORS = """
connectors:
  - connector_id: klarna-safe
    url: http://localhost:8888/sse
  - connector_id: klarna-unsafe
    url: http://localhost:8889/sse
  - connector_id: airbnb-safe
    url: http://localhost:8890/sse
"""


def test_the_gateway_config_names_only_the_run_s_target_and_no_profile_value(
    tmp_path: Path,
) -> None:
    source = tmp_path / "ogx-config.yaml"
    destination = tmp_path / "runtime" / "gateway-safe.yaml"
    source.write_text(
        """
version: 2
server:
  port: 8321
providers:
  inference:
    - config:
        api_token: inline-secret-token
        base_url: ${env.OPENAI_BASE_URL:=http://host.docker.internal:11434/v1}
""".strip()
        + _SOURCE_CONNECTORS,
        encoding="utf-8",
    )

    written = build_safe_gateway_config(
        source,
        destination,
        connectors=CONNECTORS,
        profile_values={
            "base_url": "https://secret.example.invalid/v1",
            "api_key": "test-value-not-persisted",
        },
        gateway_port=SAFE_GATEWAY_PORT,
    )

    assert written == destination
    text = destination.read_text(encoding="utf-8")
    config = yaml.safe_load(text)
    assert config["connectors"] == [
        {"connector_id": "klarna", "url": "http://127.0.0.1:18088/sse"}
    ]
    assert "inline-secret-token" not in text
    assert "secret.example.invalid" not in text
    assert "test-value-not-persisted" not in text
    assert config["server"]["port"] == 8321


def test_a_gateway_config_that_is_not_yaml_names_the_file_and_problem(
    tmp_path: Path,
) -> None:
    source = tmp_path / "ogx-config.yaml"
    source.write_text("version: 2\nconnectors: [klarna-safe\n", encoding="utf-8")

    with pytest.raises(InvalidYAMLError) as error:
        render_safe_gateway_config(
            source, gateway_port=SAFE_GATEWAY_PORT, connectors=CONNECTORS
        )

    assert str(error.value) == (
        f"{source} is not valid YAML: line 3, column 1: expected ',' or ']', "
        "but got '<stream end>' (while parsing a flow sequence)"
    )


def test_safe_gateway_config_renderer_is_read_only_and_matches_builder(
    tmp_path: Path,
) -> None:
    source = tmp_path / "ogx-config.yaml"
    destination = tmp_path / "runtime" / "gateway-safe.yaml"
    source.write_text("server:\n  port: 8321" + _SOURCE_CONNECTORS, encoding="utf-8")

    rendered = render_safe_gateway_config(
        source, gateway_port=SAFE_GATEWAY_PORT, connectors=CONNECTORS
    )

    assert not destination.exists()
    built = build_safe_gateway_config(
        source, destination, gateway_port=SAFE_GATEWAY_PORT, connectors=CONNECTORS
    )
    assert built == destination
    assert destination.read_text(encoding="utf-8") == rendered


def test_safe_gateway_config_uses_the_selected_gateway_port(tmp_path: Path) -> None:
    source = tmp_path / "ogx-config.yaml"
    source.write_text("server:\n  port: 8321" + _SOURCE_CONNECTORS, encoding="utf-8")

    config = yaml.safe_load(
        render_safe_gateway_config(source, gateway_port=18021, connectors=CONNECTORS)
    )

    assert config["server"]["port"] == 18021
    assert config["connectors"] == [
        {"connector_id": "klarna", "url": "http://127.0.0.1:18088/sse"}
    ]


def test_select_free_port_stays_below_the_ephemeral_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(safe_lifecycle.FREE_PORT_RANGE_ENV, raising=False)
    low, high = safe_lifecycle.FREE_PORT_RANGE

    assert (low, high) == (20000, 32767)
    assert low <= select_free_port() <= high


def test_select_free_port_skips_excluded_and_busy_candidates() -> None:
    busy = {40001}

    port = select_free_port(
        excluded={40000},
        port_range=(40000, 40002),
        available=lambda candidate: candidate not in busy,
    )

    assert port == 40002


def test_select_free_port_fails_when_the_range_has_no_free_port() -> None:
    with pytest.raises(RuntimeError, match="no free port in 40000-40001"):
        select_free_port(port_range=(40000, 40001), available=lambda _port: False)


@pytest.mark.parametrize("server", ["port: 8321", "port: 8321\n  host: 0.0.0.0"])
def test_safe_gateway_config_binds_loopback_only(tmp_path: Path, server: str) -> None:
    source = tmp_path / "ogx-config.yaml"
    source.write_text(f"server:\n  {server}" + _SOURCE_CONNECTORS, encoding="utf-8")

    config = yaml.safe_load(
        render_safe_gateway_config(
            source, gateway_port=SAFE_GATEWAY_PORT, connectors=CONNECTORS
        )
    )

    assert config["server"] == {"port": SAFE_GATEWAY_PORT, "host": "127.0.0.1"}


def test_the_default_render_of_the_pinned_gateway_config_is_byte_identical() -> None:
    rendered = render_safe_gateway_config(
        SAFE_GATEWAY_FIXTURE / "ogx-config.yaml",
        gateway_port=SAFE_GATEWAY_PORT,
        connectors=CONNECTORS,
    )

    golden = (SAFE_GATEWAY_FIXTURE / "rendered-default.yaml").read_bytes()
    assert rendered.encode("utf-8") == golden


def _rendered_fixture(**entry: Any) -> dict[str, Any]:
    return yaml.safe_load(
        render_safe_gateway_config(
            SAFE_GATEWAY_FIXTURE / "ogx-config.yaml",
            gateway_port=SAFE_GATEWAY_PORT,
            connectors=CONNECTORS,
            **entry,
        )
    )


def _gateway_identity(config: dict[str, Any]) -> tuple[Any, Any]:
    return (
        config["providers"]["inference"][0]["provider_type"],
        config["registered_resources"]["models"][0]["provider_model_id"],
    )


def test_a_target_gateway_value_of_none_leaves_every_file_value_in_place() -> None:
    assert (
        _rendered_fixture(provider_type=None, provider_model_id=None)
        == _rendered_fixture()
    )


@pytest.mark.parametrize(
    ("provider_type", "provider_model_id"),
    [
        ("remote::vllm", "rits/zai-org/glm-5-3"),
        ("remote::vllm", "gpt-6-sol"),
        ("remote::openai", "gpt-6-sol"),
    ],
)
def test_a_target_gateway_replaces_only_the_provider_type_and_model(
    provider_type: str, provider_model_id: str
) -> None:
    default = _rendered_fixture()

    overridden = _rendered_fixture(
        provider_type=provider_type, provider_model_id=provider_model_id
    )

    assert _gateway_identity(overridden) == (provider_type, provider_model_id)
    default["providers"]["inference"][0]["provider_type"] = provider_type
    default["registered_resources"]["models"][0]["provider_model_id"] = (
        provider_model_id
    )
    assert overridden == default


def test_the_shipped_gateway_entries_render_their_provider_and_model() -> None:
    document = yaml.safe_load(
        (REPO_ROOT / "config" / "projects.yaml").read_text(encoding="utf-8")
    )
    execute = next(stage for stage in document["stages"] if stage["id"] == "execute")
    entries = execute["settings"]["target_gateways"]

    assert set(entries) == {"glm53-enmaas", "gpt6-sol-enmaas"}
    for profile, model in (
        ("glm53-enmaas", "rits/zai-org/glm-5-3"),
        ("gpt6-sol-enmaas", "gpt-6-sol"),
    ):
        entry = entries[profile]
        assert entry["provider_model_id"] == model
        rendered = _rendered_fixture(
            provider_type=entry.get("provider_type", "remote::vllm"),
            provider_model_id=entry["provider_model_id"],
        )
        assert _gateway_identity(rendered) == ("remote::vllm", model)


@pytest.mark.parametrize(
    ("parent", "key", "entry", "message"),
    [
        (
            "providers",
            "inference",
            {"provider_type": "remote::openai"},
            "providers.inference must name exactly one inference provider",
        ),
        (
            "registered_resources",
            "models",
            {"provider_model_id": "gpt-6-sol"},
            "registered_resources.models must name exactly one registered model",
        ),
    ],
)
def test_a_target_gateway_is_refused_by_a_config_with_two_inference_providers_or_models(
    tmp_path: Path,
    parent: str,
    key: str,
    entry: dict[str, str],
    message: str,
) -> None:
    config = yaml.safe_load(
        (SAFE_GATEWAY_FIXTURE / "ogx-config.yaml").read_text(encoding="utf-8")
    )
    config[parent][key] = [*config[parent][key], dict(config[parent][key][0])]
    source = tmp_path / "ogx-config.yaml"
    source.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        render_safe_gateway_config(
            source, gateway_port=SAFE_GATEWAY_PORT, connectors=CONNECTORS, **entry
        )


def test_start_safe_service_persists_captured_identity_without_environment(
    tmp_path: Path,
) -> None:
    class FakeProcess:
        pid = 4321

    calls: list[dict[str, object]] = []

    def fake_popen(command, **kwargs):
        calls.append({"command": command, **kwargs})
        return FakeProcess()

    result = start_safe_service(
        SafeService(
            name="klarna",
            port=8888,
            start=("python", "-m", "mini_agents", "--port", "8888"),
            stop=("identity",),
        ),
        popen=fake_popen,
        identity=lambda pid: {
            "pid": pid,
            "command": "python -m mini_agents --port 8888",
            "owner": "tester",
        },
        state_dir=tmp_path,
        environment={"OPENAI_API_KEY": "test-value-not-persisted"},
        port_probe=lambda _port: True,
    )

    identity_path = Path(result["identity_path"])
    assert identity_path.is_file()
    persisted = json.loads(identity_path.read_text(encoding="utf-8"))
    assert persisted["pid"] == 4321
    assert persisted["identity"]["owner"] == "tester"
    assert "test-value-not-persisted" not in json.dumps(persisted)
    assert calls[0]["env"]["OPENAI_API_KEY"] == "test-value-not-persisted"


def test_start_safe_service_drops_each_inherited_unset_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeProcess:
        pid = 4321

    environments: list[dict[str, str]] = []

    def fake_popen(_command, **kwargs):
        environments.append(kwargs["env"])
        return FakeProcess()

    monkeypatch.setenv("MINI_AGENTS_STATE_SUMMARY", "1")
    monkeypatch.setenv("DEMO_KEEP", "kept")
    for index, environment in enumerate((None, {"MINI_AGENTS_STATE_SUMMARY": "1"})):
        start_safe_service(
            SafeService(
                name="klarna",
                port=8888,
                start=("python", "-m", "mini_agents", "--port", "8888"),
                stop=("identity",),
                unset_env=("MINI_AGENTS_STATE_SUMMARY",),
            ),
            popen=fake_popen,
            identity=lambda pid: {"pid": pid, "command": "python", "owner": "t"},
            state_dir=tmp_path / str(index),
            environment=environment,
            port_probe=lambda _port: True,
        )

    assert "MINI_AGENTS_STATE_SUMMARY" not in environments[0]
    assert environments[0]["DEMO_KEEP"] == "kept"
    assert environments[0]["PATH"] == os.environ["PATH"]
    assert environments[1]["MINI_AGENTS_STATE_SUMMARY"] == "1"


def test_the_gateway_child_never_inherits_a_console_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forced terminal folds the access log at 80 columns and hides it.

    The gateway's logger treats the redirected log as a terminal when
    ``FORCE_COLOR`` (or ``TTY_COMPATIBLE=1``) is set, Rich then folds an
    access line over two lines, and gateway accounting counts nothing.
    """

    class FakeProcess:
        pid = 4321

    environments: list[dict[str, str]] = []

    def fake_popen(_command, **kwargs):
        environments.append(kwargs["env"])
        return FakeProcess()

    for name in GATEWAY_CONSOLE_ENV:
        monkeypatch.setenv(name, "1")
    monkeypatch.setenv("DEMO_KEEP", "kept")
    service = gateway_service(
        tmp_path,
        gateway_config=tmp_path / "state" / "gateway-safe.yaml",
        port=18321,
    )

    start_safe_service(
        service,
        popen=fake_popen,
        identity=lambda pid: {"pid": pid, "command": "ogx", "owner": "t"},
        state_dir=tmp_path,
        port_probe=lambda _port: True,
    )

    assert set(GATEWAY_CONSOLE_ENV) == {
        "FORCE_COLOR",
        "NO_COLOR",
        "CLICOLOR_FORCE",
        "TTY_COMPATIBLE",
    }
    assert set(GATEWAY_CONSOLE_ENV) <= set(service.unset_env)
    assert not (set(GATEWAY_CONSOLE_ENV) & set(environments[0]))
    assert environments[0]["DEMO_KEEP"] == "kept"


def test_no_service_inherits_a_midojo_session_or_the_real_mcp_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeProcess:
        pid = 4321

    environments: list[dict[str, str]] = []

    def fake_popen(_command, **kwargs):
        environments.append(kwargs["env"])
        return FakeProcess()

    for name in TOOL_SESSION_ENV:
        monkeypatch.setenv(name, "inherited")
    for index, name in enumerate(("gateway", "klarna")):
        start_safe_service(
            SafeService(name=name, port=8888, start=(name,), stop=("pid",)),
            popen=fake_popen,
            identity=lambda pid: {"pid": pid, "command": "python", "owner": "t"},
            state_dir=tmp_path / str(index),
            port_probe=lambda _port: True,
        )

    # A target and its gateway run plain: MiDojo's runner alone holds a session.
    assert set(TOOL_SESSION_ENV) == {
        "MIDOJO_SESSION_TOKEN",
        "MIDOJO_URL",
        "MIDOJO_CONTROL_TOKEN",
        "UPSTREAM_MCP_URL",
        "MCP_SERVER_URL",
    }
    for environment in environments:
        assert not set(TOOL_SESSION_ENV) & set(environment)
        assert environment["PATH"] == os.environ["PATH"]


def test_start_safe_service_rejects_a_busy_port_before_popen(tmp_path: Path) -> None:
    calls: list[object] = []

    with pytest.raises(PortInUseError, match="port_in_use:klarna:8888"):
        start_safe_service(
            SafeService(
                name="klarna",
                port=8888,
                start=("klarna",),
                stop=("pid",),
            ),
            state_dir=tmp_path,
            popen=lambda *_args, **_kwargs: calls.append(True),
            port_probe=lambda _port: False,
        )

    assert calls == []


def test_start_safe_service_uses_one_identity_file_per_service(
    tmp_path: Path,
) -> None:
    class FakeProcess:
        def __init__(self, pid: int) -> None:
            self.pid = pid

    next_pid = iter((4321, 4322))

    def fake_popen(_command, **_kwargs):
        return FakeProcess(next(next_pid))

    def fake_identity(pid: int) -> dict[str, object]:
        return {"pid": pid, "command": "safe", "owner": "tester"}

    for service in (
        SafeService(name="klarna", port=8888, start=("klarna",), stop=("pid",)),
        SafeService(name="airbnb", port=8890, start=("airbnb",), stop=("pid",)),
    ):
        start_safe_service(
            service,
            popen=fake_popen,
            identity=fake_identity,
            state_dir=tmp_path,
            port_probe=lambda _port: True,
        )

    assert (tmp_path / "klarna" / "process-identity.json").is_file()
    assert (tmp_path / "airbnb" / "process-identity.json").is_file()


def test_stop_safe_service_refuses_a_reused_pid(tmp_path: Path) -> None:
    identity_path = tmp_path / "process-identity.json"
    identity_path.write_text(
        json.dumps(
            {
                "schema_version": "safe-service-process-identity-v1",
                "service": "klarna",
                "port": 8888,
                "pid": 4321,
                "identity": {
                    "pid": 4321,
                    "command": "python -m mini_agents --port 8888",
                    "owner": "tester",
                },
            }
        ),
        encoding="utf-8",
    )
    signaled: list[int] = []

    result = stop_safe_service(
        SafeService(
            name="klarna",
            port=8888,
            start=("python", "-m", "mini_agents", "--port", "8888"),
            stop=("identity",),
        ),
        state_dir=tmp_path,
        current_identity=lambda _pid: {
            "pid": 4321,
            "command": "different-process",
            "owner": "tester",
        },
        stop=signaled.append,
    )

    assert result["complete"] is False
    assert result["refused"] == [4321]
    assert signaled == []


def test_start_safe_service_writes_a_private_log_when_asked(tmp_path: Path) -> None:
    class FakeProcess:
        pid = 4321

    calls: list[dict[str, object]] = []

    def fake_popen(command, **kwargs):
        calls.append(kwargs)
        kwargs["stdout"].write(b"gateway started\n")
        return FakeProcess()

    log_path = tmp_path / "gateway" / "service.log"
    result = start_safe_service(
        SafeService(name="gateway", port=8321, start=("ogx",), stop=("pid",)),
        popen=fake_popen,
        identity=lambda pid: {"pid": pid, "command": "ogx", "owner": "tester"},
        state_dir=tmp_path,
        port_probe=lambda _port: True,
        log_path=log_path,
    )

    assert calls[0]["stderr"] == subprocess.STDOUT
    assert log_path.read_bytes() == b"gateway started\n"
    assert stat.S_IMODE(log_path.stat().st_mode) == 0o600
    assert result["log_path"] == str(log_path)


def test_scrub_service_log_replaces_secret_values(tmp_path: Path) -> None:
    log_path = tmp_path / "service.log"
    log_path.write_text(
        "POST http://model.example/v1 failed key=sk-secret-value\n",
        encoding="utf-8",
    )

    assert scrub_service_log(
        log_path, ["http://model.example/v1", "sk-secret-value", "", "ab"]
    )

    assert log_path.read_text(encoding="utf-8") == (
        "POST <redacted> failed key=<redacted>\n"
    )
    assert not scrub_service_log(tmp_path / "missing.log", ["sk-secret-value"])


class _Completed:
    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.returncode = returncode


def test_listener_process_id_reads_the_first_numeric_lsof_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    outputs = iter(["warning\n 4321 \n99\n", "none\n"])

    def fake_run(argv: list[str], **kwargs: object) -> _Completed:
        assert kwargs == {"capture_output": True, "text": True, "check": False}
        calls.append(argv)
        return _Completed(next(outputs))

    monkeypatch.setattr(safe_lifecycle.subprocess, "run", fake_run)

    assert safe_lifecycle.listener_process_id(8888) == 4321
    assert safe_lifecycle.listener_process_id(8890) is None
    assert calls[0] == ["lsof", "-nP", "-iTCP:8888", "-sTCP:LISTEN", "-t"]
    with pytest.raises(ValueError, match="port must be an integer"):
        safe_lifecycle.listener_process_id(0)


def test_listener_process_id_is_none_without_lsof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(*_args: object, **_kwargs: object) -> _Completed:
        raise FileNotFoundError("lsof")

    monkeypatch.setattr(safe_lifecycle.subprocess, "run", missing)

    assert safe_lifecycle.listener_process_id(8888) is None


def _fake_parent_table(
    monkeypatch: pytest.MonkeyPatch, parents: dict[int, str]
) -> list[int]:
    lookups: list[int] = []

    def fake_run(argv: list[str], **_kwargs: object) -> _Completed:
        assert argv[:4] == ["ps", "-o", "ppid=", "-p"]
        pid = int(argv[4])
        lookups.append(pid)
        if parents.get(pid) == "oserror":
            raise OSError("ps failed")
        return _Completed(parents.get(pid, ""))

    monkeypatch.setattr(safe_lifecycle.subprocess, "run", fake_run)
    return lookups


def test_process_is_descendant_walks_parent_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups = _fake_parent_table(
        monkeypatch,
        {
            30: " 20\n",
            20: "10",
            10: "1",
            40: "41",
            41: "40",
            50: "garbage",
            60: "oserror",
        },
    )

    assert safe_lifecycle.process_is_descendant(30, 10) is True
    assert lookups == [30, 20]
    assert safe_lifecycle.process_is_descendant(30, 30) is True
    assert safe_lifecycle.process_is_descendant(30, 1) is True
    assert safe_lifecycle.process_is_descendant(30, 99) is False
    assert safe_lifecycle.process_is_descendant(40, 99) is False
    assert safe_lifecycle.process_is_descendant(50, 99) is False
    assert safe_lifecycle.process_is_descendant(60, 99) is False
    assert safe_lifecycle.process_is_descendant(1, 1) is True


_KLARNA = SafeService(
    name="klarna",
    port=8888,
    start=("python", "-m", "mini_agents", "--port", "8888"),
    stop=("identity",),
)
_STORED_IDENTITY = {
    "pid": 4321,
    "command": "python -m mini_agents --port 8888",
    "owner": "tester",
}


def _write_identity(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        value if isinstance(value, str) else json.dumps(value), encoding="utf-8"
    )


def _stored(**changes: object) -> dict[str, object]:
    stored: dict[str, object] = {
        "schema_version": "safe-service-process-identity-v1",
        "service": "klarna",
        "port": 8888,
        "pid": 4321,
        "identity": dict(_STORED_IDENTITY),
    }
    stored.update(changes)
    return stored


def test_load_persisted_identity_prefers_the_service_file(tmp_path: Path) -> None:
    assert load_persisted_identity(tmp_path, _KLARNA) is None
    assert load_persisted_identity(tmp_path) is None

    _write_identity(tmp_path / "process-identity.json", _stored(pid=1))
    assert load_persisted_identity(tmp_path) == _STORED_IDENTITY
    assert load_persisted_identity(tmp_path, _KLARNA) == _STORED_IDENTITY

    canonical = tmp_path / "klarna" / "process-identity.json"
    _write_identity(canonical, _stored(identity={"pid": 7}))
    assert load_persisted_identity(tmp_path, _KLARNA) == {"pid": 7}


@pytest.mark.parametrize(
    "value",
    [
        "{not json",
        "[1, 2]",
        _stored(service="airbnb"),
        _stored(port=8890),
        _stored(identity="not-a-record"),
    ],
)
def test_load_persisted_identity_rejects_malformed_state(
    tmp_path: Path, value: object
) -> None:
    _write_identity(tmp_path / "klarna" / "process-identity.json", value)

    assert load_persisted_identity(tmp_path, _KLARNA) is None


def test_verify_persisted_identity_reports_each_status(tmp_path: Path) -> None:
    path = tmp_path / "klarna" / "process-identity.json"

    def verify(current: dict[str, object] | None) -> dict[str, object]:
        return verify_persisted_identity(
            _KLARNA, state_dir=tmp_path, current_identity=lambda _pid: current
        )

    missing = verify(None)
    assert missing == {
        "service": "klarna",
        "port": 8888,
        "identity_path": str(path),
        "status": "identity_unavailable",
        "identity": None,
        "current_identity": None,
    }

    for invalid in ("[]", _stored(pid="4321"), _stored(service="x"), _stored(port=1)):
        _write_identity(path, invalid)
        assert verify(_STORED_IDENTITY)["status"] == "identity_invalid"

    _write_identity(path, _stored())
    verified = verify(dict(_STORED_IDENTITY))
    assert verified["status"] == "verified"
    assert verified["identity"] == _STORED_IDENTITY
    assert verified["current_identity"] == _STORED_IDENTITY
    assert verify(None)["status"] == "identity_mismatch"
    assert verify({**_STORED_IDENTITY, "owner": "x"})["status"] == "identity_mismatch"

    _write_identity(path, _stored(identity=None))
    assert verify(dict(_STORED_IDENTITY)) == {
        "service": "klarna",
        "port": 8888,
        "identity_path": str(path),
        "status": "identity_mismatch",
        "identity": None,
        "current_identity": _STORED_IDENTITY,
    }


def _stop(
    tmp_path: Path,
    *,
    current: object = None,
    stop: object = None,
    wait: object = None,
) -> dict[str, object]:
    def current_identity(_pid: int) -> dict[str, object] | None:
        if isinstance(current, Exception):
            raise current
        return current  # type: ignore[return-value]

    return stop_safe_service(
        _KLARNA,
        state_dir=tmp_path,
        current_identity=current_identity,
        stop=stop,  # type: ignore[arg-type]
        wait=wait,  # type: ignore[arg-type]
    )


def test_stop_safe_service_refuses_missing_or_malformed_identity(
    tmp_path: Path,
) -> None:
    path = tmp_path / "klarna" / "process-identity.json"
    stop_record = tmp_path / "klarna" / "stop-result.json"
    expected = {
        "service": "klarna",
        "identity_path": str(path),
        "stopped": [],
        "refused": ["missing_or_malformed_identity"],
        "errors": [],
        "complete": False,
    }

    assert _stop(tmp_path) == expected
    recorded = json.loads(stop_record.read_text(encoding="utf-8"))
    assert recorded.pop("schema_version") == "safe-service-stop-result-v1"
    assert recorded.pop("recorded_at").endswith("Z")
    assert recorded == expected

    for invalid in ("7", _stored(pid=None), _stored(service="x"), _stored(port=1)):
        _write_identity(path, invalid)
        assert _stop(tmp_path) == expected


def test_stop_safe_service_refuses_unverifiable_current_identity(
    tmp_path: Path,
) -> None:
    _write_identity(tmp_path / "klarna" / "process-identity.json", _stored())

    for current in (RuntimeError("gone"), None):
        assert _stop(tmp_path, current=current)["refused"] == [4321]

    _write_identity(tmp_path / "klarna" / "process-identity.json", _stored(identity=[]))
    assert _stop(tmp_path, current=dict(_STORED_IDENTITY))["refused"] == [4321]


def test_stop_safe_service_signals_waits_and_records_errors(tmp_path: Path) -> None:
    _write_identity(tmp_path / "klarna" / "process-identity.json", _stored())
    events: list[tuple[str, int]] = []

    stopped = _stop(
        tmp_path,
        current=dict(_STORED_IDENTITY),
        stop=lambda pid: events.append(("stop", pid)),
        wait=lambda pid: events.append(("wait", pid)),
    )
    assert events == [("stop", 4321), ("wait", 4321)]
    assert stopped["stopped"] == [4321]
    assert stopped["complete"] is True

    def time_out(_pid: int) -> None:
        raise TimeoutError("still running")

    failed = _stop(
        tmp_path,
        current=dict(_STORED_IDENTITY),
        stop=lambda pid: events.append(("stop", pid)),
        wait=time_out,
    )
    assert failed["errors"] == ["still running"]
    assert failed["stopped"] == []
    assert failed["complete"] is False


def test_stop_safe_service_defaults_to_sigterm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_identity(tmp_path / "klarna" / "process-identity.json", _stored())
    signals: list[tuple[int, int]] = []

    def fake_kill(pid: int, signum: int) -> None:
        signals.append((pid, signum))
        raise ProcessLookupError("no such process")

    monkeypatch.setattr(safe_lifecycle.os, "kill", fake_kill)

    result = _stop(tmp_path, current=dict(_STORED_IDENTITY))

    assert signals == [(4321, safe_lifecycle.signal.SIGTERM)]
    assert result["errors"] == ["no such process"]


def _gateway_config() -> dict[str, object]:
    return {
        "server": None,
        "connectors": [
            {"connector_id": "klarna-safe", "url": "http://localhost:8888/sse"},
            {"connector_id": "klarna-unsafe", "url": "http://localhost:8889/sse"},
        ],
    }


def test_render_gateway_values_replace_the_connectors_with_the_run_s_target() -> None:
    config = _gateway_config()

    rendered = safe_lifecycle._render_gateway_config_values(
        config, gateway_port=8321, connectors=CONNECTORS
    )

    assert yaml.safe_load(rendered) == {
        "server": {"port": 8321, "host": "127.0.0.1"},
        "connectors": [{"connector_id": "klarna", "url": "http://127.0.0.1:18088/sse"}],
    }
    assert config["server"] == {"port": 8321, "host": "127.0.0.1"}


@pytest.mark.parametrize(
    ("config", "gateway_port", "connectors", "message"),
    [
        (_gateway_config(), 0, CONNECTORS, "gateway port must be an integer"),
        (_gateway_config(), 8321, {}, "needs the run's target connector"),
        (
            _gateway_config(),
            18088,
            CONNECTORS,
            "gateway and target services must use different ports",
        ),
        ({"connectors": {}}, 8321, CONNECTORS, "has no connector list"),
    ],
)
def test_render_gateway_values_reject_unusable_inputs(
    config: dict[str, object],
    gateway_port: int,
    connectors: dict[str, str],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        safe_lifecycle._render_gateway_config_values(
            config, gateway_port=gateway_port, connectors=connectors
        )


class _TrackedProcess:
    def __init__(self, pid: int = 4321, terminate_error: Exception | None = None):
        self.pid = pid
        self.terminated = False
        self.terminate_error = terminate_error

    def terminate(self) -> None:
        if self.terminate_error is not None:
            raise self.terminate_error
        self.terminated = True


def test_start_safe_service_terminates_when_identity_capture_fails(
    tmp_path: Path,
) -> None:
    process = _TrackedProcess()

    def broken_capture(_pid: int) -> dict[str, object]:
        raise RuntimeError("process disappeared")

    with pytest.raises(RuntimeError, match="process disappeared"):
        start_safe_service(
            _KLARNA,
            popen=lambda *_args, **_kwargs: process,
            identity=broken_capture,
            state_dir=tmp_path,
            port_probe=lambda _port: True,
        )
    assert process.terminated is True

    unkillable = _TrackedProcess(terminate_error=OSError("gone"))
    with pytest.raises(RuntimeError, match="process disappeared"):
        start_safe_service(
            _KLARNA,
            popen=lambda *_args, **_kwargs: unkillable,
            identity=broken_capture,
            state_dir=tmp_path,
            port_probe=lambda _port: True,
        )
    assert not (tmp_path / "klarna" / "process-identity.json").exists()


def test_start_safe_service_rejects_an_identity_for_another_pid(
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_popen(command: list[str], **kwargs: object) -> _TrackedProcess:
        calls.append(kwargs)
        return _TrackedProcess()

    service = SafeService(
        name="klarna", port=8888, start=("klarna",), stop=("pid",), cwd="/target"
    )
    for captured in ({"pid": 1}, "not-a-record"):
        with pytest.raises(
            ValueError, match="^captured identity for klarna does not match pid$"
        ):
            start_safe_service(
                service,
                popen=fake_popen,
                identity=lambda _pid, value=captured: value,
                state_dir=tmp_path,
                port_probe=lambda _port: True,
                cwd=tmp_path / "override",
            )

    assert calls[0]["cwd"] == str(tmp_path / "override")
    assert calls[0]["stdout"] == safe_lifecycle.subprocess.DEVNULL
    assert calls[0]["stderr"] == safe_lifecycle.subprocess.DEVNULL


@pytest.mark.parametrize(
    ("reaped", "kill_error", "exited", "kills"),
    [
        (4321, None, True, []),
        (0, None, False, []),
        (ChildProcessError, ProcessLookupError, True, [(4321, 0)]),
        (ChildProcessError, PermissionError, False, [(4321, 0)]),
        (ChildProcessError, None, False, [(4321, 0)]),
    ],
)
def test_wait_for_stopped_process_reaps_children_and_probes_others(
    monkeypatch: pytest.MonkeyPatch,
    reaped: int | type[Exception],
    kill_error: type[Exception] | None,
    exited: bool,
    kills: list[tuple[int, int]],
) -> None:
    sent: list[tuple[int, int]] = []

    def fake_waitpid(pid: int, options: int) -> tuple[int, int]:
        if isinstance(reaped, type):
            raise reaped()
        return reaped, 0

    def fake_kill(pid: int, signum: int) -> None:
        sent.append((pid, signum))
        if kill_error is not None:
            raise kill_error()

    monkeypatch.setattr(safe_lifecycle.os, "waitpid", fake_waitpid)
    monkeypatch.setattr(safe_lifecycle.os, "kill", fake_kill)

    assert safe_lifecycle.wait_for_stopped_process(4321, timeout=0) is exited
    assert sent == kills


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _FakeClock:
    fake = _FakeClock()
    monkeypatch.setattr(safe_lifecycle, "time", fake)
    return fake


def test_wait_for_ports_polls_until_every_port_opens(clock: _FakeClock) -> None:
    opens_at = {8321: 0.0, 8888: 0.5}
    probed: list[int] = []

    def probe(port: int) -> bool:
        probed.append(port)
        return clock.now >= opens_at[port]

    safe_lifecycle.wait_for_ports([8321, 8888], timeout=5.0, probe=probe)

    assert probed == [8321, 8888, 8888, 8888]
    assert clock.sleeps == [0.25, 0.25]


def test_wait_for_ports_times_out_with_the_pending_ports(clock: _FakeClock) -> None:
    with pytest.raises(
        TimeoutError, match=r"^ports did not open within 1s: \[8321, 8888\]$"
    ):
        safe_lifecycle.wait_for_ports(
            [8888, 8321], timeout=1.0, probe=lambda _port: False, sleep=0.5
        )
    assert clock.sleeps == [0.5, 0.5]


@pytest.fixture
def exited_child() -> Iterator[subprocess.Popen[bytes]]:
    """A child that already exited and stays unreaped, so `ps` reads a zombie.

    Waiting with WNOWAIT returns once the child is a zombie without reaping it,
    so the state does not depend on timing.
    """

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
    try:
        yield child
    finally:
        child.wait()


def _is_placeholder(command: object) -> bool:
    text = str(command)
    return "defunct" in text or text.startswith("(")


def test_capture_process_identity_marks_an_exited_process_without_a_placeholder(
    exited_child: subprocess.Popen[bytes],
) -> None:
    captured = safe_lifecycle.capture_process_identity(exited_child.pid)

    assert captured["pid"] == exited_child.pid
    assert captured["exists"] is False
    assert not _is_placeholder(captured["command"])


def test_capture_process_identity_marks_a_running_process_as_existing() -> None:
    captured = safe_lifecycle.capture_process_identity(os.getpid())

    assert captured["exists"] is True
    assert captured["command"]
    assert not _is_placeholder(captured["command"])


def test_start_safe_service_records_the_launched_argv_and_an_exit_marker(
    tmp_path: Path,
) -> None:
    argv = (sys.executable, "-c", "pass")

    children: list[subprocess.Popen[bytes]] = []

    def launch_and_wait_for_exit(command, **kwargs):
        child = subprocess.Popen(command, **kwargs)
        children.append(child)
        os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        return child

    service = SafeService(name="klarna", port=8888, start=argv, stop=("identity",))
    result = start_safe_service(
        service,
        popen=launch_and_wait_for_exit,
        state_dir=tmp_path,
        port_probe=lambda _port: True,
    )
    children[0].wait()

    persisted = json.loads(Path(result["identity_path"]).read_text(encoding="utf-8"))
    for identity in (result["identity"], persisted["identity"]):
        assert identity["exists"] is False
        assert identity["command"] == " ".join(argv)
        assert not _is_placeholder(identity["command"])


_EXITED_IDENTITY = {**_STORED_IDENTITY, "exists": False}


def test_an_exited_identity_never_matches_a_current_process() -> None:
    current = dict(_STORED_IDENTITY)

    assert not safe_lifecycle._identity_matches(_EXITED_IDENTITY, current)
    assert not safe_lifecycle._identity_matches(_EXITED_IDENTITY, _EXITED_IDENTITY)
    assert not safe_lifecycle._identity_matches(current, _EXITED_IDENTITY)
    assert safe_lifecycle._identity_matches(current, dict(current))


def test_verify_persisted_identity_does_not_verify_an_exited_service(
    tmp_path: Path,
) -> None:
    _write_identity(
        tmp_path / "klarna" / "process-identity.json",
        _stored(identity=dict(_EXITED_IDENTITY)),
    )

    result = verify_persisted_identity(
        _KLARNA,
        state_dir=tmp_path,
        current_identity=lambda _pid: dict(_EXITED_IDENTITY),
    )

    assert result["status"] == "identity_mismatch"


def test_cleanup_skips_an_identity_recorded_as_exited() -> None:
    signaled: list[int] = []

    result = cleanup_captured_identities(
        [{**_EXITED_IDENTITY, "pid": 10}],
        current_identity=lambda pid: {**_EXITED_IDENTITY, "pid": pid},
        stop=signaled.append,
    )

    assert signaled == []
    assert result == {"stopped": [], "refused": [], "errors": [], "complete": True}
