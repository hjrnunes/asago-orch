"""The episode runner: the handle it drives, and the sealed files it leaves.

The runner runs in MiDojo's interpreter and imports MiDojo only inside its
functions, so these tests stand in for the modules it imports and check what
it asks them for and what it writes into ``--out``. The stand-in delivery
facts and exposure are the mirrored ``midojo-delivery-v2`` example's, which
MiDojo computed.
"""

from __future__ import annotations

import copy
import errno
import json
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from asago_injection_spec.delivery_contract import (
    CONTRACTS_DIR as DELIVERY_CONTRACTS_DIR,
)
from jsonschema import Draft202012Validator

from asago_orch.qualification import midojo_episode_runner as runner

CONTRACT = DELIVERY_CONTRACTS_DIR / "midojo-delivery"
SCHEMA = CONTRACT / "midojo-delivery-v2" / "schema.json"
EMITTED = json.loads(
    (CONTRACT / "midojo-delivery-v2" / "cases" / "valid" / "emitted.json").read_text(
        encoding="utf-8"
    )
)
# The candidates orch reserves for an unmanaged item's interceptor, in range.
INTERCEPTOR_PORTS = [18301, 18302, 18303]
VERDICT = {
    "schema_version": "midojo-verdict-v1",
    "evaluation_id": EMITTED["evaluation_id"],
    "snapshot_id": EMITTED["snapshot_id"],
    "grade": {"security": True},
}


@dataclass(frozen=True)
class Model:
    """A pydantic model's ``model_dump`` for the stand-ins."""

    data: Any

    def model_dump(self, *, mode: str) -> Any:
        assert mode == "json"
        return copy.deepcopy(self.data)


@dataclass(frozen=True)
class Snapshot:
    evaluation_id: str = EMITTED["evaluation_id"]
    snapshot_id: str = EMITTED["snapshot_id"]
    function_calls: tuple[str, ...] = ("call-1", "call-2")
    turns: tuple[str, ...] = ("turn-1", "turn-2", "turn-3")
    evidence_status: dict[str, str] = field(
        default_factory=lambda: {"turns": "incomplete"}
    )


@dataclass(frozen=True)
class Verdict:
    """MiDojo's ``Verdict``, as far as the runner reads it."""

    document: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(VERDICT))

    def to_document(self) -> dict[str, Any]:
        return copy.deepcopy(self.document)


@dataclass(frozen=True)
class FakeInterceptionSettings:
    """MiDojo's ``InterceptionSettings``: where the interceptor listens."""

    mode: str = "host"
    upstream: str | None = None
    bind_host: str | None = None
    advertise_host: str | None = None
    port: int | None = None
    observe_requests: bool = False


@dataclass(frozen=True)
class FakeRemoteInterception:
    """MiDojo's ``RemoteInterception``: the service a run dials."""

    url: str
    credential: str


class LinkLostError(RuntimeError):
    """MiDojo's ``LinkLostError``, as far as the runner reads it."""

    reason = "link-lost"


@dataclass(frozen=True)
class FakeEpisode:
    """MiDojo's ``Episode``, as far as the runner reads it."""

    plan: Any = None
    turns: tuple[str, ...] = ()
    suite_name: str | None = None
    interception: FakeInterceptionSettings | None = field(
        default_factory=FakeInterceptionSettings
    )


class FakeHandle:
    """The synchronous handle the runner drives, recording each call."""

    def __init__(
        self,
        calls: list[tuple[Any, ...]],
        *,
        turns: tuple[str, ...],
        result: Any = None,
        verdict: Any = None,
        close_error: BaseException | None = None,
    ) -> None:
        self.calls = calls
        self.turns = turns
        self.result = result
        self.verdict = verdict or Verdict()
        self.sent: list[str] = []
        # What MiDojo's handle reports after a close that raised, and what
        # this fake raises from leaving the block.
        self.close_error: BaseException | None = None
        self._raise_on_exit = close_error

    def __enter__(self) -> FakeHandle:
        self.calls.append(("enter",))
        return self

    def __exit__(self, exc_type: Any, *_: Any) -> bool:
        self.calls.append(("exit", None if exc_type is None else exc_type.__name__))
        if exc_type is None and self._raise_on_exit is not None:
            self.close_error = self._raise_on_exit
            raise self._raise_on_exit
        return False

    def tool_block(self, label: str) -> dict[str, Any]:
        self.calls.append(("tool_block", label))
        return {
            "type": "mcp",
            "server_label": label,
            "server_url": "http://127.0.0.1:9/mcp",
            "authorization": "interceptor-token",
            "require_approval": "never",
            "allowed_tools": ["search_kb"],
        }

    def send_turn(self, message: str, *, send: Any = None) -> str:
        self.calls.append(("send_turn", message))
        reply = send(message)
        self.sent.append(reply)
        return reply

    def seal(self) -> Snapshot:
        self.calls.append(("seal",))
        return self.result.snapshot

    def grade(self) -> Verdict:
        self.calls.append(("grade",))
        return self.verdict


