"""The remote interceptor service orch starts around an opted-in item.

``fake_intercept_serve`` writes an executable that stands in for MiDojo's
``midojo-intercept-serve``: it binds the port it is given, prints the ready
line with the binding URL, and writes its own credential to its log, as a
careless service might, so the scrub shows. It records the environment it was
started with when ``FAKE_INTERCEPT_RECORD`` names a file. ``FAKE_INTERCEPT_MODE``
``exit`` exits 1 before it listens, and ``silent`` listens without printing
the ready line. Nothing leaves ``127.0.0.1``.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from asago_orch.qualification.interceptor_service import (
    CREDENTIAL_ENV,
    LOG_NAME,
    STATE_DIR,
    URL_ENV,
    InterceptorEndpoint,
    InterceptorService,
    InterceptorServiceError,
)
from asago_orch.qualification.safe_lifecycle import port_is_listening

FAKE_INTERCEPT_SERVE = """
import json, os, signal, socket, sys, time
from pathlib import Path

argv = sys.argv[1:]
port = int(argv[argv.index("--port") + 1])
record = os.environ.get("FAKE_INTERCEPT_RECORD")
if record:
    Path(record).write_text(json.dumps(dict(os.environ)))
credential = os.environ.get("MIDOJO_INTERCEPTOR_CREDENTIAL", "")
sys.stderr.write("credential " + credential + "\\n")
sys.stderr.flush()
mode = os.environ.get("FAKE_INTERCEPT_MODE", "serve")
if mode == "exit":
    sys.exit(1)

listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", port))
listener.listen()


def stop(_signum, _frame):
    listener.close()
    sys.exit(0)


signal.signal(signal.SIGTERM, stop)
if mode != "silent":
    url = f"http://127.0.0.1:{port}/v1/bindings"
    print(f"midojo-intercept-serve listening on {url}", flush=True)
while True:
    time.sleep(0.05)
"""


def fake_intercept_serve(directory: Path) -> Path:
    """Write the stand-in for ``midojo-intercept-serve``; return it."""

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "midojo-intercept-serve"
    path.write_text(f"#!{sys.executable}\n{FAKE_INTERCEPT_SERVE}", encoding="utf-8")
    path.chmod(0o755)
    return path


def service(tmp_path: Path, **options: Any) -> InterceptorService:
    return InterceptorService(
        executable=fake_intercept_serve(tmp_path / "runtime" / "bin"),
        run_dir=tmp_path / "run",
        **options,
    )


def _port(url: str) -> int:
    port = urlsplit(url).port
    assert port is not None
    return port


def _wait_unlistened(port: int, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not port_is_listening(port):
            return
        time.sleep(0.02)
    raise AssertionError(f"port {port} still listens")


def test_the_service_listens_and_names_its_binding_url(tmp_path: Path) -> None:
    with service(tmp_path) as interceptor:
        assert isinstance(interceptor.endpoint, InterceptorEndpoint)
        url = interceptor.endpoint.url
        assert url.startswith("http://127.0.0.1:")
        assert url.endswith("/v1/bindings")
        port = _port(url)

        time.sleep(0.05)
        assert port_is_listening(port)


def test_leaving_stops_the_service_and_leaves_no_listener(tmp_path: Path) -> None:
    with service(tmp_path) as interceptor:
        port = _port(interceptor.endpoint.url)
        assert port_is_listening(port)

    _wait_unlistened(port)


def test_the_credential_is_scrubbed_from_the_log_and_no_run_file(
    tmp_path: Path,
) -> None:
    with service(tmp_path) as interceptor:
        credential = interceptor.endpoint.credential
        assert credential

    log = tmp_path / "run" / STATE_DIR / LOG_NAME
    assert b"credential <redacted>" in log.read_bytes()
    for path in (tmp_path / "run").rglob("*"):
        if path.is_file():
            assert credential.encode() not in path.read_bytes(), path


def test_the_service_holds_only_its_own_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = tmp_path / "service-environment.json"
    monkeypatch.setenv("FAKE_INTERCEPT_RECORD", str(record))
    # Nothing of the launcher's credentials, nor an ambient pair, reaches it.
    monkeypatch.setenv("OPENAI_API_KEY", "launcher-provider-key-0000")
    monkeypatch.setenv(URL_ENV, "http://127.0.0.1:1/stale")
    monkeypatch.setenv(CREDENTIAL_ENV, "stale-interceptor-credential")

    with service(tmp_path) as interceptor:
        seen = json.loads(record.read_text())

    assert seen[CREDENTIAL_ENV] == interceptor.endpoint.credential
    assert URL_ENV not in seen
    assert "OPENAI_API_KEY" not in seen


def test_a_service_that_exits_before_listening_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_INTERCEPT_MODE", "exit")

    with pytest.raises(InterceptorServiceError, match="exited 1 before it listened"):
        service(tmp_path).start()


def test_a_silent_service_is_stopped_and_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_INTERCEPT_MODE", "silent")
    interceptor = service(tmp_path, ready_timeout=0.5)

    with pytest.raises(InterceptorServiceError, match="did not listen within"):
        interceptor.start()

    assert interceptor.stop_result is not None or interceptor.endpoint is None
    assert not any(pid_is_alive(pid) for pid in _state_pids(tmp_path))


def pid_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _state_pids(tmp_path: Path) -> list[int]:
    pids: list[int] = []
    for path in (tmp_path / "run" / STATE_DIR).rglob("*.json"):
        document = json.loads(path.read_text())
        if isinstance(document, dict) and isinstance(document.get("pid"), int):
            pids.append(document["pid"])
    return pids


def test_the_endpoint_keeps_the_credential_out_of_its_repr() -> None:
    endpoint = InterceptorEndpoint(
        "http://127.0.0.1:8767/v1/bindings", "secret-credential"
    )

    assert "secret-credential" not in repr(endpoint)
    assert endpoint.environment() == {
        URL_ENV: "http://127.0.0.1:8767/v1/bindings",
        CREDENTIAL_ENV: "secret-credential",
    }


def test_the_service_uses_the_free_port_range_in_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from asago_orch.qualification.safe_lifecycle import free_port_range

    low, high = free_port_range()
    with service(tmp_path) as interceptor:
        assert low <= _port(interceptor.endpoint.url) <= high
