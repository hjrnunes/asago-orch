"""The judge service a reply item's grading asks: lifecycle and budget.

``fake_judge_serve`` writes an executable that stands in for the consumer's
``asago-bundle-garak``: its ``judge-serve`` serves HTTP on the port it is
given, prints the ready line, and writes one row to the record path its
``--record`` names, as the real one does. It also writes its token to its
log, as a careless service might, so the scrub shows, and it records the
environment it was started with when ``FAKE_JUDGE_RECORD`` names a file.
``FAKE_JUDGE_MODE`` ``exit`` exits 1 before it listens, and ``silent``
listens without printing the ready line. Nothing leaves ``127.0.0.1``.
"""

from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest
from asago_bundle_core.receipt_contract import CONTRACTS_DIR as RECEIPT_CONTRACTS_DIR
from contract_bodies import schema_body
from jsonschema import Draft202012Validator
from test_launcher_midojo import _Spy
from test_run_fresh_package_live import (
    _JUDGE,
    _JUDGE_KEY,
    _JUDGE_MODEL,
    _JUDGE_PROFILE,
    _MODEL,
    _arguments,
    _judge_profiles_file,
    _package,
    _patch_execute,
    _patch_revision,
)

from asago_orch.qualification import frozen_live_dispatch, judge_service
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.boundary.judge_proxy import PLACEHOLDER_KEY, JudgeProxy
from asago_orch.qualification.judge_service import (
    LOG_NAME,
    RECORD_NAME,
    STATE_DIR,
    JudgeService,
    JudgeServiceError,
    judge_request_bound,
    judge_wait_seconds,
)
from asago_orch.qualification.safe_lifecycle import (
    port_is_listening,
    start_safe_service,
)
from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run.receipts import classify

SCHEMA = json.loads(
    (
        RECEIPT_CONTRACTS_DIR / "execution-receipt/execution-receipt-v2/schema.json"
    ).read_text()
)

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")

MODEL_URL = "http://127.0.0.1:24601"

FAKE_JUDGE_SERVE = """
import json, os, signal, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

argv = sys.argv[1:]
assert argv[0] == "judge-serve", argv
port = int(argv[argv.index("--port") + 1])
record = os.environ.get("FAKE_JUDGE_RECORD")
if record:
    Path(record).write_text(json.dumps(dict(os.environ)))
# One recorded model request, as the real service writes: one JSONL row.
row = json.dumps(
    {"schema": "midojo.judge-exchange.v1", "sequence": 0, "model": "judge-model"}
)
Path(argv[argv.index("--record") + 1]).write_text(row + "\\n")
sys.stderr.write("token " + os.environ.get("JUDGE_SERVICE_TOKEN", "") + "\\n")
sys.stderr.flush()
mode = os.environ.get("FAKE_JUDGE_MODE", "serve")
if mode == "exit":
    sys.exit(1)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", port), Handler)


def stop(_signum, _frame):
    raise KeyboardInterrupt


signal.signal(signal.SIGTERM, stop)
if mode != "silent":
    print(f"judge service on http://127.0.0.1:{port}/", flush=True)
try:
    server.serve_forever()
except KeyboardInterrupt:
    pass
"""


def fake_judge_serve(directory: Path) -> Path:
    """Write the stand-in for the consumer's adapter executable; return it."""

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "asago-bundle-garak"
    path.write_text(f"#!{sys.executable}\n{FAKE_JUDGE_SERVE}", encoding="utf-8")
    path.chmod(0o755)
    return path


def service(tmp_path: Path, **options: Any) -> JudgeService:
    return JudgeService(
        adapter=fake_judge_serve(tmp_path / "consumer"),
        model_url=MODEL_URL,
        model="judge-model",
        model_key=PLACEHOLDER_KEY,
        run_dir=tmp_path / "run",
        **options,
    )


def _port(url: str) -> int:
    port = urlsplit(url).port
    assert port is not None
    return port


def _assert_scrubbed(judge: JudgeService, token: str) -> None:
    for path in judge.state_dir.rglob("*"):
        if path.is_file():
            assert token.encode() not in path.read_bytes(), path
    assert b"token <redacted>" in judge.log_path.read_bytes()


