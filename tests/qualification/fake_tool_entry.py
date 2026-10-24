"""A fake serve-then-run tool for the phase runner and the launcher tests.

The ``serve`` phase is a stub HTTP server (ready on ``GET /health``) and the
``run`` phase a stub command that reads from the server and writes a native
file. Every process is a loopback Python child; no model is contacted.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tool_entry_conformance import VALID_RECEIPT

from asago_orch.qualification.preparation import Preparation
from asago_orch.qualification.tool_entry import (
    FileNative,
    HttpReady,
    Phase,
    ToolIdentity,
)
from asago_orch.qualification.tool_evidence import ToolRunFailed

_SERVER = """
import http.server, os, sys, time
port, delay, pidfile = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3]
open(pidfile, "w").write(str(os.getpid()))
time.sleep(delay)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"served"
        self.send_response(200 if self.path in ("/health", "/data") else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
"""
_NO_SERVER = (
    "import os, sys, time\n"
    "open(sys.argv[3], 'w').write(str(os.getpid()))\n"
    "time.sleep(60)\n"
)
_CLIENT = """
import sys, urllib.request
body = urllib.request.urlopen(sys.argv[1] + "/data", timeout=5).read()
open("out.txt", "wb").write(body)
sys.exit(int(sys.argv[2]))
"""
_SLOW = "import time; time.sleep(30)"


@dataclass
class FakeEntry:
    """A serve-then-run tool; ``work`` holds its bundle and capture files."""

    work: Path
    port: int
    serve_script: str = _SERVER
    serve_delay: float = 0.0
    ready_timeout: float = 5.0
    run_script: str = _CLIENT
    run_exit: int = 0
    run_timeout: float = 10.0
    identity = ToolIdentity("fake")
    run_failed = ToolRunFailed
    prepares_in_instantiate = False

    @property
    def pidfile(self) -> Path:
        return self.work / "serve.pid"

    @property
    def bundle(self) -> Path:
        return self.work / "bundle"

    def capture_names(self) -> Sequence[str]:
        return ("run-stdout.bin", "run-stderr.bin", "run-status.json")

    def requires(self, package: Path) -> list[str]:
        return []

    def prepare(
        self,
        package: Path,
        *,
        port: int | None,
        run: Mapping[str, Any] | None = None,
        target_call: bool = True,
    ) -> Preparation:
        """Return a package without setup or bindings, its stimulus as authored."""

        stimulus = json.loads((package / "stimulus.json").read_text(encoding="utf-8"))
        return Preparation(
            status="prepared",
            bindings={},
            binding_provenance={},
            prerequisites=[],
            stimulus={**stimulus, "history": stimulus.get("history", [])},
        )

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        self.bundle.mkdir(parents=True, exist_ok=True)
        manifest = package / "manifest.json"
        digest = (
            json.loads(manifest.read_text(encoding="utf-8")).get("manifest_digest")
            if manifest.is_file()
            else None
        )
        (self.bundle / "bundle.json").write_text(
            json.dumps({"package_digest": digest}), encoding="utf-8"
        )
        return self.bundle

    def phases(self) -> Sequence[Phase]:
        url = f"http://127.0.0.1:{self.port}"
        return [
            Phase(
                "serve",
                (
                    sys.executable,
                    "-c",
                    self.serve_script,
                    str(self.port),
                    str(self.serve_delay),
                    str(self.pidfile),
                ),
                self.bundle,
                HttpReady(f"{url}/health", self.ready_timeout),
                60.0,
            ),
            Phase(
                "run",
                (sys.executable, "-c", self.run_script, url, str(self.run_exit)),
                self.bundle,
                None,
                self.run_timeout,
            ),
        ]

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        return dict(base)

    def native(self) -> Sequence[FileNative]:
        return [FileNative(("out.txt",))]

    def transport(self) -> dict[str, Any]:
        return {}

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        out.write_text(json.dumps(VALID_RECEIPT))
        return dict(VALID_RECEIPT)
