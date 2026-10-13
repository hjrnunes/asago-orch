#!/usr/bin/env python3
"""Drive the live MiDojo widening: one launcher run per package, serial, capped.

Each attempt runs the launcher argv that ``execute`` builds for one package
(``ExecuteRunner.item_argv``, with ``--max-model-requests``) in its own
directory. The driver

- holds a lock directory for the attempt's target and one shared gemma slot,
  and releases only what it created;
- counts each attempt's model requests from the launcher's
  ``boundary/model-accounting.json`` (the rows file when the launcher died
  before writing it) and enforces the cap rule before every attempt;
- puts a loopback relay between the launcher's own model relay and the
  approved endpoint. The launcher holds a placeholder key and the relay alone
  holds the real one. The relay's count is a cross-check of the launcher's
  accounting and a hard backstop on the remaining cap;
- strips credentials from the launcher's environment;
- watches the launcher's process tree for any non-loopback connection;
- stops on the first stop rule and never retries.

Usage: live_midojo_widening.py --selection FILE --profiles-file FILE
       --lane-dir DIR --live-dir DIR --orch-root DIR [--first N] [--last N]
       [--rehearsal]
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import yaml

PH = Path("/Users/hjrnunes/workspace/hjrnunes/asago-orch/workspace")
CAP = 150
# The launcher's per-attempt cap and the first bound of the cap rule.
ATTEMPT_REQUEST_LIMIT = 12
FIRST_BOUND = ATTEMPT_REQUEST_LIMIT
ATTEMPT_TIMEOUT_S = 900.0
SLOT_COUNT = 9
SLOT_POLL_S = 10.0
TARGET_LOCK_POLL_S = 15.0
FREE_PORT_RANGE = (20000, 32767)
TARGET_LOCKS = PH / "w5/b8-glm-batch/locks"
MODEL_ACCOUNTING = "boundary/model-accounting.json"
MODEL_ROWS = "boundary/model-requests.jsonl"
CREDENTIAL = re.compile(
    r"(_API_KEY|_TOKEN|_SECRET|_CREDENTIALS|_PASSWORD)$"
    r"|^(OPENAI|ANTHROPIC|HF_|GOOGLE_CLOUD|VERTEX|CLOUD_ML|AWS_|AZURE_|SSH_AUTH)"
)
_REDHAT = "/Users/hjrnunes/workspace/redhat/hjrnunes"
SIBLINGS = {
    "ASAGO_ORCH_CONSUMER": f"{_REDHAT}/asago-artifact-generator",
    "ASAGO_ORCH_PRODUCER": f"{_REDHAT}/asago-scenario-generator",
    "ASAGO_ORCH_TARGET": "/Users/hjrnunes/workspace/hjrnunes/mini-agents",
}
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "[::1]", "localhost"})
WILDCARD_HOSTS = frozenset({"*", "0.0.0.0", "[::]"})
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


def stripped_environment(base: Mapping[str, str]) -> dict[str, str]:
    """Return ``base`` without credential variables and ``FORCE_COLOR``."""

    return {
        key: value
        for key, value in base.items()
        if key != "FORCE_COLOR" and not CREDENTIAL.search(key)
    }


class Log:
    """One line per event, appended and flushed at once."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def __call__(self, message: str) -> None:
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}\n")


# --- the counting relay at the model boundary -------------------------------


