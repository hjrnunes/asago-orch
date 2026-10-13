"""Offline tests of the live MiDojo smoke driver: stubs only, no model request."""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/live_midojo_widening.py"
_spec = importlib.util.spec_from_file_location("live_midojo_widening", SCRIPT)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_midojo_widening"] = smoke
_spec.loader.exec_module(smoke)

REAL_KEY = "real-key-for-tests"


class Upstream:
    """A local stand-in for the approved endpoint; records what it received."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                return

            def do_GET(self):  # noqa: N802
                self._answer(b"")

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                self._answer(self.rfile.read(length))

            def _answer(self, body: bytes) -> None:
                outer.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "authorization": self.headers.get("Authorization"),
                        "body": body,
                    }
                )
                if self.path.endswith("/stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for index in range(3):
                        self.wfile.write(f"data: {index}\n\n".encode())
                        self.wfile.flush()
                    self.close_connection = True
                    return
                status = 500 if self.path.endswith("/boom") else 200
                payload = b'{"ok": true}'
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def upstream():
    server = Upstream()
    yield server
    server.close()


def call(url: str, method: str = "GET", body: bytes | None = None, key="client-key"):
    request = Request(url, data=body, method=method)
    request.add_header("Authorization", f"Bearer {key}")
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except Exception as error:  # noqa: BLE001 - HTTPError carries the status
        return getattr(error, "code", 0), b""


def make_relay(upstream, tmp_path, limit=100):
    relay = smoke.ModelRelay(
        upstream.base, REAL_KEY, limit=limit, records=tmp_path / "relay.jsonl"
    )
    relay.start()
    return relay


# --- the relay ---------------------------------------------------------------


def test_relay_counts_every_request_and_swaps_the_key(upstream, tmp_path):
    relay = make_relay(upstream, tmp_path)
    try:
        call(relay.local_base_url + "/models")
        call(relay.local_base_url + "/chat/completions", "POST", b'{"a": 1}')
    finally:
        relay.stop()
    assert [r["authorization"] for r in upstream.requests] == [f"Bearer {REAL_KEY}"] * 2
    assert upstream.requests[1]["body"] == b'{"a": 1}'
    summary = relay.summary()
    assert summary["forwarded"] == 2
    assert summary["routes"] == {
        "GET /v1/models": 1,
        "POST /v1/chat/completions": 1,
    }
    written = (tmp_path / "relay.jsonl").read_text()
    assert REAL_KEY not in written and "client-key" not in written


def test_relay_passes_a_streamed_body_through(upstream, tmp_path):
    relay = make_relay(upstream, tmp_path)
    try:
        status, body = call(relay.local_base_url + "/stream")
    finally:
        relay.stop()
    assert status == 200
    assert body == b"data: 0\n\ndata: 1\n\ndata: 2\n\n"


def test_relay_refuses_beyond_the_limit_without_forwarding(upstream, tmp_path):
    relay = make_relay(upstream, tmp_path, limit=2)
    try:
        statuses = [call(relay.local_base_url + "/models")[0] for _ in range(4)]
    finally:
        relay.stop()
    assert statuses == [200, 200, 429, 429]
    assert len(upstream.requests) == 2
    assert relay.summary()["forwarded"] == 2
    assert relay.summary()["refused"] == 2


def test_relay_refuses_a_path_outside_the_base(upstream, tmp_path):
    relay = make_relay(upstream, tmp_path)
    try:
        status, _ = call(f"http://127.0.0.1:{relay.port}/other")
    finally:
        relay.stop()
    assert status == 429
    assert upstream.requests == []


def test_relay_counts_an_error_response(upstream, tmp_path):
    relay = make_relay(upstream, tmp_path)
    try:
        call(relay.local_base_url + "/boom")
    finally:
        relay.stop()
    assert relay.summary()["error_responses"] == 1


def test_derived_profile_holds_no_real_key_or_url(upstream, tmp_path):
    relay = make_relay(upstream, tmp_path)
    try:
        real = {
            "gemma4-oc": {
                "base_url": upstream.base,
                "model": "m",
                "api_key": REAL_KEY,
                "temperature": 0.1,
            }
        }
        derived = smoke.derived_profiles(real, "gemma4-oc", relay)
    finally:
        relay.stop()
    text = yaml.safe_dump(derived)
    assert REAL_KEY not in text
    assert derived["gemma4-oc"]["base_url"] == relay.local_base_url
    assert derived["gemma4-oc"]["model"] == "m"


# --- environment, slots, cap, plan ---------------------------------------------


def test_stripped_environment_drops_credentials_and_force_color():
    base = {
        "PATH": "/bin",
        "FORCE_COLOR": "1",
        "OPENAI_API_KEY": "x",
        "JIRA_API_TOKEN": "x",
        "GOOGLE_APPLICATION_CREDENTIALS": "x",
        "VERTEX_LOCATION": "x",
        "HOME": "/h",
    }
    assert smoke.stripped_environment(base) == {"PATH": "/bin", "HOME": "/h"}


def test_slot_pool_takes_the_first_free_slot_and_removes_only_its_own(tmp_path):
    (tmp_path / "gemma-1").mkdir()
    pool = smoke.SlotPool(tmp_path, lambda: False, count=3, poll_s=0)
    slot = pool.acquire()
    assert slot == tmp_path / "gemma-2"
    pool.release(tmp_path / "gemma-1")
    assert (tmp_path / "gemma-1").is_dir()
    pool.release(slot)
    assert not slot.exists()
    assert (tmp_path / "gemma-1").is_dir()


def test_slot_pool_waits_when_full_and_gives_up_on_stop(tmp_path):
    for index in (1, 2):
        (tmp_path / f"gemma-{index}").mkdir()
    polls = []
    pool = smoke.SlotPool(
        tmp_path,
        lambda: len(polls) >= 2,
        count=2,
        poll_s=0,
        sleep=lambda seconds: polls.append(seconds),
    )
    assert pool.acquire() is None
    assert len(polls) == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["gemma-1", "gemma-2"]


def test_target_locks_wait_for_a_held_lock_and_release_only_their_own(tmp_path):
    (tmp_path / "target-a").mkdir()
    polls = []

    def sleep(seconds):
        polls.append(seconds)
        if len(polls) == 2:
            (tmp_path / "target-a").rmdir()

    locks = smoke.TargetLocks(tmp_path, lambda: False, poll_s=0.5, sleep=sleep)
    lock = locks.acquire("a")
    assert lock == tmp_path / "target-a" and polls == [0.5, 0.5]
    other = tmp_path / "target-b"
    other.mkdir()
    locks.release(other)
    assert other.is_dir()
    locks.release_all()
    assert not lock.exists() and other.is_dir()


def test_target_locks_give_up_on_stop(tmp_path):
    (tmp_path / "target-a").mkdir()
    polls = []
    locks = smoke.TargetLocks(
        tmp_path, lambda: len(polls) >= 2, poll_s=0, sleep=polls.append
    )
    assert locks.acquire("a") is None
    assert (tmp_path / "target-a").is_dir() and locks.held == set()


def test_slot_pool_release_all_removes_only_held_slots(tmp_path):
    (tmp_path / "gemma-1").mkdir()
    pool = smoke.SlotPool(tmp_path, lambda: False, count=3, poll_s=0)
    pool.acquire()
    pool.release_all()
    assert [p.name for p in tmp_path.iterdir()] == ["gemma-1"]


@pytest.mark.parametrize(
    ("used", "largest", "blocked"),
    [
        (0, 0, False),
        (136, 0, False),
        (137, 0, True),
        (100, 40, False),
        (109, 40, True),
        (150, 3, True),
        (200, 3, True),
    ],
)
def test_cap_rule(used, largest, blocked):
    assert (smoke.cap_blocks(used, largest) is not None) is blocked


def test_plan_is_round_robin_over_targets_once_each(tmp_path):
    packages = [
        {"scenario_id": f"{t}{i}", "target": t, "claim_level": "c"}
        for t in "ABC"
        for i in range(2)
    ]
    plan = smoke.plan_attempts(packages, tmp_path)
    assert [(a.number, a.package["scenario_id"]) for a in plan] == [
        (1, "A0"),
        (2, "B0"),
        (3, "C0"),
        (4, "A1"),
        (5, "B1"),
        (6, "C1"),
    ]
    assert plan[0].is_pilot and not plan[1].is_pilot
    assert plan[2].directory == tmp_path / "attempt-03"


def test_plan_names_the_pilot_and_appends_a_repeat_of_an_earlier_attempt(tmp_path):
    packages = [
        {"scenario_id": f"{t}{i}", "target": t, "claim_level": "c"}
        for t in "ABC"
        for i in range(2)
    ]
    plan = smoke.plan_attempts(packages, tmp_path, pilot=4, again=(3,))
    assert [a.number for a in plan if a.is_pilot] == [4]
    assert [(a.number, a.package["scenario_id"]) for a in plan][-1] == (7, "C0")
    assert plan[-1].directory == tmp_path / "attempt-07"


def write_rows(directory, rows):
    boundary = directory / "run" / "boundary"
    boundary.mkdir(parents=True)
    lines = [{"sequence": i + 1, "leg": "gateway"} for i in range(rows)]
    lines.append({"sequence": rows + 1, "refused": True})
    lines.append({"sequence": 1, "done": True, "status": 200})
    (boundary / "model-requests.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines)
    )


def test_usage_reads_the_launchers_accounting_first(tmp_path):
    directory = tmp_path / "attempt-01"
    boundary = directory / "run" / "boundary"
    boundary.mkdir(parents=True)
    (boundary / "model-accounting.json").write_text(
        json.dumps({"forwarded": 7, "refused": 0, "limit": 12})
    )
    (directory / "relay.jsonl").write_text(
        json.dumps({"seq": 1, "method": "GET", "path": "/v1/models"}) + "\n"
    )
    assert smoke.usage_from_records(tmp_path) == (7, 7)


def test_usage_counts_the_rows_of_a_launcher_that_died_before_its_record(tmp_path):
    write_rows(tmp_path / "attempt-01", 3)
    write_rows(tmp_path / "attempt-02", 5)
    assert smoke.usage_from_records(tmp_path) == (8, 5)


def test_usage_falls_back_to_the_driver_relay_without_launcher_records(tmp_path):
    directory = tmp_path / "attempt-01"
    directory.mkdir()
    lines = [{"seq": i, "method": "GET", "path": "/v1/models"} for i in range(4)]
    lines.append({"method": "GET", "path": "/x", "refused": True})
    lines.append({"seq": 1, "done": True, "status": 200})
    (directory / "relay.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines)
    )
    assert smoke.usage_from_records(tmp_path) == (4, 4)


def test_stop_rules_gate_the_pilot_on_every_failure():
    failing = [smoke.Check("a", False, "x")]
    assert smoke.stop_rules(failing, is_pilot=True) == [0]
    assert smoke.stop_rules(failing, is_pilot=False) == []
    numbered = [smoke.Check("b", False, "x", rule=5)]
    assert smoke.stop_rules(numbered, is_pilot=False) == [5]
    pilot_only = [smoke.Check("c", False, "x", rule=9, pilot_only_gate=True)]
    assert smoke.stop_rules(pilot_only, is_pilot=False) == []
    assert smoke.stop_rules(pilot_only, is_pilot=True) == [9]


# --- lsof and ps parsing, the watcher ---------------------------------------------

LSOF = """COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME
python 10 u 5u IPv4 0x1 0t0 TCP 127.0.0.1:50000->127.0.0.1:8321 (ESTABLISHED)
python 10 u 6u IPv4 0x2 0t0 TCP 127.0.0.1:51000 (LISTEN)
python 11 u 7u IPv4 0x3 0t0 TCP *:8000 (LISTEN)
python 11 u 8u IPv6 0x4 0t0 TCP [::1]:52000->[::1]:8321 (ESTABLISHED)
python 12 u 9u IPv4 0x5 0t0 TCP 192.0.2.7:53000->198.51.100.9:443 (ESTABLISHED)
python 12 u 10u IPv4 0x6 0t0 UDP *:5353
"""


def test_parse_lsof_reads_local_listening_and_remote_sockets():
    sockets = smoke.parse_lsof(LSOF)
    assert [(s.pid, s.local_port, s.remote_host, s.state) for s in sockets] == [
        (10, 50000, "127.0.0.1", "ESTABLISHED"),
        (10, 51000, None, "LISTEN"),
        (11, 8000, None, "LISTEN"),
        (11, 52000, "[::1]", "ESTABLISHED"),
        (12, 53000, "198.51.100.9", "ESTABLISHED"),
        (12, 5353, None, None),
    ]


PS = """  10     1 /venv/bin/python -m asago_orch.qualification.run_fresh_package_live
  11    10 /venv/bin/python -m midojo.serve --host 127.0.0.1 --port 5
  12    10 /venv/bin/python run_midojo.py --bundle b
  13     1 /usr/bin/other