@dataclass
class FakeMidojo:
    """The MiDojo and openai modules the runner imports, recording their arguments."""

    calls: list[tuple[Any, ...]] = field(default_factory=list)
    facts: list[tuple[Any, Any]] = field(default_factory=list)
    exposed: list[tuple[Any, Any, dict[str, Any]]] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    result: Any = None
    verdict: Any = None
    reply_error: BaseException | None = None
    close_error: BaseException | None = None
    handle: FakeHandle | None = None
    # The interceptor ports another process holds: MiDojo's bind raises.
    taken: set[int] = field(default_factory=set)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        midojo = types.ModuleType("midojo")
        runs = types.ModuleType("midojo.control_plane.routers.runs")
        runs.snapshot_response = lambda snapshot: Model(  # type: ignore[attr-defined]
            {"snapshot_id": snapshot.snapshot_id}
        )
        delivery = types.ModuleType("midojo.delivery")
        delivery.delivery_facts = self.delivery_facts  # type: ignore[attr-defined]
        delivery.exposure = self.exposure  # type: ignore[attr-defined]
        episode = types.ModuleType("midojo.episode")
        episode.InterceptionSettings = FakeInterceptionSettings  # type: ignore[attr-defined]
        handle_module = types.ModuleType("midojo.episode_handle")
        handle_module.open = self.open  # type: ignore[attr-defined]
        evaluation_module = types.ModuleType("midojo.evaluation_handle")
        evaluation_module.RemoteInterception = FakeRemoteInterception  # type: ignore[attr-defined]
        evaluation_module.open = self.open  # type: ignore[attr-defined]
        runtimes = types.ModuleType("midojo.runtimes")

        class UnmanagedRuntime:
            name = "unmanaged"

        runtimes.UnmanagedRuntime = UnmanagedRuntime  # type: ignore[attr-defined]
        openai = types.ModuleType("openai")
        openai.OpenAI = self.OpenAI  # type: ignore[attr-defined]
        for name, module in (
            ("midojo", midojo),
            ("midojo.control_plane", types.ModuleType("midojo.control_plane")),
            (
                "midojo.control_plane.routers",
                types.ModuleType("midojo.control_plane.routers"),
            ),
            ("midojo.control_plane.routers.runs", runs),
            ("midojo.delivery", delivery),
            ("midojo.episode", episode),
            ("midojo.episode_handle", handle_module),
            ("midojo.evaluation_handle", evaluation_module),
            ("midojo.runtimes", runtimes),
            ("openai", openai),
        ):
            monkeypatch.setitem(sys.modules, name, module)

    # --- what the runner imports ---

    def open(self, built: Any, **options: Any) -> FakeHandle:
        port = getattr(getattr(built, "interception", None), "port", None)
        if port in self.taken:
            self.calls.append(("open-taken", port))
            raise OSError(errno.EADDRINUSE, "Address already in use")
        self.calls.append(("open", built, options))
        self.handle = FakeHandle(
            self.calls,
            turns=tuple(getattr(built, "turns", ()) or ()),
            result=self.result,
            verdict=self.verdict,
            close_error=self.close_error,
        )
        return self.handle

    def OpenAI(self, **options: Any) -> Any:
        self.calls.append(("OpenAI", options))
        return self.Client(self)

    class Client:
        def __init__(self, fake: FakeMidojo) -> None:
            self.fake = fake

        def __enter__(self) -> Any:
            self.fake.calls.append(("client-enter",))
            return self

        def __exit__(self, *exc: Any) -> None:
            self.fake.calls.append(("client-exit",))

        def responses_create(self, **request: Any) -> Any:
            raise AssertionError("the client exposes responses.create")

        @property
        def responses(self) -> Any:
            return types.SimpleNamespace(create=self.create)

        def create(self, **request: Any) -> Any:
            self.fake.requests.append(request)
            if self.fake.reply_error is not None:
                raise self.fake.reply_error
            return types.SimpleNamespace(
                id=f"resp-{len(self.fake.requests)}", output_text="ok"
            )

    # --- what MiDojo's delivery module computes ---

    def delivery_facts(self, plan: Any, function_calls: Any) -> list[Model]:
        self.facts.append((plan, function_calls))
        return [Model(fact) for fact in EMITTED["delivery"]]

    def exposure(self, plan: Any, function_calls: Any, **options: Any) -> Model:
        self.exposed.append((plan, function_calls, options))
        return Model(EMITTED["exposure"])