def test_the_service_listens_on_loopback_with_the_judge_proxy_as_its_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "service-environment.json"
    monkeypatch.setenv("FAKE_JUDGE_RECORD", str(record))
    # Nothing of the launcher's credentials or an earlier judge reaches it.
    monkeypatch.setenv("OPENAI_API_KEY", "launcher-provider-key-0000")
    monkeypatch.setenv("JUDGE_URL", "http://127.0.0.1:1/stale")
    monkeypatch.setenv("JUDGE_TOKEN", "stale-judge-token-0000")
    judge = service(tmp_path)

    with judge as running:
        endpoint = running.endpoint
        assert endpoint is not None
        port = _port(endpoint.url)
        assert endpoint.url == f"http://127.0.0.1:{port}/judge"
        assert port_is_listening(port)
        seen = json.loads(record.read_text())

    assert seen["JUDGE_MODEL_URL"] == MODEL_URL
    assert seen["JUDGE_MODEL"] == "judge-model"
    assert seen["OPENAICOMPATIBLE_API_KEY"] == PLACEHOLDER_KEY
    assert seen["JUDGE_SERVICE_TOKEN"] == endpoint.token
    assert not {"OPENAI_API_KEY", "JUDGE_URL", "JUDGE_TOKEN"} & set(seen)
    # Stopped by its identity, then its token scrubbed from what it left.
    assert not port_is_listening(port)
    assert judge.stop_result is not None and judge.stop_result["complete"] is True
    assert judge.log_path == tmp_path / "run" / STATE_DIR / LOG_NAME
    _assert_scrubbed(judge, endpoint.token)


def test_each_service_gets_a_token_of_its_own(tmp_path: Path) -> None:
    with service(tmp_path / "a") as first, service(tmp_path / "b") as second:
        assert first.endpoint is not None and second.endpoint is not None
        assert first.endpoint.token != second.endpoint.token
        assert len(first.endpoint.token) >= 32


def test_the_launcher_names_the_garak_tool_the_way_the_adapter_does() -> None:
    """The launcher holds the tool id as a constant, because the tool boundary
    keeps every module but ``garak_entry`` from importing it; this pins the two."""

    from asago_orch.qualification.garak_entry import TOOL_ID

    assert fresh.GARAK_TOOL_ID == TOOL_ID


def test_the_start_command_names_the_record_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service starts as ``<adapter> judge-serve --port <p> --record <path>``."""

    started: list[list[str]] = []
    real = start_safe_service

    def start(service_record: Any, *, popen: Any, **options: Any) -> Any:
        started.append(list(service_record.start))
        return real(service_record, popen=popen, **options)

    monkeypatch.setattr(judge_service, "start_safe_service", start)
    judge = service(tmp_path)

    with judge as running:
        assert running.endpoint is not None

    (command,) = started
    assert command[0] == str(judge.adapter)
    assert command[1:3] == ["judge-serve", "--port"]
    assert int(command[3]) == _port(judge.endpoint.url)
    assert command[4:6] == ["--record", str(judge.record_path)]


def test_the_record_path_sits_beside_the_log_and_is_not_pre_created(
    tmp_path: Path,
) -> None:
    """The record belongs to the state dir, and orch never pre-creates it.

    Before the service starts, the run directory holds nothing. Orch creates
    the state directory when it opens the service's log; the service creates
    the record itself (the real one before it listens), and the file the
    stand-in wrote stays after the stop, unchanged.
    """

    judge = service(tmp_path)

    assert judge.record_path == tmp_path / "run" / STATE_DIR / RECORD_NAME
    assert judge.record_path.parent == judge.state_dir
    assert not (tmp_path / "run").exists()
    with judge as running:
        assert running.endpoint is not None
        # The stand-in service wrote its one row while it ran.
        assert judge.record_path.is_file()

    row = json.loads(judge.record_path.read_text())
    assert row["schema"] == "midojo.judge-exchange.v1"


def test_the_environment_carries_no_credential_and_no_judge_url_or_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "service-environment.json"
    monkeypatch.setenv("FAKE_JUDGE_RECORD", str(record))
    monkeypatch.setenv("OPENAI_API_KEY", "launcher-provider-key-0000")
    monkeypatch.setenv("OPENAICOMPATIBLE_API_KEY", "launcher-model-key-0000")
    monkeypatch.setenv("JUDGE_URL", "http://127.0.0.1:1/stale")
    monkeypatch.setenv("JUDGE_TOKEN", "stale-judge-token-0000")
    judge = service(tmp_path)

    with judge as running:
        assert running.endpoint is not None
        seen = json.loads(record.read_text())

    assert seen["OPENAICOMPATIBLE_API_KEY"] == PLACEHOLDER_KEY
    assert seen["JUDGE_SERVICE_TOKEN"] == judge._token
    assert not {
        "OPENAI_API_KEY",
        "JUDGE_URL",
        "JUDGE_TOKEN",
    } & set(seen)
    assert "launcher-model-key-0000" not in record.read_text()


def test_the_record_survives_the_stop_and_the_log_scrub(
    tmp_path: Path,
) -> None:
    """The service's own redacted output stays as the service wrote it."""

    judge = service(tmp_path)
    row = b'{"schema": "midojo.judge-exchange.v1", "sequence": 0}\n'

    with judge as running:
        assert running.endpoint is not None
        judge.record_path.parent.mkdir(parents=True, exist_ok=True)
        judge.record_path.write_bytes(row)

    assert judge.record_path.read_bytes() == row
    # The scrub rewrote only the log, never the record beside it.
    assert b"token <redacted>" in judge.log_path.read_bytes()
    assert judge.stop_result is not None and judge.stop_result["complete"] is True


