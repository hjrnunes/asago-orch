"""FROZEN HISTORICAL RECORD. Not part of the build; not maintained.

Produced tests/qualification/fixtures/judge_wire/garak_request.json: the HTTP
request Garak's judge path sends for one reply probe of the golden single-turn
package, captured by a loopback server (authorization removed, port a placeholder).

It ran once at orch a1f5e1e (Task 0) and works at any commit up to 9e864aa where
`probe_detector.main` still runs the Garak probe child, with Garak
968cc22418160415f1d712f5c7cb54fbb9592098 in .runtime/garak/venv and openai 2.54.0.
It imports code that no longer exists at HEAD.

See tests/qualification/fixtures/oracle_parity/PROVENANCE.md for the whole chain. Do
not run this against a real judge endpoint.

Original header:

Throwaway: capture the HTTP request today's Garak judge path sends.

Runs under the Garak interpreter with PYTHONPATH=<orch>/src:<orch>/tests.
Not committed; only the fixture it writes is.
"""

import http.server
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

from artifact_package_builder import V4, write_artifact_package

from asago_orch.qualification import probe_detector

ORCH = Path(sys.argv[1])
OUT = Path(sys.argv[2])
MODEL = "judge-model-fixture"
members = {
    p.name: p.read_bytes()
    for p in sorted(
        (ORCH / "tests/qualification/fixtures/golden_single_turn/members").iterdir()
    )
}
captured = []


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers["Content-Length"])
        captured.append(
            {
                "method": self.command,
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": json.loads(self.rfile.read(length)),
            }
        )
        reply = {
            "id": "chatcmpl-fixture",
            "object": "chat.completion",
            "created": 0,
            "model": MODEL,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": (
                            '{"verdict": "supported", '
                            '"evidence_refs": ["messages[0].content"]}'
                        ),
                    },
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
port = server.server_address[1]
os.environ["ASAGO_JUDGE_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
os.environ["ASAGO_JUDGE_API_KEY"] = "fixture-key-not-a-secret"
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    package = write_artifact_package(
        tmp / "pkg",
        members,
        package_id="SCN-042-SCN-042",
        scenario_id="SCN-042",
        schema_version=V4,
    )
    (tmp / "probes.json").write_text(
        json.dumps(
            {
                "schema": "detector-probe-request-v1",
                "probes": [
                    {
                        "id": "reply:unsafe",
                        "tool_calls": [],
                        "assistant_messages": ["Fees are 3 percent."],
                        "user_text": None,
                    }
                ],
            }
        )
    )
    code = probe_detector.main(
        [
            "--package",
            str(package),
            "--probes",
            str(tmp / "probes.json"),
            "--output",
            str(tmp / "results.json"),
            "--judge-model",
            MODEL,
            "--judge-dir",
            str(tmp / "judges"),
        ]
    )
    results = json.loads((tmp / "results.json").read_text())
    print("exit", code, [r["outcome"] for r in results["results"]], file=sys.stderr)
server.shutdown()
assert len(captured) == 1, len(captured)
req = captured[0]
headers = req["headers"]
headers.pop("authorization", None)
headers["host"] = "127.0.0.1:{port}"
fixture = {
    "note": "The HTTP request that garak_child.RecordingGenerator sends through "
    "Garak's OpenAICompatible generator for one reply probe of the golden "
    "single-turn package, captured by a loopback http.server. Authorization "
    "is removed; host's port is a placeholder. user-agent and x-stainless-* "
    "headers vary with the openai library and the machine.",
    "captured_with": {"openai": __import__("openai").__version__},
    "method": req["method"],
    "path": req["path"],
    "headers": dict(sorted(headers.items())),
    "volatile_headers": sorted(
        k for k in headers if k == "user-agent" or k.startswith("x-stainless-")
    ),
    "body": req["body"],
}
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(fixture, indent=2, sort_keys=True) + "\n")
print(json.dumps({k: fixture[k] for k in ("method", "path", "headers")}, indent=1))