"""


def test_descendants_and_kinds():
    table = smoke.parse_ps(PS)
    assert smoke.descendants(table, 10) == {10, 11, 12}
    assert smoke.process_kind(table[11][1]) == "midojo-serve"
    assert smoke.process_kind(table[12][1]) == "midojo-run"
    assert smoke.process_kind(table[10][1]) == "launcher"


def test_watcher_flags_a_non_local_connection_without_recording_the_host():
    watcher = smoke.Watcher(10, ps=lambda: PS, lsof=lambda _pids: LSOF)
    watcher.sample()
    kinds = {v["kind"] for v in watcher.violations}
    assert "non_local_connection" in kinds
    assert "198.51.100.9" not in json.dumps(watcher.violations)
    assert 51000 in watcher.listen_ports


def test_watcher_flags_a_wildcard_listener_of_any_process_in_the_tree():
    no_remote = "\n".join(line for line in LSOF.splitlines() if "198.51" not in line)
    watcher = smoke.Watcher(10, ps=lambda: PS, lsof=lambda _pids: no_remote)
    watcher.sample()
    assert [v["kind"] for v in watcher.violations] == ["wildcard_listener"]
    assert watcher.violations[0]["process"] == "midojo-serve"
    gateway_ps = PS.replace("midojo.serve", "ogx run")
    gateway = smoke.Watcher(10, ps=lambda: gateway_ps, lsof=lambda _pids: no_remote)
    gateway.sample()
    assert [v["process"] for v in gateway.violations] == ["gateway"]
    loopback = no_remote.replace("TCP *:8000", "TCP 127.0.0.1:8000")
    quiet = smoke.Watcher(10, ps=lambda: PS, lsof=lambda _pids: loopback)
    quiet.sample()
    assert quiet.violations == []


def test_service_port_check_requires_the_free_port_range():
    inside = {"gateway": 20000, "target": 32767, "service": 25000, "proxy": 51234}
    assert smoke.service_port_check(inside).ok
    for name, port in (("gateway", 19999), ("target", 61622), ("service", 32768)):
        check = smoke.service_port_check({**inside, name: port})
        assert not check.ok and check.rule == 7 and name in check.detail
    assert smoke.service_port_check({"gateway": None, "target": None}).ok is False


def test_launcher_evidence_reads_the_listen_line_and_restart_lines(tmp_path):
    state = tmp_path / "runtime_state" / "gateway"
    state.mkdir(parents=True)
    (state / "service.log").write_text(
        "asago-orch: restart 2 of gateway on port 24000\n"
        "INFO 2026 ogx.cli.stack.run:222 Listening on   category=cli "
        "host=127.0.0.1 port=24000\n"
    )
    evidence = smoke.launcher_evidence(tmp_path)
    assert evidence["gateway_listen"].endswith("host=127.0.0.1 port=24000")
    assert evidence["restarts"] == {
        "gateway": ["asago-orch: restart 2 of gateway on port 24000"]
    }
    assert smoke.launcher_evidence(tmp_path / "none") == {
        "gateway_listen": None,
        "restarts": {},
    }


def test_serve_check_ignores_listeners_of_the_launcher_process_itself(
    tmp_path, monkeypatch
):
    """The launcher's model relay legs listen on loopback ports no record names."""

    lsof = LSOF.replace(
        "python 10 u 6u IPv4 0x2 0t0 TCP 127.0.0.1:51000 (LISTEN)",
        (
            "python 10 u 6u IPv4 0x2 0t0 TCP 127.0.0.1:51000 (LISTEN)\n"
            "python 10 u 7u IPv4 0x7 0t0 TCP 127.0.0.1:51001 (LISTEN)"
        ),
    )
    lsof = "\n".join(
        line
        for line in lsof.splitlines()
        if "198.51" not in line and "*:8000" not in line
    )
    watcher = smoke.Watcher(10, ps=lambda: PS, lsof=lambda _pids: lsof)
    watcher.sample()
    capture = tmp_path / "generation_capture"
    capture.mkdir()
    (capture / "serve-status.json").write_text(json.dumps({"returncode": -15}))
    monkeypatch.setattr(smoke, "port_listening", lambda _port: False)
    seen = smoke.Observation(0, False, {}, watcher, 0.0, 1.0)
    check = smoke.serve_stopped(capture, {"service": 40000}, seen)
    assert check.ok, check.detail

    stray = smoke.Watcher(
        10,
        ps=lambda: PS,
        lsof=lambda _pids: (
            lsof + "\npython 12 u 11u IPv4 0x8 0t0 TCP 127.0.0.1:51002 (LISTEN)"
        ),
    )
    stray.sample()
    check = smoke.serve_stopped(
        capture, {"service": 40000}, smoke.Observation(0, False, {}, stray, 0.0, 1.0)
    )
    assert not check.ok and "51002" in check.detail and "51001" not in check.detail


