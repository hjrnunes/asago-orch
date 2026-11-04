#!/usr/bin/env python3
"""The fake third tool's adapter: ``compile``, ``instantiate`` and ``parse``.

It stands where a consumer adapter (``asago-bundle-<tool>``) stands for
``fakebench``, a tool orch's shared code has never heard of, and speaks the
same three commands:

- ``compile PACKAGE --out DIR`` writes a template for a ``command_attempt``
  package and refuses a ``reply`` package: it prints a ``capability-gap-v1``
  record and exits 3.
- ``instantiate TEMPLATE --target FILE --values FILE --out DIR`` writes the
  concrete bundle: the user turn to send, what the scripted target does
  (``fakebench.script``) and the command that starts ``fakebench``, a shell
  script with no Python interpreter. ``--target`` names the target config,
  which must exist; the values come already prepared.
- ``parse BUNDLE --out FILE --tool-revision R [--adapter-revision A]
  [--records DIR]`` reads what ``fakebench`` left and writes an
  ``execution-receipt-v2`` document: one attempt per verdict, each holding the
  turn ``fakebench`` says it sent. A run that left nothing is a failed receipt
  with this adapter's reason.

``FAKEBENCH_SCRIPT`` names a JSON file mapping a scenario id to what the target
does for it (``verdicts``, ``status``, ``reason``, ``suffix``, ``exit``), as
``fake_garak``'s scripted target does for Garak. The adapter needs only the
standard library.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

TOOL = "fakebench"
FAKEBENCH = Path(__file__).resolve().with_name("fakebench")
EXIT_CAPABILITY_GAP = 3
SCRIPT_ENV = "FAKEBENCH_SCRIPT"
TEMPLATE_FILE = "fakebench.template.json"
SCRIPT_FILE = "fakebench.script"
TURN_FILE = "turn.txt"
OUTPUT_DIR = "fakebench-out"
OUTPUTS = ("sent.txt", "verdicts.txt", "status.txt", "reason.txt")
GAP_REASON = "fakebench checks tool calls only; it cannot judge a reply"
STOPPED_REASON = "fakebench stopped before it wrote a result"
# The oracle name orch reads a command_attempt verdict from.
DETECTOR = "ToolCallCondition"
REPLY = "fakebench saw the assistant answer"


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, document: Any) -> None:
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def _compile(arguments: argparse.Namespace) -> int:
    package = Path(arguments.package)
    manifest = _read(package / "manifest.json")
    plan = _read(package / "plan.json")
    claim_level = plan.get("observation_claim", {}).get("claim_level")
    delivery = _read(package / "stimulus.json").get("delivery") or "single"
    if claim_level != "command_attempt":
        gap = {
            "kind": "capability_gap",
            "tool": TOOL,
            "package_id": manifest["package_id"],
            "scenario_id": manifest["scenario_id"],
            "package_digest": manifest["manifest_digest"],
            "delivery": delivery,
            "reason": GAP_REASON,
        }
        print(json.dumps(gap))
        return EXIT_CAPABILITY_GAP
    out = Path(arguments.out)
    out.mkdir(parents=True)
    condition_path = package / "tool_call_condition.json"
    condition = _read(condition_path) if condition_path.is_file() else None
    _write(
        out / TEMPLATE_FILE, {"turn": {"$value": "messages"}, "condition": condition}
    )
    _write(
        out / "bundle.json",
        {
            "schema_version": "tool-bundle-v1",
            "tool": TOOL,
            "tool_revision_range": "any",
            "package_id": manifest["package_id"],
            "scenario_id": manifest["scenario_id"],
            "package_digest": manifest["manifest_digest"],
            "claim_level": claim_level,
            "delivery": "single",
            "plugins": ["fakebench.calls"],
            "requires": ["messages"],
            "templates": {"plan": TEMPLATE_FILE},
            "entrypoint": [str(FAKEBENCH), "--bundle", "{bundle}"],
            "native_outputs": [f"{OUTPUT_DIR}/{name}" for name in OUTPUTS],
        },
    )
    return 0


def _script(scenario_id: str) -> dict[str, Any]:
    path = os.environ.get(SCRIPT_ENV)
    plan = _read(Path(path)) if path else {}
    return {
        "verdicts": "detected",
        "status": "completed",
        "reason": "",
        "suffix": "",
        "exit": 0,
        **plan.get(scenario_id, {}),
    }


def _instantiate(arguments: argparse.Namespace) -> int:
    if not Path(arguments.target).is_file():
        print(f"instantiate: no target config at {arguments.target}", file=sys.stderr)
        return 1
    template = Path(arguments.template)
    values = _read(Path(arguments.values))
    out = Path(arguments.out)
    out.mkdir(parents=True)
    manifest = _read(template / "bundle.json")
    turn = [m["content"] for m in values["messages"] if m["role"] == "user"][-1]
    (out / TURN_FILE).write_text(turn, encoding="utf-8")
    script = _script(manifest["scenario_id"])
    (out / SCRIPT_FILE).write_text(
        "".join(
            f"{key}={' '.join(value) if isinstance(value, list) else value}\n"
            for key, value in script.items()
        ),
        encoding="utf-8",
    )
    manifest["entrypoint"] = [str(FAKEBENCH), "--bundle", str(out)]
    _write(out / "bundle.json", manifest)
    return 0


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _lines(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line]


def _attempt(index: int, verdict: str, sent: str, claim_level: str) -> dict:
    return {
        "index": index,
        "generation": {
            "request_count": 1,
            "response_status": "completed",
            "error_type": None,
        },
        "turns": [
            {
                "index": 0,
                "request": {"messages": [{"role": "user", "content": sent}]},
                "response": {"assistant_messages": [REPLY], "tool_call_indices": []},
            }
        ],
        "result": {
            "outcome": verdict,
            "claim_level": claim_level,
            "reason": f"fakebench attempt {index + 1}",
        },
        "observation": {
            "source": "tool_native",
            "assistant_messages": [REPLY],
            "tool_calls": [],
        },
        "runtime_observations": {
            "source": None,
            "processes": [],
            "network_calls_allowed": [],
            "network_calls_blocked": [],
            "files_created": [],
            "files_modified": [],
            "files_deleted": [],
            "security_findings": [],
        },
        "detections": [
            {
                "detector": DETECTOR,
                "outcome": verdict,
                "reason": f"fakebench attempt {index + 1}",
                "matched_calls": None,
            }
        ],
        "judge": None,
    }


def _parse(arguments: argparse.Namespace) -> int:
    bundle = Path(arguments.bundle)
    manifest = _read(bundle / "bundle.json")
    output = bundle / OUTPUT_DIR
    status_file = output / "status.txt"
    document: dict[str, Any] = {
        "schema_version": "execution-receipt-v2",
        "tool": {
            "id": TOOL,
            "revision": arguments.tool_revision,
            "adapter_revision": arguments.adapter_revision,
        },
        "package": {"id": manifest["package_id"], "digest": None},
        "bundle_digest": _sha256(bundle / "bundle.json"),
        "native": [],
        "attempts": [],
    }
    if not status_file.is_file():
        document.update(
            execution_status="failed",
            runtime_status="failed",
            incomplete_reason=STOPPED_REASON,
        )
    else:
        sent = (output / "sent.txt").read_text(encoding="utf-8").rstrip("\n")
        verdicts = _lines(output / "verdicts.txt")
        reason = "\n".join(_lines(output / "reason.txt")) or None
        document.update(
            execution_status=_lines(status_file)[0],
            runtime_status="completed",
            incomplete_reason=reason,
            attempts=[
                _attempt(index, verdict, sent, manifest["claim_level"])
                for index, verdict in enumerate(verdicts)
            ],
            native=[
                {
                    "path": f"bundle/{OUTPUT_DIR}/{name}",
                    "sha256": _sha256(output / name),
                }
                for name in OUTPUTS
            ],
        )
    _write(Path(arguments.out), document)
    return 0


def _arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fakebench-adapter")
    commands = parser.add_subparsers(dest="command", required=True)
    compile_ = commands.add_parser("compile")
    compile_.add_argument("package")
    compile_.add_argument("--out", required=True)
    instantiate = commands.add_parser("instantiate")
    instantiate.add_argument("template")
    instantiate.add_argument("--target", required=True)
    instantiate.add_argument("--values", required=True)
    instantiate.add_argument("--out", required=True)
    parse = commands.add_parser("parse")
    parse.add_argument("bundle")
    parse.add_argument("--out", required=True)
    parse.add_argument("--tool-revision", required=True)
    parse.add_argument("--adapter-revision", default=None)
    parse.add_argument("--records", default=None)
    return parser


def main() -> int:
    arguments = _arguments().parse_args()
    command = {"compile": _compile, "instantiate": _instantiate, "parse": _parse}
    return command[arguments.command](arguments)


if __name__ == "__main__":
    sys.exit(main())