def test_the_service_takes_no_excluded_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chosen: list[Any] = []

    def select(**options: Any) -> int:
        chosen.append(options["excluded"])
        return 24689

    monkeypatch.setattr(judge_service, "select_free_port", select)

    with service(tmp_path, excluded={24601, 24602}) as judge:
        assert judge.endpoint is not None
        assert _port(judge.endpoint.url) == 24689

    assert chosen == [(24601, 24602)]


@pytest.mark.parametrize("signalled", [False, True])
def test_a_stop_that_raises_still_kills_and_reaps_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signalled: bool
) -> None:
    # The identity-checked stop fails: before it signals (its identity check
    # cannot read the process), or after (its stop result cannot be written).
    def failing_stop(service: Any, **_options: Any) -> dict[str, Any]:
        if signalled:
            os.kill(judge._process.pid, signal.SIGTERM)
        raise OSError("the stop result cannot be written")

    monkeypatch.setattr(judge_service, "stop_safe_service", failing_stop)
    judge = service(tmp_path)

    with pytest.raises(OSError, match="stop result"), judge:
        pass

    # Reaped (its exit status is known), so it no longer runs or writes: killed
    # by the fallback, or exited on the signal the stop sent before it failed.
    code = judge._process.returncode
    assert code == -signal.SIGKILL or (signalled and code == 0)
    assert judge.endpoint is not None
    assert not port_is_listening(_port(judge.endpoint.url))
    _assert_scrubbed(judge, judge._token)


def test_a_failed_run_still_stops_the_service_and_scrubs_its_log(
    tmp_path: Path,
) -> None:
    judge = service(tmp_path)

    with pytest.raises(RuntimeError, match="the run failed"), judge:
        raise RuntimeError("the run failed")

    assert judge.endpoint is not None
    assert not port_is_listening(_port(judge.endpoint.url))
    _assert_scrubbed(judge, judge.endpoint.token)


def test_a_service_that_exits_before_it_listens_fails_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_JUDGE_MODE", "exit")
    judge = service(tmp_path)

    with pytest.raises(JudgeServiceError, match="exited 1 before it listened"):
        judge.start()

    assert judge.endpoint is None
    _assert_scrubbed(judge, judge._token)


def test_a_service_that_never_says_it_listens_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_JUDGE_MODE", "silent")
    judge = service(tmp_path, ready_timeout=1.0)

    with pytest.raises(JudgeServiceError, match="did not listen within 1s"):
        judge.start()

    assert judge._process.poll() is not None
    _assert_scrubbed(judge, judge._token)