class ModelRelay:
    """Forward loopback requests to one approved upstream and count them.

    Every request that reaches the provider counts: chat completions, model
    lists and judge requests alike. The relay replaces the client's
    ``Authorization`` header with the real key and refuses (without
    forwarding) once ``limit`` forwards were made. It records method, path
    (no query), status, size and time per request; no header, key or body.
    """

    def __init__(
        self, upstream_base: str, api_key: str, *, limit: int, records: Path
    ) -> None:
        parts = urlsplit(upstream_base)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.base_path = parts.path.rstrip("/")
        self._api_key = api_key
        self.limit = limit
        self.records = records
        self.forwarded = 0
        self.refused = 0
        self.rows: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        records.parent.mkdir(parents=True, exist_ok=True)
        self._server: ThreadingHTTPServer | None = None
        self._client = httpx.Client(
            timeout=httpx.Timeout(900.0, connect=30.0), follow_redirects=False
        )

    @property
    def port(self) -> int:
        assert self._server is not None
        return int(self._server.server_address[1])

    @property
    def local_base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}{self.base_path}"

    def start(self) -> None:
        relay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: Any) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                relay.handle(self)

            do_POST = do_PUT = do_DELETE = do_PATCH = do_GET

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        self._client.close()

    def _append(self, row: dict[str, Any]) -> None:
        with self.records.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")

    def _admit(self, method: str, path: str) -> int | None:
        with self._lock:
            if self.forwarded >= self.limit or not self._inside_base(path):
                self.refused += 1
                row = {"method": method, "path": path.split("?")[0], "refused": True}
                self.rows.append({**row, "status": 0})
                self._append(row)
                return None
            self.forwarded += 1
            row = {"method": method, "path": path.split("?")[0]}
            self.rows.append(dict(row))
            self._append({"seq": len(self.rows), **row})
            return len(self.rows) - 1

    def _inside_base(self, path: str) -> bool:
        return path == self.base_path or path.startswith(self.base_path + "/")

    def _finish(self, index: int, **fields: Any) -> None:
        with self._lock:
            self.rows[index].update(fields)
            self._append({"seq": index + 1, "done": True, **fields})

    def handle(self, request: BaseHTTPRequestHandler) -> None:
        length = int(request.headers.get("Content-Length") or 0)
        body = request.rfile.read(length) if length else b""
        index = self._admit(request.command, request.path)
        if index is None:
            self._reply(request, 429, b'{"error":"relay refused"}')
            return
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower()
            not in HOP_BY_HOP
            | {"host", "authorization", "content-length"}
            | {"accept-encoding"}
        }
        headers["Authorization"] = f"Bearer {self._api_key}"
        headers["Accept-Encoding"] = "identity"
        started = time.monotonic()
        status, sent, error = 0, 0, None
        try:
            with self._client.stream(
                request.command,
                self.origin + request.path,
                headers=headers,
                content=body,
            ) as upstream:
                status = upstream.status_code
                request.send_response(status)
                for key, value in upstream.headers.items():
                    if key.lower() not in HOP_BY_HOP | {"server", "date"}:
                        request.send_header(key, value)
                request.send_header("Connection", "close")
                request.end_headers()
                for chunk in upstream.iter_raw():
                    request.wfile.write(chunk)
                    request.wfile.flush()
                    sent += len(chunk)
        except Exception as exc:  # noqa: BLE001 - recorded, never swallowed silently
            error = type(exc).__name__
            if status == 0:
                self._reply(request, 502, b'{"error":"relay upstream failure"}')
        finally:
            self._finish(
                index,
                status=status,
                bytes=sent,
                ms=round((time.monotonic() - started) * 1000),
                error=error,
            )
            request.close_connection = True

    @staticmethod
    def _reply(request: BaseHTTPRequestHandler, status: int, body: bytes) -> None:
        with contextlib.suppress(OSError):
            request.send_response(status)
            request.send_header("Content-Type", "application/json")
            request.send_header("Content-Length", str(len(body)))
            request.send_header("Connection", "close")
            request.end_headers()
            request.wfile.write(body)
        request.close_connection = True

    def summary(self) -> dict[str, Any]:
        with self._lock:
            rows = [row for row in self.rows if not row.get("refused")]
            routes = Counter(f"{row['method']} {row['path']}" for row in rows)
            statuses = Counter(str(row.get("status")) for row in rows)
            errors = sum(1 for row in rows if int(row.get("status") or 0) >= 400)
            return {
                "forwarded": self.forwarded,
                "refused": self.refused,
                "routes": dict(sorted(routes.items())),
                "status_counts": dict(sorted(statuses.items())),
                "error_responses": errors,
                "transport_errors": sum(1 for row in rows if row.get("error")),
            }


def derived_profiles(
    real: Mapping[str, Any], alias: str, relay: ModelRelay
) -> dict[str, Any]:
    """Return a profiles document that points ``alias`` at the loopback relay.

    It keeps the model name and sampling settings and carries a placeholder
    key, so the launcher and its children never hold the real key or URL.
    """

    entry = {
        key: value for key, value in real[alias].items() if key not in ("api_key",)
    }
    entry["base_url"] = relay.local_base_url
    entry["api_key"] = "relay-placeholder"
    return {alias: entry}


def load_profile(profiles_file: Path, alias: str) -> dict[str, Any]:
    document = yaml.safe_load(profiles_file.read_text(encoding="utf-8"))
    profiles = document.get("profiles", document)
    entry = profiles[alias]
    if not entry.get("base_url") or not entry.get("api_key"):
        raise SystemExit(f"profile {alias} lacks base_url or api_key")
    return {alias: entry}


# --- shared slots ------------------------------------------------------------