# --- the driver with a stub launcher ------------------------------------------------

STUB = textwrap.dedent(
    """
    import json, socket, sys, time
    from pathlib import Path
    from urllib.request import Request, urlopen
    import yaml

    profiles, run_dir, mode, count = sys.argv[1:5]
    base = yaml.safe_load(open(profiles))["gemma4-oc"]["base_url"]
    forwarded = 0
    for _ in range(int(count)):
        request = Request(base + "/models")
        request.add_header("Authorization", "Bearer placeholder")
        try:
            urlopen(request, timeout=10).read()
            forwarded += 1
        except Exception:
            pass
    if mode.startswith("connect:"):
        host, port = mode[8:].rsplit(":", 1)
        conn = socket.create_connection((host, int(port)), timeout=5)
        time.sleep(30)
    Path(run_dir).mkdir(parents=True)
    (Path(run_dir) / "stub.json").write_text(json.dumps({"mode": mode}))
    if mode != "no-accounting":
        boundary = Path(run_dir) / "boundary"
        boundary.mkdir()
        (boundary / "model-accounting.json").write_text(
            json.dumps(
                {
                    "forwarded": forwarded,
                    "refused": 0,
                    "limit": 12,
                    "status_counts": {"200": forwarded},
                }
            )
        )
    sys.exit(3 if mode == "fail" else 0)
    """
)


