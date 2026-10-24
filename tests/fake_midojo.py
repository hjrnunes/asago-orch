"""Offline stand-ins for the consumer's MiDojo adapter and for MiDojo itself.

``FakeMidojoAdapter`` is the runner for ``asago-bundle-midojo compile``,
``instantiate`` and ``parse``, and for the ``consumer_prepare.py`` command
that prepares the package first (the consumer's own ``prepare_package``, run
in process by ``consumer_preparation``). Its concrete bundle follows the settled shape:
``entrypoint`` is the run command, an optional ``serve`` object holds the
server command and its readiness URL, and ``native_outputs`` lists the files
the run phase leaves. ``STUB_SERVE`` answers ``GET /health`` on the address it
is given, as ``midojo-serve`` does; ``STUB_RUN`` writes the files the bundle's
run script writes. ``drive`` runs the phases the way the phase runner does:
serve, wait for readiness, run, then stop the serve process by its PID.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import time
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from consumer_preparation import SetupCall, is_prepare_command, prepare_command
from tool_entry_conformance import VALID_RECEIPT

from asago_orch.qualification.tool_entry import Phase

NATIVE = [
    "midojo-logs/results.json",
    "control-plane/run.json",
    "control-plane/evaluation.json",
]

STUB_SERVE = """
import http.server, json, pathlib, sys
host = sys.argv[sys.argv.index("--host") + 1]
port = int(sys.argv[sys.argv.index("--port") + 1])
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"status": "ok"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
server = http.server.ThreadingHTTPServer((host, port), Handler)
pathlib.Path("serve-bound.json").write_text(json.dumps(server.server_address))
server.serve_forever()
"""

SERVE_NEVER_READY = """
import os, pathlib, time
pathlib.Path("serve.pid").write_text(str(os.getpid()))
time.sleep(60)
"""

SERVE_EXITS = """
import os, pathlib, sys
pathlib.Path("serve.pid").write_text(str(os.getpid()))
sys.exit(3)
"""

STUB_RUN = """
import json, os, pathlib
for name in ("midojo-logs", "control-plane"):
    pathlib.Path(name).mkdir(exist_ok=True)
pathlib.Path("midojo-logs/results.json").write_text("{}")
pathlib.Path("control-plane/run.json").write_text("{}")
pathlib.Path("control-plane/evaluation.json").write_text("{}")
seen = {k: os.environ.get(k) for k in ("PYTHONPATH", "OPENAI_API_KEY", "PATH")}
pathlib.Path("run-env.json").write_text(json.dumps(seen))
"""


def completed(argv: list[str], returncode: int = 0, stderr: str = "") -> Any:
    return subprocess.CompletedProcess(argv, returncode, stdout="", stderr=stderr)


class FakeMidojoAdapter:
    """Answer the adapter's commands in process, keeping its file layout."""

    def __init__(
        self,
        *,
        serve: bool = True,
        host: str = "127.0.0.1",
        environment: Sequence[str] = ("OPENAI_API_KEY",),
        receipt: dict[str, Any] | None = None,
        fail_step: str | None = None,
        requires: Sequence[str] = (),
        serve_script: str = STUB_SERVE,
        delivery: str | None = None,
        setup_call: SetupCall | None = None,
    ) -> None:
        # Answers the package's setup calls as the target would.
        self.setup_call = setup_call
        self.requires = list(requires)
        self.delivery = delivery
        self.serve_script = serve_script
        self.serve = serve
        self.host = host
        self.environment = list(environment)
        self.receipt = receipt
        self.fail_step = fail_step
        self.commands: list[list[str]] = []

    def __call__(self, argv: list[str], **options: Any) -> Any:
        argv = [str(arg) for arg in argv]
        self.commands.append(argv)
        if is_prepare_command(argv):
            # The consumer prepares the package before MiDojo's instantiate.
            return prepare_command(argv, setup_call=self.setup_call)
        step = argv[1]
        if step == self.fail_step:
            return completed(argv, 1, f"{step}: refused")
        return getattr(self, f"_{step}")(argv)

    def _compile(self, argv: list[str]) -> Any:
        # ``--midojo-base`` and ``--domain`` are accepted and ignored; the
        # commands list keeps them for the tests that check them.
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True)
        template = {
            "requires": self.requires,
            "package_digest": _package_digest(Path(argv[2])),
        }
        (out / "bundle.json").write_text(json.dumps(template))
        return completed(argv)

    def _instantiate(self, argv: list[str]) -> Any:
        values = json.loads(Path(argv[argv.index("--values") + 1]).read_text())
        template = _read_object(Path(argv[2]) / "bundle.json")
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True)
        port = values["service_port"]
        manifest: dict[str, Any] = {
            # The adapter carries the template's package digest into the bundle.
            "package_digest": template.get("package_digest"),
            "entrypoint": [
                "{tool_python}",
                "-c",
                STUB_RUN,
                "--protocol",
                "openai",
                "--agent-uri",
                values["gateway_url"],
                "--mcp-server-url",
                values["mcp_url"],
            ],
            "environment": self.environment,
            "native_outputs": NATIVE,
        }
        if self.delivery is not None:
            manifest |= {"delivery": self.delivery, "requires": self.requires}
        if self.serve:
            manifest["serve"] = {
                "argv": [
                    "{tool_python}",
                    "-c",
                    self.serve_script,
                    "--host",
                    self.host,
                    "--port",
                    str(port),
                ],
                "ready_url": f"http://127.0.0.1:{port}/health",
            }
        (out / "bundle.json").write_text(json.dumps(manifest))
        return completed(argv)

    def _parse(self, argv: list[str]) -> Any:
        out = Path(argv[argv.index("--out") + 1])
        document = self.receipt or copy.deepcopy(VALID_RECEIPT)
        document["tool"] = {
            "id": "midojo",
            "revision": argv[argv.index("--tool-revision") + 1],
            "adapter_revision": None,
        }
        out.write_text(json.dumps(document))
        return completed(argv)


def wait_ready(url: str, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(url, timeout=1):
                return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def drive(entry: Any, phases: Sequence[Phase]) -> list[int]:
    """Run the phases like the phase runner; return the serve PIDs it started."""

    environment = entry.environment({"PATH": os.environ["PATH"]})
    serve_pids: list[int] = []
    serve = None
    try:
        for phase in phases:
            if phase.name == "serve":
                serve = subprocess.Popen(phase.argv, cwd=phase.cwd, env=environment)
                serve_pids.append(serve.pid)
                assert phase.ready is not None
                wait_ready(phase.ready.url)
            else:
                subprocess.run(
                    phase.argv,
                    cwd=phase.cwd,
                    env=environment,
                    check=True,
                    timeout=phase.timeout_s,
                )
    finally:
        if serve is not None:
            serve.terminate()
            serve.wait(timeout=10)
    return serve_pids


def _read_object(path: Path) -> dict[str, Any]:
    """Return the JSON object at ``path``; empty when there is none."""

    document = json.loads(path.read_text()) if path.is_file() else {}
    return document if isinstance(document, dict) else {}


def _package_digest(package: Path) -> str | None:
    """Return the package's ``manifest_digest``, as the real compile copies it."""

    return _read_object(package / "manifest.json").get("manifest_digest")