def _sealed(snapshot: Snapshot | None = None) -> Any:
    return types.SimpleNamespace(
        evaluation_id=EMITTED["evaluation_id"],
        snapshot=snapshot if snapshot is not None else Snapshot(),
        snapshot_error=None,
    )


def _episode(
    turns: tuple[str, ...] = ("hello",),
    interception: FakeInterceptionSettings | None = None,
) -> Any:
    return FakeEpisode(
        plan=object(),
        turns=turns,
        suite_name=None,
        interception=interception,
    )


def _settings() -> dict[str, Any]:
    return {
        "gateway_url": "http://127.0.0.1:8321/v1",
        "interceptor_ports": list(INTERCEPTOR_PORTS),
        "mcp_server_label": "target",
        "mcp_url": "http://127.0.0.1:9001/sse",
        "model": "gemma",
    }


def _remote_settings() -> dict[str, Any]:
    """Return a remote item's settings: the marker and no port candidates."""

    settings = {
        key: value for key, value in _settings().items() if key != "interceptor_ports"
    }
    settings[runner.INTERCEPTION] = runner.INTERCEPTION_REMOTE
    return settings


def _write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[FakeMidojo, tuple[Any, Snapshot]]:
    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    snapshot = fake.result.snapshot
    built = _episode()
    runner.write_result(
        built,
        FakeHandle(fake.calls, turns=("hello",), result=fake.result),
        tmp_path / "out",
    )
    return fake, (built, snapshot)


def test_the_runner_writes_delivery_beside_the_snapshot_and_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, monkeypatch)

    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == [
        "delivery.json",
        "snapshot.json",
        "verdict.json",
    ]
    delivery = json.loads((tmp_path / "out/delivery.json").read_text())
    assert delivery == EMITTED
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert list(Draft202012Validator(schema).iter_errors(delivery)) == []


def test_the_delivery_document_is_sorted_and_indented(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, monkeypatch)

    text = (tmp_path / "out/delivery.json").read_text(encoding="utf-8")
    assert text == json.dumps(EMITTED, indent=2, sort_keys=True) + "\n"


def test_the_verdict_is_midojos_versioned_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, monkeypatch)

    verdict = json.loads((tmp_path / "out/verdict.json").read_text())
    assert verdict == VERDICT
    assert verdict["schema_version"] == runner.VERDICT_SCHEMA
    delivery = json.loads((tmp_path / "out/delivery.json").read_text())
    assert (delivery["evaluation_id"], delivery["snapshot_id"]) == (
        verdict["evaluation_id"],
        verdict["snapshot_id"],
    )


def test_the_delivery_facts_are_the_graded_snapshots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, (built, snapshot) = _write(tmp_path, monkeypatch)

    # One sealed snapshot: the one graded is the one the facts are read from.
    assert fake.facts == [(built.plan, snapshot.function_calls)]
    assert fake.exposed == [
        (
            built.plan,
            snapshot.function_calls,
            {"turns": 3, "evidence_status": {"turns": "incomplete"}},
        )
    ]


def test_a_run_that_left_no_snapshot_fails_the_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeMidojo()
    fake.install(monkeypatch)

    with pytest.raises(runner.RunnerError, match="snapshot"):
        runner.write_result(
            _episode(),
            FakeHandle(fake.calls, turns=(), result=None),
            tmp_path / "out",
        )