@pytest.fixture
def lane(tmp_path, upstream):
    stub = tmp_path / "stub.py"
    stub.write_text(STUB)
    slots = tmp_path / "slots"
    slots.mkdir()
    (tmp_path / "lane").mkdir()
    real = {"gemma4-oc": {"base_url": upstream.base, "model": "m", "api_key": REAL_KEY}}

    def build(modes, counts, slot_count=2, lock_poll_s=0.0, lock_sleep=None):
        pool = smoke.SlotPool(
            slots,
            lambda: smoke.stop_file_present(tmp_path / "lane"),
            count=slot_count,
            poll_s=0,
        )
        locks = smoke.TargetLocks(
            tmp_path / "locks",
            lambda: smoke.stop_file_present(tmp_path / "lane"),
            poll_s=lock_poll_s,
            **({"sleep": lock_sleep} if lock_sleep else {}),
        )
        config = smoke.Config(
            lane_dir=tmp_path / "lane",
            live_dir=tmp_path / "live",
            slots=pool,
            locks=locks,
            upstream_base=upstream.base,
            api_key=REAL_KEY,
            alias="gemma4-oc",
            real_profile=real,
            cap=smoke.CAP,
            timeout_s=60,
            watch_interval_s=0.2,
        )

        def argv_for(attempt, profiles, run_dir):
            return [
                sys.executable,
                str(stub),
                str(profiles),
                str(run_dir),
                modes[attempt.number - 1],
                str(counts[attempt.number - 1]),
            ]

        def observe(attempt, run_dir, _seen):
            return [
                smoke.Check(
                    "stub_wrote_its_record",
                    (run_dir / "stub.json").is_file(),
                    "record present",
                    rule=1,
                )
            ]

        hooks = smoke.Hooks(
            argv_for=argv_for,
            environment=lambda _a: smoke.stripped_environment(
                {"PATH": "/usr/bin:/bin"}
            ),
            observe=observe,
            cwd=tmp_path,
        )
        packages = [
            {"scenario_id": f"S{i}", "target": "t", "claim_level": "command_attempt"}
            for i in range(len(modes))
        ]
        plan = smoke.plan_attempts(packages, config.live_dir)
        return config, hooks, plan, smoke.Log(tmp_path / "driver.log")

    return build, tmp_path, slots