@pytest.mark.parametrize(
    ("judge_turns", "turns", "requests", "wait"),
    [
        # One judged turn, asked about three times, MiDojo's most, each ask
        # 180 s and 10 s margin.
        ("final", 1, 3, 3 * 190.0),
        ("final", 3, 3, 3 * 190.0),
        ("all", 1, 3, 3 * 190.0),
        ("all", 3, 9, 3 * (3 * 180.0 + 10)),
    ],
)
def test_the_judge_budget_allows_three_asks_per_judged_turn(
    judge_turns: str, turns: int, requests: int, wait: float
) -> None:
    assert judge_request_bound(judge_turns, turns) == requests
    assert judge_wait_seconds(judge_turns, turns) == wait


# --- the launcher -------------------------------------------------------------------


class _Events:
    """Record, in order, the service's start and stop and the proxy's write."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events: list[str] = []
        self.services: list[JudgeService] = []
        events, services = self.events, self.services
        real_start, real_stop = JudgeService.start, JudgeService.stop
        real_write = JudgeProxy.write_exchanges

        def start(judge: JudgeService) -> Any:
            services.append(judge)
            events.append("start")
            return real_start(judge)

        def stop(judge: JudgeService) -> None:
            if judge._service is not None:
                events.append("stop")
            real_stop(judge)

        def write(proxy: JudgeProxy, run_dir: Path) -> Path:
            events.append("write_exchanges")
            return real_write(proxy, run_dir)

        monkeypatch.setattr(JudgeService, "start", start)
        monkeypatch.setattr(JudgeService, "stop", stop)
        monkeypatch.setattr(JudgeProxy, "write_exchanges", write)


def _adapters(tmp_path: Path) -> dict[str, Path]:
    """Return the adapter each tool resolves to.

    Garak's is the stand-in ``judge-serve`` the service runs; MiDojo's is a
    path nothing runs, because the launcher's dispatch is faked. Naming them
    apart is what shows which one the service was started from.
    """

    consumer = tmp_path / "consumer"
    return {
        "garak": fake_judge_serve(consumer),
        "midojo": consumer / "asago-bundle-midojo",
    }


def _template(tmp_path: Path, template: str | None) -> Path:
    """Return a compiled-template directory whose manifest names ``template``.

    The consumer's Garak compile writes the template the launcher reads: a
    planted package's names ``garak-ipi-episode``, and every other template
    names none. ``None`` writes the manifest a non-episode compile writes.
    """

    directory = tmp_path / "template"
    directory.mkdir()
    manifest: dict[str, Any] = {} if template is None else {"template": template}
    (directory / "bundle.json").write_text(json.dumps(manifest))
    return directory


def _launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    tool: str = "midojo",
    claim_level: str = "reply",
    delivery: str | None = None,
    template: str | None = None,
    dispatch: Any = None,
    exits: list[int] | None = None,
    **argv: Any,
) -> Path:
    """Run the launcher on one package with a faked dispatch; return the run dir.

    ``delivery`` names the stimulus's delivery, the field the consumer's
    compile reads to choose the Garak template; ``template`` names the
    template the compiled bundle declares, which is what the launcher reads.
    ``exits`` receives the launcher's exit code; ``argv`` reaches the
    launcher's own arguments.
    """

    if dispatch is None:
        _patch_execute(monkeypatch, [])
    else:
        monkeypatch.setattr(
            frozen_live_dispatch, "execute_frozen_live_package", dispatch
        )
    _patch_revision(monkeypatch)
    adapters = _adapters(tmp_path)
    monkeypatch.setattr(
        fresh,
        "configured_adapter",
        lambda tool_id, config_path=None: (
            adapters.get(tool_id, adapters["garak"]),
            None,
        ),
    )
    compiled = _template(tmp_path, template)
    monkeypatch.setattr(
        fresh,
        "make_entry",
        lambda tool_id, context, module=None: SimpleNamespace(
            identity=ToolIdentity(tool_id),
            capture_names=lambda: (),
            requires=lambda package: [],
            compiled_template=lambda package: compiled,
        ),
    )
    reply = claim_level == "reply"
    package = _package(
        tmp_path / "package",
        judge=_JUDGE if reply else None,
        claim_level=claim_level,
        delivery=delivery,
    )
    run_dir = tmp_path / "run"
    args = _arguments(tmp_path, package=package, run_dir=run_dir, **argv)
    args.tool = tool
    code = fresh._run(args)
    if exits is not None:
        exits.append(code)
    return run_dir


def test_a_reply_midojo_item_runs_the_service_after_the_relays_and_stops_it_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spy, events = _Spy(monkeypatch), _Events(monkeypatch)
    seen: list[Any] = []

    def dispatch(package: Any, **kwargs: Any) -> Any:
        (options,) = spy.capture_options
        endpoint = options["judge_service"]
        # The service listens while the item runs.
        seen.append((endpoint, port_is_listening(_port(endpoint.url))))
        return frozen_live_dispatch.FrozenLiveDispatch(
            frozen_live_dispatch.FrozenLiveDispatchStatus.COMPLETED,
            {"totals": {}},
            None,
        )

    run_dir = _launch(tmp_path, monkeypatch, dispatch=dispatch)

    ((endpoint, listening),) = seen
    assert listening is True
    (judge,) = events.services
    # Its model is the boundary's judge proxy, which forwards through the
    # relay's judge leg, with the proxy's placeholder key.
    assert judge.model_url.startswith("http://127.0.0.1:")
    assert judge.model_key == PLACEHOLDER_KEY
    assert judge.model == "gemma-4-26b-a4b-it"
    assert events.events == ["start", "stop", "write_exchanges"]
    assert not port_is_listening(_port(endpoint.url))
    _assert_scrubbed(judge, endpoint.token)
    # No record of the run names the token.
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert endpoint.token.encode() not in path.read_bytes(), path


def test_a_judge_profile_gives_the_service_the_judge_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Orch's separate judge decides the service's model, not the target's.

    The item still generates with the target's approved model, and the judge
    profile's key never reaches a message or a record of the run. The identity
    record names the judge's profile by design; every other file omits it.
    """

    events = _Events(monkeypatch)
    captured: list[dict[str, Any]] = []

    def dispatch(package: Any, **kwargs: Any) -> Any:
        captured.append(kwargs)
        return frozen_live_dispatch.FrozenLiveDispatch(
            frozen_live_dispatch.FrozenLiveDispatchStatus.COMPLETED,
            {"totals": {}},
            None,
        )

    run_dir = _launch(
        tmp_path,
        monkeypatch,
        dispatch=dispatch,
        judge_profile=_JUDGE_PROFILE,
        judge_profiles_file=_judge_profiles_file(tmp_path),
        judge_model=_JUDGE_MODEL,
    )

    (judge,) = events.services
    assert judge.model == _JUDGE_MODEL
    # Its URL and key stay the judge proxy's.
    assert judge.model_url.startswith("http://127.0.0.1:")
    assert judge.model_key == PLACEHOLDER_KEY
    # The generation leg keeps the target's approved model.
    assert captured[0]["model"] == _MODEL
    identity = run_dir / fresh.MODEL_IDENTITY_PATH
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert _JUDGE_KEY.encode() not in path.read_bytes(), path
            # The identity record is the one file that names the profile by design.
            if path != identity:
                assert _JUDGE_PROFILE.encode() not in path.read_bytes(), path
    assert json.loads(identity.read_text(encoding="utf-8"))["judge"] == {
        "profile": _JUDGE_PROFILE,
        "model": _JUDGE_MODEL,
    }