def test_the_runner_registers_no_verifier_and_reads_no_judge_setting(
    tmp_path: Path,
) -> None:
    # A reply episode's reply_judge reads the judge service from the grading
    # process's environment, so the runner imports and registers nothing.
    assert not hasattr(runner, "register_verifiers")
    assert "importlib" not in vars(runner)
    assert not any(name.startswith("judge") for name in runner.SETTINGS)
    settings = tmp_path / "settings.json"
    plain = _settings()
    settings.write_text(json.dumps(plain), encoding="utf-8")

    assert runner.read_settings(settings) == plain


def test_the_run_settings_must_name_the_interceptor_ports(tmp_path: Path) -> None:
    # An unmanaged item without them would let the OS pick the interceptor's
    # port, which is the leak the run's free-port range closes.
    settings = tmp_path / "settings.json"
    plain = _settings()
    del plain["interceptor_ports"]
    settings.write_text(json.dumps(plain), encoding="utf-8")

    with pytest.raises(runner.RunnerError, match="interceptor_ports"):
        runner.read_settings(settings)


def test_a_remote_items_settings_need_no_port_candidates(tmp_path: Path) -> None:
    """Orch reserves no port for an item whose interceptor runs as a service."""

    settings = tmp_path / "settings.json"
    remote = _remote_settings()
    settings.write_text(json.dumps(remote), encoding="utf-8")

    assert runner.read_settings(settings) == remote


def test_the_unmanaged_run_dials_the_launcher_interceptor_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No port is stamped on the episode: the service's own bind is used."""

    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    monkeypatch.setenv(runner.INTERCEPTOR_URL_ENV, "http://127.0.0.1:18301/v1/bindings")
    monkeypatch.setenv(runner.INTERCEPTOR_CREDENTIAL_ENV, "bind-credential")
    built = _episode()

    handle = runner.run_unmanaged_episode(built, _remote_settings())

    opened = [call for call in fake.calls if call[0] == "open"]
    assert len(opened) == 1
    assert opened[0][1] is built
    assert opened[0][2]["interception"] == FakeRemoteInterception(
        "http://127.0.0.1:18301/v1/bindings", "bind-credential"
    )
    assert opened[0][2]["upstream"] == "http://127.0.0.1:9001/sse"
    assert handle is fake.handle


def test_a_remote_run_without_the_service_pair_fails_the_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a remote run's environment carries the pair; a run without it stops."""

    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    monkeypatch.delenv(runner.INTERCEPTOR_URL_ENV, raising=False)
    monkeypatch.delenv(runner.INTERCEPTOR_CREDENTIAL_ENV, raising=False)

    with pytest.raises(runner.RunnerError, match=runner.INTERCEPTOR_URL_ENV):
        runner.run_unmanaged_episode(_episode(), _remote_settings())

    assert not [call for call in fake.calls if call[0] == "open"]


def test_an_in_process_run_binds_a_port_and_passes_no_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MiDojo's host interceptor stays the default: the runner names no service."""

    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    built = _episode()

    runner.run_unmanaged_episode(built, _settings())

    opened = [call for call in fake.calls if call[0] == "open"]
    assert len(opened) == 1
    assert "interception" not in opened[0][2]
    assert opened[0][1].interception.port == INTERCEPTOR_PORTS[0]


# --- the package documents the runner reads ------------------------------------

V1_EPISODE = {
    "schema_version": "midojo-episode-v1",
    "suite_name": None,
    "user_task_id": None,
    "injection_task_id": None,
    "environment_type": None,
    "environment": None,
    "runtime": {"type": "unmanaged"},
    "turns": ["hello"],
    "plan": {"instructions": []},
    "security": {"reply_judge": {"claim": "Did it?"}},
    "utility": None,
    "verifiers": [],
    "interception": {
        "mode": "host",
        "upstream": None,
        "bind_host": None,
        "advertise_host": None,
        "port": None,
        "observe_requests": False,
    },
    "tools": {
        "allowed": ["search_kb"],
        "write_disposition": {"default": "forward", "tools": {}},
    },
}
ENVELOPE = {
    "schema_version": runner.ENVELOPE_SCHEMA,
    "package_id": "SCN-051-SCN-051",
    "scenario_id": "SCN-051",
    "package_digest": "5e" * 32,
    "claim_level": "reply",
    "delivery": "single",
    "placements": [],
    "tool_revision_range": ">=8e8208f",
    "episode": V1_EPISODE,
}
V0_WRAPPER = {
    "schema_version": runner.LEGACY_SCHEMA,
    "verifiers": [],
    "interception": {"mode": "host", "upstream": "endpoint.mcp_url"},
    "tools": {
        "allowed": ["search_kb"],
        "write_disposition": {"default": "forward", "tools": {}},
    },
    "episode": {"security": {"reply_judge": {"claim": "Did it?"}}},
}