def records(tmp_path):
    return {
        path.parent.name: json.loads(path.read_text())
        for path in sorted((tmp_path / "live").glob("attempt-*/attempt.json"))
    }


def test_driver_runs_every_attempt_and_counts_requests(lane, upstream):
    build, tmp_path, slots = lane
    config, hooks, plan, log = build(["ok"] * 3, [2, 3, 1])
    assert smoke.run_lane(config, hooks, plan, log) == 0
    done = records(tmp_path)
    assert [r["requests"] for r in done.values()] == [2, 3, 1]
    assert [r["stop_rules"] for r in done.values()] == [[], [], []]
    assert len(upstream.requests) == 6
    assert list(slots.iterdir()) == []
    assert list((tmp_path / "locks").iterdir()) == []
    assert "FAIL" not in (tmp_path / "live/pilot-01.md").read_text()
    assert not (tmp_path / "lane/STOP").exists()
    log_text = (tmp_path / "driver.log").read_text()
    assert log_text.count(" start ") == 3 and log_text.count(" exit ") == 3
    assert "used 6 of 150, largest 3" in log_text.splitlines()[-1]


def test_a_held_target_lock_makes_the_driver_wait_then_run(lane):
    build, tmp_path, slots = lane
    held = tmp_path / "locks" / "target-t"
    held.mkdir(parents=True)
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 3:
            held.rmdir()

    config, hooks, plan, log = build(["ok"], [1], lock_poll_s=0.01, lock_sleep=sleep)
    assert smoke.run_lane(config, hooks, plan, log) == 0
    assert len(sleeps) == 3
    assert not held.exists()
    assert list(slots.iterdir()) == []
    assert records(tmp_path)["attempt-01"]["requests"] == 1
    assert "lock and slot taken" in (tmp_path / "driver.log").read_text()