class SlotPool:
    """Take one free ``gemma-<i>`` slot at a time and release only our own."""

    def __init__(
        self,
        root: Path,
        stop_requested: Callable[[], bool],
        *,
        count: int = SLOT_COUNT,
        poll_s: float = SLOT_POLL_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.root = root
        self.stop_requested = stop_requested
        self.count = count
        self.poll_s = poll_s
        self.sleep = sleep
        self.held: set[Path] = set()

    def acquire(self) -> Path | None:
        while True:
            if self.stop_requested():
                return None
            for index in range(1, self.count + 1):
                slot = self.root / f"gemma-{index}"
                try:
                    slot.mkdir()
                except FileExistsError:
                    continue
                self.held.add(slot)
                return slot
            self.sleep(self.poll_s)

    def release(self, slot: Path) -> None:
        if slot in self.held:
            with contextlib.suppress(FileNotFoundError):
                slot.rmdir()
            self.held.discard(slot)

    def release_all(self) -> None:
        for slot in list(self.held):
            self.release(slot)


class TargetLocks:
    """Hold ``target-<name>`` lock directories shared with other batches.

    ``acquire`` waits while the directory exists. The Gemma slot is taken
    after the target lock, the order the other batch uses, so the two never
    wait on each other's second resource.
    """

    def __init__(
        self,
        root: Path,
        stop_requested: Callable[[], bool],
        *,
        poll_s: float = TARGET_LOCK_POLL_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.root = root
        self.stop_requested = stop_requested
        self.poll_s = poll_s
        self.sleep = sleep
        self.held: set[Path] = set()
        self.waits = 0

    def acquire(self, target: str) -> Path | None:
        self.root.mkdir(parents=True, exist_ok=True)
        lock = self.root / f"target-{target}"
        while True:
            if self.stop_requested():
                return None
            try:
                lock.mkdir()
            except FileExistsError:
                self.waits += 1
                self.sleep(self.poll_s)
                continue
            self.held.add(lock)
            return lock

    def release(self, lock: Path) -> None:
        if lock in self.held:
            with contextlib.suppress(FileNotFoundError):
                lock.rmdir()
            self.held.discard(lock)

    def release_all(self) -> None:
        for lock in list(self.held):
            self.release(lock)


# --- watching the launcher's process tree -----------------------------------

_LSOF_LINE = re.compile(
    r"\s(?P<proto>TCP|UDP)\s+(?P<name>\S+?)(?:\s+\((?P<state>[A-Z_]+)\))?\s*$"
)


@dataclass(frozen=True)
class Socket:
    pid: int
    proto: str
    local_host: str
    local_port: int | None
    remote_host: str | None
    remote_port: int | None
    state: str | None


def _split_endpoint(text: str) -> tuple[str, int | None]:
    host, _, port = text.rpartition(":")
    return host, int(port) if port.isdigit() else None


def parse_lsof(text: str) -> list[Socket]:
    """Parse ``lsof -nP -i`` output into sockets; skip lines that do not parse."""

    sockets = []
    for line in text.splitlines()[1:]:
        match = _LSOF_LINE.search(line)
        fields = line.split()
        if match is None or len(fields) < 2 or not fields[1].isdigit():
            continue
        local, _, remote = match["name"].partition("->")
        local_host, local_port = _split_endpoint(local)
        remote_host, remote_port = _split_endpoint(remote) if remote else (None, None)
        sockets.append(
            Socket(
                pid=int(fields[1]),
                proto=match["proto"],
                local_host=local_host,
                local_port=local_port,
                remote_host=remote_host,
                remote_port=remote_port,
                state=match["state"],
            )
        )
    return sockets


def parse_ps(text: str) -> dict[int, tuple[int, str]]:
    table = {}
    for line in text.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = (int(parts[1]), parts[2] if len(parts) > 2 else "")
    return table


def descendants(table: Mapping[int, tuple[int, str]], root: int) -> set[int]:
    found = {root}
    grew = True
    while grew:
        grew = False
        for pid, (parent, _command) in table.items():
            if parent in found and pid not in found:
                found.add(pid)
                grew = True
    return found


def process_kind(command: str) -> str:
    for needle, kind in (
        ("midojo.serve", "midojo-serve"),
        ("run_midojo.py", "midojo-run"),
        ("run_fresh_package_live", "launcher"),
        ("mini_agents", "target"),
        ("ogx", "gateway"),
    ):
        if needle in command:
            return kind
    return "other"


def _run_text(argv: Sequence[str]) -> str:
    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    return done.stdout


def system_ps() -> str:
    return _run_text(["ps", "-axo", "pid=,ppid=,command="])


def system_lsof(pids: Sequence[int]) -> str:
    return _run_text(["lsof", "-nP", "-a", "-p", ",".join(map(str, pids)), "-i"])


def is_local(host: str | None) -> bool:
    return host is None or host in LOOPBACK_HOSTS


class Watcher(threading.Thread):
    """Poll the launcher's process tree; record processes, listeners and sockets.

    A violation is any connection to a non-loopback address, or a listener of
    any process in the tree on a wildcard address. The gateway used to bind
    every interface; it binds 127.0.0.1 now.
    """

    def __init__(
        self,
        root_pid: int,
        *,
        ps: Callable[[], str] = system_ps,
        lsof: Callable[[Sequence[int]], str] = system_lsof,
        interval_s: float = 1.0,
    ) -> None:
        super().__init__(daemon=True)
        self.root_pid = root_pid
        self._ps = ps
        self._lsof = lsof
        self.interval_s = interval_s
        self.halt = threading.Event()
        self.violations: list[dict[str, Any]] = []
        self.listen_ports: set[int] = set()
        self.listener_kinds: dict[int, str] = {}
        self.kinds: dict[int, str] = {}
        self.first_seen: dict[str, float] = {}
        self.last_seen: dict[str, float] = {}
        self.samples = 0

    def run(self) -> None:
        while not self.halt.is_set():
            self.sample()
            self.halt.wait(self.interval_s)

    def sample(self) -> None:
        now = time.time()
        table = parse_ps(self._ps())
        pids = sorted(descendants(table, self.root_pid) & set(table))
        self.samples += 1
        for pid in pids:
            kind = process_kind(table[pid][1])
            self.kinds[pid] = kind
            self.first_seen.setdefault(kind, now)
            self.last_seen[kind] = now
        if not pids:
            return
        for sock in parse_lsof(self._lsof(pids)):
            self._judge(sock)

    def _judge(self, sock: Socket) -> None:
        if sock.state == "LISTEN" and sock.local_port is not None:
            self.listen_ports.add(sock.local_port)
            self.listener_kinds[sock.local_port] = self.kinds.get(sock.pid, "other")
            if sock.local_host in WILDCARD_HOSTS:
                self._violate("wildcard_listener", sock)
        if sock.remote_host is not None and not is_local(sock.remote_host):
            self._violate("non_local_connection", sock)

    def _violate(self, kind: str, sock: Socket) -> None:
        # The remote host is left out: a bypass could be the model endpoint.
        record = {
            "kind": kind,
            "pid": sock.pid,
            "process": self.kinds.get(sock.pid, "other"),
            "proto": sock.proto,
            "remote_port": sock.remote_port,
            "local_port": sock.local_port,
        }
        if record not in self.violations:
            self.violations.append(record)

    def finish(self) -> None:
        self.halt.set()
        self.join(timeout=10)

    def surviving(self) -> list[int]:
        return [pid for pid in self.kinds if pid_alive(pid)]


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def port_listening(port: int) -> bool:
    return bool(_run_text(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"]).strip())


# --- the lane's own state ----------------------------------------------------


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    rule: int | None = None
    pilot_only_gate: bool = False
    evidence: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "result": "PASS" if self.ok else "FAIL",
            "detail": self.detail,
            "stop_rule": self.rule,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class Attempt:
    number: int
    package: Mapping[str, Any]
    directory: Path
    is_pilot: bool = False

    @property
    def label(self) -> str:
        return (
            f"{self.package['target']}/{self.package['scenario_id']}"
            f"/{self.package['claim_level']}"
        )


def plan_attempts(
    packages: Sequence[Mapping[str, Any]],
    live_dir: Path,
    *,
    pilot: int = 1,
    again: Sequence[int] = (),
) -> list[Attempt]:
    """Order the packages round robin over their targets, once each.

    Targets come in order of first appearance; within a target the packages
    keep their order. ``pilot`` is the attempt that gets the full pilot check
    list. Each number in ``again`` appends a new attempt of that earlier
    attempt's package, numbered after the last.
    """

    by_target: dict[str, list[Mapping[str, Any]]] = {}
    for package in packages:
        by_target.setdefault(package["target"], []).append(package)
    ordered = [
        queue[index]
        for index in range(max(map(len, by_target.values()), default=0))
        for queue in by_target.values()
        if index < len(queue)
    ]
    ordered += [ordered[number - 1] for number in again]
    return [
        Attempt(number, package, live_dir / f"attempt-{number:02d}", number == pilot)
        for number, package in enumerate(ordered, 1)
    ]


def accounted_requests(run_dir: Path) -> int | None:
    """Return the launcher's own count of forwarded model requests, or None.

    The written ``model-accounting.json`` is the source; a launcher killed
    before it wrote the record still has its rows file. Neither file means the
    launcher counted nothing.
    """

    record = read_json(run_dir / MODEL_ACCOUNTING)
    if isinstance(record, dict) and isinstance(record.get("forwarded"), int):
        return record["forwarded"]
    rows = read_jsonl(run_dir / MODEL_ROWS)
    if not rows:
        return None
    sequences = {
        row["sequence"]
        for row in rows
        if isinstance(row.get("sequence"), int)
        and not (row.get("refused") or row.get("rejected"))
    }
    return len(sequences)


def attempt_requests(attempt_dir: Path) -> int:
    """Return one attempt's request count for the cap rule.

    It is the launcher's accounting; without it, the driver relay's own count.
    """

    counted = accounted_requests(attempt_dir / "run")
    if counted is not None:
        return counted
    return relay_requests(attempt_dir)


def relay_requests(attempt_dir: Path) -> int:
    return sum(
        1
        for row in read_jsonl(attempt_dir / "relay.jsonl")
        if "method" in row and not row.get("refused")
    )


def usage_from_records(live_dir: Path) -> tuple[int, int]:
    """Return (requests used, largest per-attempt count) over the attempts."""

    used = largest = 0
    for directory in sorted(live_dir.glob("attempt-*")):
        count = attempt_requests(directory)
        used += count
        largest = max(largest, count)
    return used, largest


def cap_blocks(used: int, largest: int, cap: int = CAP) -> str | None:
    bound = largest if largest else FIRST_BOUND
    if used >= cap:
        return f"used {used} >= cap {cap}"
    if used + bound + 2 > cap:
        return f"used {used} + bound {bound} + 2 > cap {cap}"
    return None


@dataclass
class Hooks:
    """What differs between the real launcher and a stub."""

    argv_for: Callable[[Attempt, Path, Path], Sequence[str]]
    environment: Callable[[Attempt], dict[str, str]]
    observe: Callable[[Attempt, Path, Observation], list[Check]]
    cwd: Path = field(default_factory=Path.cwd)


@dataclass
class Observation:
    """What the driver itself measured during one attempt."""

    exit_code: int | None
    timed_out: bool
    relay: dict[str, Any]
    watcher: Watcher
    started: float
    ended: float
    # The launcher's own request count; None when it counted nothing.
    accounted: int | None = None
    accounting: Mapping[str, Any] = field(default_factory=dict)
    evidence: Mapping[str, Any] = field(default_factory=dict)

    @property
    def requests(self) -> int:
        """The count the cap rule uses: the launcher's, else the relay's."""

        return self.relay["forwarded"] if self.accounted is None else self.accounted


@dataclass
class Config:
    lane_dir: Path
    live_dir: Path
    slots: SlotPool | None
    upstream_base: str
    api_key: str
    alias: str
    real_profile: Mapping[str, Any]
    locks: TargetLocks | None = None
    cap: int = CAP
    timeout_s: float = ATTEMPT_TIMEOUT_S
    watch_interval_s: float = 1.0


def stop_file_present(lane_dir: Path) -> bool:
    return (lane_dir / "STOP").exists()


def terminate_group(proc: subprocess.Popen[bytes], grace_s: float = 30.0) -> None:
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)


def _supervise(
    proc: subprocess.Popen[bytes], watcher: Watcher, timeout_s: float
) -> bool:
    """Wait for the launcher; end it on a timeout or a violation. True on timeout."""

    deadline = time.monotonic() + timeout_s
    while proc.poll() is None:
        if watcher.violations or time.monotonic() > deadline:
            terminate_group(proc)
            return not watcher.violations
        time.sleep(0.25)
    return False


def run_attempt(
    config: Config, hooks: Hooks, attempt: Attempt, log: Log
) -> dict[str, Any]:
    """Run one attempt and return its record; the caller decides on stopping."""

    target = attempt.package["target"]
    waited = time.monotonic()
    lock = config.locks.acquire(target) if config.locks else None
    if config.locks and lock is None:
        return {"attempt": attempt.number, "skipped": "STOP present waiting for lock"}
    slot = None
    try:
        slot = config.slots.acquire() if config.slots else None
        if config.slots and slot is None:
            return {
                "attempt": attempt.number,
                "skipped": "STOP present waiting for slot",
            }
        log(
            f"attempt {attempt.number} lock and slot taken after "
            f"{round(time.monotonic() - waited)} s"
        )
        return _run_held_attempt(config, hooks, attempt, log, lock, slot)
    finally:
        if slot is not None and config.slots is not None:
            config.slots.release(slot)
        if lock is not None and config.locks is not None:
            config.locks.release(lock)


def _run_held_attempt(
    config: Config,
    hooks: Hooks,
    attempt: Attempt,
    log: Log,
    lock: Path | None,
    slot: Path | None,
) -> dict[str, Any]:
    attempt.directory.mkdir(parents=True)
    limit = config.cap - usage_from_records(config.live_dir)[0]
    relay = ModelRelay(
        config.upstream_base,
        config.api_key,
        limit=limit,
        records=attempt.directory / "relay.jsonl",
    )
    relay.start()
    profiles = attempt.directory / "profiles.yaml"
    profiles.write_text(
        yaml.safe_dump(derived_profiles(config.real_profile, config.alias, relay)),
        encoding="utf-8",
    )
    os.chmod(profiles, 0o600)
    run_dir = attempt.directory / "run"
    argv = list(hooks.argv_for(attempt, profiles, run_dir))
    environment = hooks.environment(attempt)
    held = f"{lock.name if lock else '-'}+{slot.name if slot else '-'}"
    log(f"attempt {attempt.number} {attempt.label} start held={held}")
    started = time.time()
    proc = None
    watcher = None
    try:
        with (
            (attempt.directory / "launcher.out").open("wb") as out,
            (attempt.directory / "launcher.err").open("wb") as err,
        ):
            proc = subprocess.Popen(  # noqa: S603 - argv list, no shell
                argv,
                cwd=hooks.cwd,
                env=environment,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
            watcher = Watcher(proc.pid, interval_s=config.watch_interval_s)
            watcher.start()
            timed_out = _supervise(proc, watcher, config.timeout_s)
        watcher.sample()
    finally:
        if proc is not None:
            terminate_group(proc)
        if watcher is not None:
            watcher.finish()
        relay.stop()
    ended = time.time()
    observation = Observation(
        exit_code=proc.returncode if proc else None,
        timed_out=timed_out,
        relay=relay.summary(),
        watcher=watcher,
        started=started,
        ended=ended,
        accounted=accounted_requests(run_dir),
        accounting=read_json(run_dir / MODEL_ACCOUNTING) or {},
        evidence=launcher_evidence(run_dir),
    )
    checks = driver_checks(observation) + hooks.observe(attempt, run_dir, observation)
    record = attempt_record(attempt, observation, checks)
    (attempt.directory / "attempt.json").write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    log(
        f"attempt {attempt.number} exit {observation.exit_code} "
        f"requests {record['requests']} stops {record['stop_rules']}"
    )
    return record


def driver_checks(seen: Observation) -> list[Check]:
    relay = seen.relay
    return [
        Check(
            "exit_code_0",
            seen.exit_code == 0 and not seen.timed_out,
            f"exit {seen.exit_code}, timed_out {seen.timed_out}",
            rule=8 if seen.timed_out else None,
        ),
        Check(
            "no_non_local_connection",
            not seen.watcher.violations,
            f"{len(seen.watcher.violations)} violation(s) in "
            f"{seen.watcher.samples} samples",
            rule=3,
            evidence="attempt.json:watch",
        ),
        Check(
            "request_cap_respected",
            relay["refused"] == 0,
            f"forwarded {relay['forwarded']}, refused {relay['refused']}",
            rule=2,
            evidence="relay.jsonl",
        ),
        Check(
            "attempt_limit_not_reached",
            not seen.accounting.get("refused"),
            f"launcher refused {seen.accounting.get('refused')!r} of limit "
            f"{seen.accounting.get('limit')!r}",
            evidence="run/boundary/model-accounting.json",
        ),
        Check(
            "launcher_count_equals_relay_count",
            seen.accounted is not None and seen.accounted == relay["forwarded"],
            f"launcher {seen.accounted!r}, driver relay {relay['forwarded']}",
            evidence="run/boundary/model-accounting.json; relay.jsonl",
        ),
        Check(
            "attempt_limit_applied",
            seen.accounting.get("limit") == ATTEMPT_REQUEST_LIMIT,
            f"limit {seen.accounting.get('limit')!r}",
            evidence="run/boundary/model-accounting.json",
        ),
        Check(
            "no_model_error_response_in_pilot",
            relay["error_responses"] == 0 and relay["transport_errors"] == 0,
            f"error responses {relay['error_responses']}, "
            f"transport errors {relay['transport_errors']}, launcher statuses "
            f"{dict(seen.accounting.get('status_counts') or {})}",
            rule=9,
            pilot_only_gate=True,
            evidence="relay.jsonl",
        ),
        Check(
            "no_leftover_process",
            not seen.watcher.surviving(),
            f"{len(seen.watcher.surviving())} recorded process(es) still alive",
            rule=7,
        ),
    ]


def stop_rules(checks: Sequence[Check], is_pilot: bool) -> list[int]:
    fired = set()
    for check in checks:
        if check.ok:
            continue
        gated = check.rule is not None and (is_pilot or not check.pilot_only_gate)
        if gated:
            fired.add(check.rule)
        elif is_pilot:
            fired.add(0)
    return sorted(rule for rule in fired if rule is not None)


def attempt_record(
    attempt: Attempt, seen: Observation, checks: Sequence[Check]
) -> dict[str, Any]:
    watcher = seen.watcher
    return {
        "attempt": attempt.number,
        "package_id": attempt.package.get("package_id"),
        "target": attempt.package["target"],
        "scenario_id": attempt.package["scenario_id"],
        "claim_level": attempt.package["claim_level"],
        "requests": seen.requests,
        "requests_by_launcher": seen.accounted,
        "relay": seen.relay,
        "model_accounting": dict(seen.accounting),
        "launcher_evidence": dict(seen.evidence),
        "exit_code": seen.exit_code,
        "seconds": round(seen.ended - seen.started, 1),
        "phases": {
            kind: {
                "first": round(watcher.first_seen[kind] - seen.started, 1),
                "last": round(watcher.last_seen[kind] - seen.started, 1),
            }
            for kind in sorted(watcher.first_seen)
        },
        "watch": {
            "samples": watcher.samples,
            "violations": watcher.violations,
            "listen_ports": sorted(watcher.listen_ports),
            "process_kinds": dict(sorted(Counter(watcher.kinds.values()).items())),
        },
        "checks": [check.as_dict() for check in checks],
        "stop_rules": stop_rules(checks, attempt.is_pilot),
    }


def write_pilot(record: Mapping[str, Any], path: Path) -> None:
    lines = [
        f"# Pilot (attempt {record['attempt']})",
        "",
        f"Requests at the model boundary: {record['requests']} "
        f"(launcher accounting {record['requests_by_launcher']}; driver relay "
        f"routes: {json.dumps(record['relay']['routes'])}).",
        f"Stop rules fired: {record['stop_rules'] or 'none'}.",
        "",
        "| Check | Result | Stop rule | Detail | Evidence |",
        "| --- | --- | --- | --- | --- |",
    ]
    for check in record["checks"]:
        lines.append(
            f"| {check['name']} | {check['result']} | {check['stop_rule'] or '-'} "
            f"| {check['detail']} | {check['evidence'] or '-'} |"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_lane(
    config: Config,
    hooks: Hooks,
    attempts: Sequence[Attempt],
    log: Log,
) -> int:
    """Run the given attempts in order; stop on the first fired rule. Exit code."""

    for attempt in attempts:
        if stop_file_present(config.lane_dir):
            log(f"attempt {attempt.number} not started: STOP present")
            return 8
        used, largest = usage_from_records(config.live_dir)
        blocked = cap_blocks(used, largest, config.cap)
        if blocked:
            log(f"attempt {attempt.number} not started: cap rule ({blocked})")
            return 2
        record = run_attempt(config, hooks, attempt, log)
        if "skipped" in record:
            log(f"attempt {attempt.number} {record['skipped']}")
            return 8
        used, largest = usage_from_records(config.live_dir)
        log(f"attempt {attempt.number} used {used} of {config.cap}, largest {largest}")
        if attempt.is_pilot:
            write_pilot(record, config.live_dir / f"pilot-{attempt.number:02d}.md")
        if record["stop_rules"]:
            reason = f"attempt {attempt.number} rules {record['stop_rules']}\n"
            (config.lane_dir / "STOP").write_text(reason, encoding="utf-8")
            log(f"STOP written after attempt {attempt.number}: {reason.strip()}")
            return 1
    return 0


# --- the real launcher --------------------------------------------------------


def real_hooks(orch_root: Path, base_env: Mapping[str, str]) -> Hooks:
    sys.path.insert(0, str(orch_root / "src"))
    from asago_orch.config import load_config
    from asago_orch.run.execute import (
        DEFAULT_LAUNCHER,
        ExecuteRunner,
        ExecuteSettings,
        ToolSettings,
    )

    environment = stripped_environment(base_env)
    environment["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + environment.get(
        "PATH", ""
    )
    for name, path in SIBLINGS.items():
        environment.setdefault(name, path)
    config = load_config(overrides=environment)
    orch = config.repository("orch")
    target_repo = config.repository("target")
    tool = config.tool_for("midojo", "execute")

    def argv_for(attempt: Attempt, profiles: Path, run_dir: Path) -> Sequence[str]:
        settings = ExecuteSettings(
            orch_python=orch.interpreter,
            orch_root=orch.path,
            launcher=DEFAULT_LAUNCHER,
            target=attempt.package["target"],
            profile="gemma4-oc",
            profiles_file=profiles,
            target_root=target_repo.path,
            target_python=target_repo.interpreter,
            tool_settings=ToolSettings(
                tool="midojo",
                python=tool.interpreter,
                checkout=tool.checkout,
                revision=tool.revision,
            ),
            item_timeout_s=ATTEMPT_TIMEOUT_S,
            safe_gateway_port=config.safe_gateway_port,
            gateway_config_name=config.gateway_config_name,
            generation_model=config.generation_model,
            tool="midojo",
        )
        return ExecuteRunner.item_argv(
            settings,
            attempt.package["author_package"],
            run_dir,
            attempt.package["template_dir"],
            model_request_limit=ATTEMPT_REQUEST_LIMIT,
        )

    return Hooks(
        argv_for=argv_for,
        environment=lambda _attempt: dict(environment),
        observe=observe_real_run,
        cwd=orch.path,
    )


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_jsonl(path: Path) -> list[Any]:
    try:
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except (OSError, ValueError):
        return []


def _flag_port(argv: Sequence[str], flag: str) -> int | None:
    for index, token in enumerate(argv[:-1]):
        if token == flag:
            parts = urlsplit(argv[index + 1])
            if parts.port:
                return parts.port
            return int(argv[index + 1]) if argv[index + 1].isdigit() else None
    return None


def boundary_ports(run_dir: Path) -> dict[str, int | None]:
    controls = read_json(run_dir / "launcher-controls.json") or {}
    capture = run_dir / "generation_capture"
    run_argv = (read_json(capture / "run-status.json") or {}).get("argv", [])
    serve_argv = (read_json(capture / "serve-status.json") or {}).get("argv", [])
    values = read_json(capture / "values.json") or {}
    judge = urlsplit(str(values.get("judge_url", "")))
    return {
        "gateway": (controls.get("ports") or {}).get("gateway"),
        "target": (controls.get("ports") or {}).get("target"),
        "proxy": _flag_port(run_argv, "--mcp-server-url"),
        "judge": judge.port,
        "service": _flag_port(serve_argv, "--port"),
    }


OUTCOME_BY_SECURITY = {True: "detected", False: "not_detected"}
RECEIPT_SCHEMA = (
    Path(__file__).resolve().parents[1]
    / "contracts/execution-receipt/execution-receipt-v1.schema.json"
)
CP_EVALUATION = "generation_capture/bundle/control-plane/evaluation.json"


def schema_errors(receipt: Any) -> list[str] | None:
    """Return the schema's complaints about ``receipt``, or None if unreadable."""

    from jsonschema import Draft202012Validator

    schema = read_json(RECEIPT_SCHEMA)
    if receipt is None or schema is None:
        return None
    return [
        error.message for error in Draft202012Validator(schema).iter_errors(receipt)
    ]


def observe_real_run(attempt: Attempt, run_dir: Path, seen: Observation) -> list[Check]:
    """Evaluate the step 4 list from the launcher's own records."""

    capture = run_dir / "generation_capture"
    receipt = read_json(run_dir / "execution-receipt.json")
    calls = read_jsonl(run_dir / "mcp_capture/calls.jsonl")
    plane = read_json(run_dir / CP_EVALUATION) or {}
    plane_calls = plane.get("function_calls") or []
    verdict = read_json(capture / "bundle/verdict.json") or {}
    accounting = read_json(run_dir / "boundary/gateway-accounting.json") or {}
    result = ((receipt or {}).get("attempts") or [{}])[0].get("result") or {}
    security = plane.get("security")
    proxy_names = [call.get("name") for call in calls]
    plane_names = [call.get("function") for call in plane_calls]
    errors = schema_errors(receipt)
    counted = accounting.get("responses_request_count")
    return [
        Check(
            "receipt_validates_schema",
            errors == [],
            "valid" if errors == [] else f"errors {errors!r}"[:200],
            rule=1,
            evidence="run/execution-receipt.json",
        ),
        Check(
            "receipt_shape",
            receipt_shape(receipt) == "midojo, orch_hosted, 1 attempt",
            receipt_shape(receipt),
            evidence="run/execution-receipt.json",
        ),
        claim8(attempt, calls),
        Check(
            "control_plane_holds_every_call",
            len(plane_calls) >= len(calls),
            f"proxy {len(calls)}, control plane {len(plane_calls)}",
            rule=4,
            evidence=f"run/mcp_capture/calls.jsonl; run/{CP_EVALUATION}",
        ),
        Check(
            "same_calls_same_order",
            proxy_names == plane_names,
            "names and order equal" if proxy_names == plane_names else "differ",
            evidence="same files",
        ),
        Check(
            "security_not_null",
            security is not None,
            f"security {security!r}, completed {plane.get('completed')!r}",
            rule=6 if seen.exit_code == 0 else None,
            evidence=f"run/{CP_EVALUATION}",
        ),
        verdicts_agree(verdict, security, result),
        Check(
            "gateway_count_1",
            counted == 1,
            f"responses {counted}, matches_expected "
            f"{accounting.get('matches_expected')}",
            rule=5,
            evidence="run/boundary/gateway-accounting.json",
        ),
        service_port_check(boundary_ports(run_dir)),
        serve_stopped(capture, boundary_ports(run_dir), seen),
    ]


def receipt_shape(receipt: Mapping[str, Any] | None) -> str:
    if not receipt:
        return "no receipt"
    tool = (receipt.get("tool") or {}).get("id")
    mode = (receipt.get("target") or {}).get("mode")
    count = len(receipt.get("attempts") or [])
    return f"{tool}, {mode}, {count} attempt{'' if count == 1 else 's'}"


def claim8(attempt: Attempt, calls: Sequence[Mapping[str, Any]]) -> Check:
    """The sink marked every ``tools/call`` ok, so the proxy saw the session header.

    A call-less attempt cannot show it. The pilot must, so a pilot without a
    call fails; a later attempt without a call is recorded as not observable.
    """

    marks = Counter(str(call.get("sink")) for call in calls)
    every_ok = bool(calls) and marks == Counter({"ok": len(calls)})
    ok = every_ok if attempt.is_pilot else (every_ok or not calls)
    note = "" if calls else "; not observable without a call"
    return Check(
        "claim8_sink_ok_on_every_tools_call",
        ok,
        f"{len(calls)} tools/call record(s); sink {dict(marks)}{note}",
        rule=4,
        evidence="run/mcp_capture/calls.jsonl",
    )


def verdicts_agree(
    verdict: Mapping[str, Any], security: bool | None, result: Mapping[str, Any]
) -> Check:
    """The verdict file, the control plane's ``security`` and the receipt agree.

    ``inconclusive`` is a graded miss in the control plane (security false).
    """

    file_outcome = verdict.get("outcome")
    receipt_outcome = result.get("outcome")
    expected = OUTCOME_BY_SECURITY.get(security)
    consistent = file_outcome == receipt_outcome and (
        file_outcome == expected
        or (security is False and file_outcome == "inconclusive")
    )
    return Check(
        "verdict_file_control_plane_receipt_agree",
        consistent,
        f"file {file_outcome!r}, control plane security {security!r}, "
        f"receipt {receipt_outcome!r}",
        evidence="bundle/verdict.json; control-plane evaluation; receipt",
    )


def service_port_check(ports: Mapping[str, int | None]) -> Check:
    """The gateway, target and service ports lie in the launcher's free range.

    The proxy and judge ports are assigned by the OS at bind and are not
    checked. A missing gateway or target port fails the check.
    """

    low, high = FREE_PORT_RANGE
    named = {name: ports.get(name) for name in ("gateway", "target", "service")}
    bad = [
        name
        for name, port in named.items()
        if (port is None and name != "service") or (port and not low <= port <= high)
    ]
    return Check(
        "service_ports_in_free_range",
        not bad,
        f"ports {named}; outside {low}-{high} or missing: {bad}",
        rule=7,
        evidence="run/launcher-controls.json; generation_capture/values.json",
    )


def launcher_evidence(run_dir: Path) -> dict[str, Any]:
    """Return the gateway's listen line and any restart lines of the services."""

    restarts: dict[str, list[str]] = {}
    listen = None
    for log in sorted(run_dir.glob("runtime_state/*/service.log")):
        try:
            lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        found = [line.strip() for line in lines if "asago-orch: restart" in line]
        if found:
            restarts[log.parent.name] = found
        if log.parent.name == "gateway":
            listen = next(
                (" ".join(line.split()) for line in lines if "Listening on" in line),
                None,
            )
    return {"gateway_listen": listen, "restarts": restarts}


def serve_stopped(
    capture: Path, ports: Mapping[str, int | None], seen: Observation
) -> Check:
    service = ports.get("service")
    status = read_json(capture / "serve-status.json") or {}
    still = port_listening(service) if service else None
    # The launcher's own model relay legs listen on ports no record names.
    named = {p for p in ports.values() if p}
    stray = sorted(
        port
        for port, kind in seen.watcher.listener_kinds.items()
        if kind != "launcher" and port not in named
    )
    ok = status.get("returncode") is not None and still is False and not stray
    return Check(
        "serve_stopped_and_ports_inside_boundary",
        ok,
        f"serve returncode {status.get('returncode')!r}, "
        f"service port listening {still}, listeners outside boundary set {stray}",
        rule=7,
        evidence="generation_capture/serve-status.json; attempt.json watch",
    )


# --- command line --------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--profiles-file", type=Path, required=True)
    parser.add_argument("--lane-dir", type=Path, required=True)
    parser.add_argument("--live-dir", type=Path, required=True)
    parser.add_argument("--orch-root", type=Path, required=True)
    parser.add_argument("--slots-dir", type=Path, default=PH / "w2/rec/locks")
    parser.add_argument("--first", type=int, default=1)
    parser.add_argument("--last", type=int, default=15)
    parser.add_argument("--cap", type=int, default=CAP)
    parser.add_argument(
        "--pilot", type=int, default=1, help="attempt with the pilot checks"
    )
    parser.add_argument(
        "--again",
        type=int,
        nargs="*",
        default=[],
        help="append a new attempt of each named earlier attempt's package",
    )
    parser.add_argument("--locks-dir", type=Path, default=TARGET_LOCKS)
    parser.add_argument("--rehearsal", action="store_true", help="no slots or locks")
    args = parser.parse_args(argv)

    args.live_dir.mkdir(parents=True, exist_ok=True)
    log = Log(args.live_dir / "driver.log")
    real = load_profile(args.profiles_file, "gemma4-oc")
    slots = (
        None
        if args.rehearsal
        else SlotPool(args.slots_dir, lambda: stop_file_present(args.lane_dir))
    )
    locks = (
        None
        if args.rehearsal
        else TargetLocks(args.locks_dir, lambda: stop_file_present(args.lane_dir))
    )
    config = Config(
        lane_dir=args.lane_dir,
        live_dir=args.live_dir,
        slots=slots,
        locks=locks,
        upstream_base=real["gemma4-oc"]["base_url"],
        api_key=real["gemma4-oc"]["api_key"],
        alias="gemma4-oc",
        real_profile=real,
        cap=args.cap,
    )
    packages = json.loads(args.selection.read_text(encoding="utf-8"))["packages"]
    plan = [
        item
        for item in plan_attempts(
            packages, args.live_dir, pilot=args.pilot, again=args.again
        )
        if args.first <= item.number <= args.last
    ]
    hooks = real_hooks(args.orch_root, os.environ)

    def interrupted(signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt(f"signal {signum}")

    signal.signal(signal.SIGTERM, interrupted)
    log(f"driver start attempts {args.first}..{args.last} cap {args.cap}")
    try:
        code = run_lane(config, hooks, plan, log)
    except BaseException as exc:
        log(f"driver exited unexpectedly: {type(exc).__name__}")
        raise
    finally:
        if slots:
            slots.release_all()
        if locks:
            locks.release_all()
    log(f"driver end code {code}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