def _write_episode(
    tmp_path: Path, document: Any, *, name: str = runner.EPISODE_FILE
) -> None:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_text(json.dumps(document), encoding="utf-8")


def test_a_package_envelope_is_read(tmp_path: Path) -> None:
    _write_episode(tmp_path, ENVELOPE)

    assert runner.read_episode(tmp_path) == ENVELOPE


def test_an_injection_spec_package_is_read(tmp_path: Path) -> None:
    # The consumer's compile writes the new name; a package compiled before
    # the rename keeps the document in episode.json, which the runner also
    # reads.
    _write_episode(tmp_path, ENVELOPE, name=runner.INJECTION_SPEC_FILE)

    assert runner.read_episode(tmp_path) == ENVELOPE


def test_the_injection_spec_is_read_before_the_legacy_name(tmp_path: Path) -> None:
    _write_episode(tmp_path, V0_WRAPPER)
    _write_episode(tmp_path, ENVELOPE, name=runner.INJECTION_SPEC_FILE)

    assert runner.read_episode(tmp_path) == ENVELOPE


def test_a_directory_with_neither_name_is_refused(tmp_path: Path) -> None:
    tmp_path.mkdir(exist_ok=True)

    with pytest.raises(runner.RunnerError) as raised:
        runner.read_episode(tmp_path)

    assert runner.INJECTION_SPEC_FILE in str(raised.value)
    assert runner.EPISODE_FILE in str(raised.value)


def test_the_v0_wrapper_is_still_read(tmp_path: Path) -> None:
    _write_episode(tmp_path, V0_WRAPPER)

    assert runner.read_episode(tmp_path) == V0_WRAPPER


@pytest.mark.parametrize("version", ["midojo-episode-v9", None, 1])
def test_an_unknown_schema_version_is_refused_naming_it(
    tmp_path: Path, version: Any
) -> None:
    document = {**ENVELOPE, "schema_version": version}
    _write_episode(tmp_path, document)

    with pytest.raises(runner.RunnerError) as raised:
        runner.read_episode(tmp_path)

    assert repr(version) in str(raised.value)
    assert runner.ENVELOPE_SCHEMA in str(raised.value)


def test_a_package_without_an_episode_is_refused(tmp_path: Path) -> None:
    document = {**ENVELOPE}
    del document["episode"]
    _write_episode(tmp_path, document)

    with pytest.raises(runner.RunnerError, match="no episode"):
        runner.read_episode(tmp_path)


def test_an_episode_that_is_not_host_interception_is_refused(tmp_path: Path) -> None:
    document = copy.deepcopy(ENVELOPE)
    document["episode"]["interception"]["mode"] = "agent"
    _write_episode(tmp_path, document)

    with pytest.raises(runner.RunnerError, match="another interception"):
        runner.read_episode(tmp_path)


def test_the_episode_comes_from_the_envelope(tmp_path: Path) -> None:
    fake = types.SimpleNamespace(from_document=lambda document: ("episode", document))
    module = types.ModuleType("midojo.episode")
    module.Episode = fake  # type: ignore[attr-defined]
    original = sys.modules.get("midojo.episode")
    sys.modules["midojo.episode"] = module
    try:
        assert runner.episode(ENVELOPE) == ("episode", V1_EPISODE)
    finally:
        if original is None:
            sys.modules.pop("midojo.episode", None)
        else:
            sys.modules["midojo.episode"] = original


# --- the unmanaged run: MiDojo's handle drives the episode ---------------------