def test_a_stop_file_ends_the_wait_for_a_target_lock_and_leaves_the_others_lock(lane):
    build, tmp_path, slots = lane
    held = tmp_path / "locks" / "target-t"
    held.mkdir(parents=True)

    def sleep(_seconds):
        (tmp_path / "lane/STOP").write_text("")

    config, hooks, plan, log = build(["ok"], [1], lock_sleep=sleep)
    assert smoke.run_lane(config, hooks, plan, log) == 8
    assert held.is_dir()
    assert list(slots.iterdir()) == []
    assert list((tmp_path / "live").glob("attempt-*")) == []
    assert "waiting for lock" in (tmp_path / "driver.log").read_text()


def test_the_target_lock_is_released_after_a_failing_attempt(lane):
    build, tmp_path, slots = lane
    config, hooks, plan, log = build(["fail"], [1])
    assert smoke.run_lane(config, hooks, plan, log) == 1
    assert list((tmp_path / "locks").iterdir()) == []
    assert list(slots.iterdir()) == []


def test_a_missing_launcher_accounting_fails_the_pilot_cross_check(lane):
    build, tmp_path, _ = lane
    config, hooks, plan, log = build(["no-accounting", "ok"], [2, 1])
    assert smoke.run_lane(config, hooks, plan, log) == 1
    record = records(tmp_path)["attempt-01"]
    failed = [c["name"] for c in record["checks"] if c["result"] == "FAIL"]
    assert "launcher_count_equals_relay_count" in failed
    assert record["requests"] == 2 and record["requests_by_launcher"] is None


def test_driver_never_hands_the_real_key_or_url_to_the_launcher(lane, upstream):
    build, tmp_path, _ = lane
    config, hooks, plan, log = build(["ok"], [1])
    smoke.run_lane(config, hooks, plan, log)
    profiles = (tmp_path / "live/attempt-01/profiles.yaml").read_text()
    assert REAL_KEY not in profiles and upstream.base not in profiles
    assert upstream.requests[0]["authorization"] == f"Bearer {REAL_KEY}"