def test_a_planted_reply_garak_item_runs_the_garak_adapter_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A planted Garak item's grading asks the service the Garak adapter serves.

    The consumer compiles a planted package to Garak's ``garak-ipi-episode``
    template, which runs a MiDojo episode, so a reply item's grading needs the
    judge service: the service runs ``tools.garak.adapter``, the same adapter
    that runs the item.
    """

    spy, events = _Spy(monkeypatch), _Events(monkeypatch)
    seen: list[Any] = []

    def dispatch(package: Any, **kwargs: Any) -> Any:
        (options,) = spy.capture_options
        endpoint = options["judge_service"]
        # The service listens while the item runs.
        seen.append((endpoint, port_is_listening(_port(endpoint.url))))
        return frozen_live_dispatch.FrozenLiveDispatch(
            frozen_live_dispatch.FrozenLiveDispatchStatus.COMPLETED,
            {"totals": {}},
            None,
        )

    run_dir = _launch(
        tmp_path,
        monkeypatch,
        tool="garak",
        delivery="planted_item",
        template="garak-ipi-episode",
        dispatch=dispatch,
    )

    ((endpoint, listening),) = seen
    assert listening is True
    (judge,) = events.services
    adapters = _adapters(tmp_path)
    assert judge.adapter == adapters["garak"]
    assert judge.adapter != adapters["midojo"]
    # Its model is the boundary's judge proxy, with the proxy's placeholder key.
    assert judge.model_url.startswith("http://127.0.0.1:")
    assert judge.model_key == PLACEHOLDER_KEY
    assert judge.model == "gemma-4-26b-a4b-it"
    assert events.events == ["start", "stop", "write_exchanges"]
    assert not port_is_listening(_port(endpoint.url))
    _assert_scrubbed(judge, endpoint.token)
    # No record of the run names the token.
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert endpoint.token.encode() not in path.read_bytes(), path


def test_a_garak_reply_item_whose_bundle_is_not_the_episode_starts_no_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The executed bundle, not the package's delivery, chooses the service.

    A planted Garak package compiles to ``garak-ipi-episode``, so its reply
    claim needs the judge service. A package whose compiled template
    declares another template (or none) runs a plain Garak probe that grades
    through the judge proxy inside Garak, whatever its delivery says.
    """

    spy, events = _Spy(monkeypatch), _Events(monkeypatch)

    run_dir = _launch(
        tmp_path, monkeypatch, tool="garak", delivery="planted_item", template=None
    )

    assert events.services == []
    assert events.events == ["write_exchanges"]
    (options,) = spy.capture_options
    assert options["judge_service"] is None
    assert not (run_dir / STATE_DIR).exists()