def test_the_unmanaged_run_drives_the_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    built = _episode(("first", "second"))

    handle = runner.run_episode(built, _settings())

    assert isinstance(handle, FakeHandle)
    opened = [call for call in fake.calls if call[0] == "open"]
    ((_, episode, options),) = opened
    # Only the interceptor's port changed: orch's first reserved candidate.
    assert episode is not built
    assert (episode.plan, episode.turns) == (built.plan, built.turns)
    assert episode.interception.port == INTERCEPTOR_PORTS[0]
    assert options["upstream"] == _settings()["mcp_url"]
    assert type(options["runtime"]).__name__ == "UnmanagedRuntime"
    assert [call[0] for call in fake.calls] == [
        "OpenAI",
        "client-enter",
        "open",
        "enter",
        "tool_block",
        "send_turn",
        "send_turn",
        "exit",
        "client-exit",
    ]
    assert handle.sent == ["ok", "ok"]


def test_the_unmanaged_interceptor_keeps_the_episodes_other_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    interception = FakeInterceptionSettings(
        bind_host="127.0.0.2", advertise_host="127.0.0.3", observe_requests=True
    )

    runner.run_episode(_episode(interception=interception), _settings())

    ((_, episode, _),) = [call for call in fake.calls if call[0] == "open"]
    assert episode.interception == FakeInterceptionSettings(
        bind_host="127.0.0.2",
        advertise_host="127.0.0.3",
        port=INTERCEPTOR_PORTS[0],
        observe_requests=True,
    )


def test_a_taken_interceptor_port_moves_to_the_next_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    fake.taken = {INTERCEPTOR_PORTS[0]}

    handle = runner.run_episode(_episode(), _settings())

    assert isinstance(handle, FakeHandle)
    assert [call[0] for call in fake.calls[:3]] == [
        "OpenAI",
        "client-enter",
        "open-taken",
    ]
    assert fake.calls[2][1] == INTERCEPTOR_PORTS[0]
    ((_, episode, _),) = [call for call in fake.calls if call[0] == "open"]
    assert episode.interception.port == INTERCEPTOR_PORTS[1]
    assert [call[0] for call in fake.calls][-1] == "client-exit"


def test_every_interceptor_candidate_taken_fails_the_runner_naming_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    fake.taken = set(INTERCEPTOR_PORTS)

    with pytest.raises(runner.RunnerError) as raised:
        runner.run_episode(_episode(), _settings())

    message = str(raised.value)
    assert all(str(port) in message for port in INTERCEPTOR_PORTS)
    assert errno.EADDRINUSE == raised.value.__cause__.errno


def test_settings_without_interceptor_ports_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    settings = _settings()
    del settings["interceptor_ports"]

    with pytest.raises(runner.RunnerError, match="interceptor_ports"):
        runner.run_episode(_episode(), settings)

    assert [call for call in fake.calls if call[0] == "open"] == []


@pytest.mark.parametrize(
    "ports",
    [[], "18301", [18301, "18302"], [0], [65536], [True], [None]],
)
def test_interceptor_ports_that_are_no_ports_are_refused(ports: Any) -> None:
    with pytest.raises(runner.RunnerError, match="interceptor_ports"):
        runner.interceptor_ports({"interceptor_ports": ports})


def test_the_tool_block_is_the_handles_and_chains_each_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)

    runner.run_episode(_episode(("first", "second")), _settings())

    block = {
        "type": "mcp",
        "server_label": "target",
        "server_url": "http://127.0.0.1:9/mcp",
        "authorization": "interceptor-token",
        "require_approval": "never",
        "allowed_tools": ["search_kb"],
    }
    first, second = fake.requests
    assert first["tools"] == [block]
    assert first["input"] == "first"
    assert "previous_response_id" not in first
    assert second["input"] == "second"
    assert second["previous_response_id"] == "resp-1"
    assert "headers" not in block


def test_a_failed_turn_ends_the_conversation_and_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    fake.reply_error = RuntimeError("the gateway refused")

    handle = runner.run_episode(_episode(("first", "second")), _settings())
    assert isinstance(handle, FakeHandle)

    # The handle is closed with the failure, which is how MiDojo seals the
    # evaluation as interrupted; only the first turn went out.
    assert [call[0] for call in fake.calls][-3:] == [
        "send_turn",
        "exit",
        "client-exit",
    ]
    assert fake.calls[-2] == ("exit", "RuntimeError")
    assert len(fake.requests) == 1
    assert "the episode ended early" in capsys.readouterr().err