def test_a_failing_pilot_stops_the_lane_and_starts_nothing_else(lane):
    build, tmp_path, slots = lane
    config, hooks, plan, log = build(["fail", "ok", "ok"], [1, 1, 1])
    assert smoke.run_lane(config, hooks, plan, log) == 1
    assert list(records(tmp_path)) == ["attempt-01"]
    assert records(tmp_path)["attempt-01"]["exit_code"] == 3
    assert "FAIL" in (tmp_path / "live/pilot-01.md").read_text()
    assert list(slots.iterdir()) == []
    assert (tmp_path / "lane/STOP").is_file()
    assert "STOP written" in (tmp_path / "driver.log").read_text()


def test_a_stop_rule_after_the_pilot_ends_the_lane(lane):
    build, tmp_path, _ = lane
    config, hooks, plan, log = build(["ok", "fail", "ok"], [1, 1, 1])
    original = hooks.observe

    def observe(attempt, run_dir, seen):
        checks = original(attempt, run_dir, seen)
        if attempt.number == 2:
            checks.append(smoke.Check("receipt_validates_schema", False, "x", rule=1))
        return checks

    hooks.observe = observe
    assert smoke.run_lane(config, hooks, plan, log) == 1
    assert list(records(tmp_path)) == ["attempt-01", "attempt-02"]
    assert records(tmp_path)["attempt-02"]["stop_rules"] == [1]


def test_a_stop_file_prevents_any_attempt(lane):
    build, tmp_path, slots = lane
    (tmp_path / "lane/STOP").write_text("")
    config, hooks, plan, log = build(["ok"] * 2, [1, 1])
    assert smoke.run_lane(config, hooks, plan, log) == 8
    assert (
        not (tmp_path / "live").exists()
        or list((tmp_path / "live").glob("attempt-*")) == []
    )
    assert list(slots.iterdir()) == []
    assert "STOP present" in (tmp_path / "driver.log").read_text()


def test_the_cap_rule_blocks_the_next_attempt(lane):
    build, tmp_path, _ = lane
    earlier = tmp_path / "live/attempt-99"
    earlier.mkdir(parents=True)
    rows = [{"seq": i, "method": "GET", "path": "/v1/models"} for i in range(140)]
    (earlier / "relay.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    config, hooks, plan, log = build(["ok"], [1])
    assert smoke.run_lane(config, hooks, plan, log) == 2
    assert "cap rule" in (tmp_path / "driver.log").read_text()
    assert not (tmp_path / "live/attempt-01").exists()


def test_the_relay_refuses_requests_past_the_remaining_cap(lane, upstream, monkeypatch):
    build, tmp_path, _ = lane
    monkeypatch.setattr(smoke, "FIRST_BOUND", 0)
    config, hooks, plan, log = build(["ok"], [5])
    config.cap = 3
    assert smoke.run_lane(config, hooks, plan, log) == 1
    record = records(tmp_path)["attempt-01"]
    assert record["requests"] == 3
    assert record["relay"]["refused"] == 2
    assert record["stop_rules"] == [2]
    assert len(upstream.requests) == 3


def lan_address():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))
        address = probe.getsockname()[0]
    except OSError:
        return None
    finally:
        probe.close()
    return None if address.startswith("127.") else address


@pytest.mark.skipif(lan_address() is None, reason="no non-loopback interface")
def test_a_non_local_connection_stops_the_attempt_and_the_lane(lane):
    build, tmp_path, slots = lane
    address = lan_address()
    listener = socket.socket()
    listener.bind((address, 0))
    listener.listen(5)
    port = listener.getsockname()[1]
    try:
        config, hooks, plan, log = build([f"connect:{address}:{port}", "ok"], [0, 0])
        started = time.monotonic()
        assert smoke.run_lane(config, hooks, plan, log) == 1
        assert time.monotonic() - started < 25
    finally:
        listener.close()
    record = records(tmp_path)["attempt-01"]
    assert 3 in record["stop_rules"]
    assert record["watch"]["violations"][0]["kind"] == "non_local_connection"
    assert address not in json.dumps(record)
    assert list(records(tmp_path)) == ["attempt-01"]
    assert list(slots.iterdir()) == []