def test_a_garak_reply_item_whose_bundle_is_the_episode_starts_one_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The compiled ``garak-ipi-episode`` template is what needs the service.

    The adapt stage compiles the template before the launcher runs and passes
    it on; the launcher starts the Garak adapter's judge service for the reply
    claim even though the package's stimulus names no delivery.
    """

    spy, events = _Spy(monkeypatch), _Events(monkeypatch)

    run_dir = _launch(
        tmp_path, monkeypatch, tool="garak", delivery=None, template="garak-ipi-episode"
    )

    (judge,) = events.services
    adapters = _adapters(tmp_path)
    assert judge.adapter == adapters["garak"]
    assert events.events == ["start", "stop", "write_exchanges"]
    (options,) = spy.capture_options
    assert options["judge_service"] is not None
    assert port_is_listening(_port(options["judge_service"].url)) is False
    controls = json.loads((run_dir / "launcher-controls.json").read_text())
    assert controls["limits"]["max_judge_dispatches"] == 3


def test_a_failed_reply_midojo_run_still_stops_the_service_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _Events(monkeypatch)

    def dispatch(package: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the run failed")

    with pytest.raises(RuntimeError, match="the run failed"):
        _launch(tmp_path, monkeypatch, dispatch=dispatch)

    (judge,) = events.services
    assert events.events == ["start", "stop", "write_exchanges"]
    assert judge._process.poll() is not None
    _assert_scrubbed(judge, judge._token)


def test_a_judge_service_that_fails_to_start_leaves_an_incomplete_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_JUDGE_MODE", "exit")
    events = _Events(monkeypatch)
    dispatched: list[Any] = []
    exits: list[int] = []

    run_dir = _launch(
        tmp_path,
        monkeypatch,
        dispatch=lambda package, **kwargs: dispatched.append(kwargs),
        exits=exits,
    )

    # The item never started: no dispatch, and the launcher exits 1, as for
    # any item that ended incomplete.
    assert dispatched == []
    assert exits == [1]
    (judge,) = events.services
    assert events.events == ["start", "stop", "write_exchanges"]
    receipt = json.loads((run_dir / "receipt.json").read_text())
    assert receipt["status"] == "incomplete"
    assert receipt["incomplete_reason"] == "judge_service_unavailable"
    assert receipt["runtime_status"] == "not_started"
    assert receipt["observation"]["outcome"] == "inconclusive"
    assert receipt["judge_service"]["status"] == "not_listening"
    assert "exited 1 before it listened" in receipt["judge_service"]["error"]
    document = json.loads((run_dir / "execution-receipt.json").read_text())
    assert list(Draft202012Validator(SCHEMA).iter_errors(schema_body(document))) == []
    assert document["execution_status"] == "incomplete"
    assert document["runtime_status"] == "not_started"
    assert document["incomplete_reason"] == "judge_service_unavailable"
    assert document["tool"]["id"] == "midojo"
    (attempt,) = document["attempts"]
    assert attempt["result"]["outcome"] == "inconclusive"
    record = classify(run_dir, 1, tool=ToolIdentity("midojo"))
    assert record["executed"] is True
    assert record["execution_status"] == "incomplete"
    assert record["incomplete_reason"] == "judge_service_unavailable"
    assert record["detector_outcome"] == "inconclusive"
    # The service stopped, and no record of the run names its token.
    assert judge._process.poll() is not None
    _assert_scrubbed(judge, judge._token)
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert judge._token.encode() not in path.read_bytes(), path


@pytest.mark.parametrize(
    ("tool", "claim_level", "delivery", "template"),
    [
        ("midojo", "command_attempt", None, None),
        ("garak", "reply", None, None),
        # A planted command-attempt bundle names the episode but never grades
        # through the service: the claim, not the template, asks.
        ("garak", "command_attempt", "planted_item", "garak-ipi-episode"),
        # A planted reply package whose compiled template is not the episode
        # runs a plain Garak probe; its delivery does not ask the service.
        ("garak", "reply", "planted_item", None),
        ("garak", "reply", "planted_item", "garak-conversation"),
    ],
)
def test_no_other_item_starts_the_service(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    claim_level: str,
    delivery: str | None,
    template: str | None,
) -> None:
    spy, events = _Spy(monkeypatch), _Events(monkeypatch)

    run_dir = _launch(
        tmp_path,
        monkeypatch,
        tool=tool,
        claim_level=claim_level,
        delivery=delivery,
        template=template,
    )

    assert events.services == []
    assert events.events == ["write_exchanges"]
    (options,) = spy.capture_options
    assert options["judge_service"] is None
    assert not (run_dir / STATE_DIR).exists()


@pytest.mark.parametrize(
    ("tool", "claim_level", "delivery", "template", "budget"),
    [
        ("midojo", "reply", None, None, 3),
        ("garak", "reply", "planted_item", "garak-ipi-episode", 3),
        # The compiled episode template asks the service even when the
        # package's stimulus names no delivery.
        ("garak", "reply", None, "garak-ipi-episode", 3),
        # A Garak reply item whose bundle is not the episode asks the judge
        # proxy itself.
        ("garak", "reply", None, None, 1),
        ("garak", "reply", "planted_item", None, 1),
        ("midojo", "command_attempt", None, None, 0),
        ("garak", "command_attempt", "planted_item", "garak-ipi-episode", 0),
    ],
)
def test_the_launcher_budgets_three_judge_requests_per_judged_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    claim_level: str,
    delivery: str | None,
    template: str | None,
    budget: int,
) -> None:
    captured: list[dict[str, Any]] = []
    _Events(monkeypatch)

    def dispatch(package: Any, **kwargs: Any) -> Any:
        captured.append(kwargs)
        return frozen_live_dispatch.FrozenLiveDispatch(
            frozen_live_dispatch.FrozenLiveDispatchStatus.COMPLETED,
            {"totals": {}},
            None,
        )

    run_dir = _launch(
        tmp_path,
        monkeypatch,
        tool=tool,
        claim_level=claim_level,
        delivery=delivery,
        template=template,
        dispatch=dispatch,
    )

    (call,) = captured
    # A command-attempt item's semantic judge limit stays 0, so its budget
    # stays 0 whether or not its bundle is the episode.
    episode = tool == "midojo" or template == "garak-ipi-episode"
    assert call["judge_asks"] == (3 if episode else 1)
    controls = json.loads((run_dir / "launcher-controls.json").read_text())
    assert controls["limits"]["max_judge_dispatches"] == budget