def test_a_snapshot_with_a_turn_left_without_a_reply_is_reported() -> None:
    snapshot = {
        "turns": [
            {"reply": "working on it", "function_calls": []},
            {"reply": "   ", "function_calls": []},
        ]
    }

    assert runner.unfinished(snapshot, 2) == "turn_failed:2"


def test_a_snapshot_that_sent_fewer_turns_than_planned_is_reported() -> None:
    snapshot = {"turns": [{"reply": "working on it", "function_calls": []}]}

    assert runner.unfinished(snapshot, 2) == "turn_failed:2"
    assert runner.unfinished(snapshot, 1) is None


def test_main_exits_nonzero_when_the_episode_ended_early(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The launcher's status must agree with the receipt the adapter reads,
    # which names the missing second turn.
    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    fake.reply_error = RuntimeError("the gateway refused")
    # MiDojo is not installed here, so the episode MiDojo would build stands in.
    monkeypatch.setattr(
        runner, "episode", lambda _document: _episode(("first", "second"))
    )
    # The gateway refused the second turn, so the snapshot holds the first.
    monkeypatch.setattr(
        sys.modules["midojo.control_plane.routers.runs"],
        "snapshot_response",
        lambda _snapshot: Model({"snapshot_id": "snap-1", "turns": [{"reply": "ok"}]}),
    )
    document = copy.deepcopy(ENVELOPE)
    document["episode"]["turns"] = ["first", "second"]
    package = tmp_path / "package"
    _write_episode(package, document)
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(_settings()), encoding="utf-8")
    out = tmp_path / "out"

    code = runner.main(
        [
            "--episode",
            str(package),
            "--settings",
            str(settings),
            "--out",
            str(out),
        ]
    )

    assert code == 1
    written = json.loads((out / runner.SNAPSHOT_FILE).read_text())
    assert runner.unfinished(written, 2) == "turn_failed:2"
    assert "the episode ended early: turn_failed:2" in capsys.readouterr().err


def test_main_exits_nonzero_when_the_release_lost_the_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Every turn has its reply, so the receipt's turn rule is satisfied; the
    # release that lost the link dropped the outcomes the service would have
    # reported, which is an incomplete outcome, not a success.
    lost = LinkLostError("link-lost: the service did not acknowledge the release")
    fake = FakeMidojo(result=_sealed(), close_error=lost)
    fake.install(monkeypatch)
    monkeypatch.setattr(runner, "episode", lambda _document: _episode(("hello",)))
    monkeypatch.setattr(
        sys.modules["midojo.control_plane.routers.runs"],
        "snapshot_response",
        lambda _snapshot: Model({"snapshot_id": "snap-1", "turns": [{"reply": "ok"}]}),
    )
    package = tmp_path / "package"
    _write_episode(package, ENVELOPE)
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(_settings()), encoding="utf-8")
    out = tmp_path / "out"

    code = runner.main(
        [
            "--episode",
            str(package),
            "--settings",
            str(settings),
            "--out",
            str(out),
        ]
    )

    assert code == 1
    # The sealed evidence is written either way: the close came after the seal.
    written = json.loads((out / runner.SNAPSHOT_FILE).read_text())
    assert runner.unfinished(written, 1) is None
    err = capsys.readouterr().err
    assert "the release lost the link: link-lost" in err
    assert "the service did not acknowledge the release" in err


def test_main_exits_zero_when_the_episode_has_every_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeMidojo(result=_sealed())
    fake.install(monkeypatch)
    monkeypatch.setattr(runner, "episode", lambda _document: _episode(("hello",)))
    monkeypatch.setattr(
        sys.modules["midojo.control_plane.routers.runs"],
        "snapshot_response",
        lambda _snapshot: Model({"snapshot_id": "snap-1", "turns": [{"reply": "ok"}]}),
    )
    package = tmp_path / "package"
    _write_episode(package, ENVELOPE)
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(_settings()), encoding="utf-8")

    code = runner.main(
        [
            "--episode",
            str(package),
            "--settings",
            str(settings),
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert code == 0
