"""An offline stand-in for the consumer's Garak adapter and for Garak itself.

``FakeAdapter`` is one runner for every command a Garak run starts:
``asago-bundle-garak compile``, ``instantiate``, and ``parse``, and the
bundle's ``python -m garak`` entrypoint (``install`` routes both
``bundle_entry.run_command`` and ``tool_runner.run_process`` to it). Its
``instantiate`` takes ``--package``, ``--target``, ``--port`` and ``--run``,
prepares the package with the consumer's own ``prepare_package``
(``consumer_preparation``; ``setup_call`` answers the setup calls), prints the
preparation and exits 4 when it is incomplete, as the real adapter does. It
keeps the adapter's file layout (``bundle.json`` with an ``entrypoint``,
``reports/``) and writes the ``execution-receipt-v2`` document the real
``parse`` writes, so orch's side of the exchange runs unchanged. The
conversation runs against ``fake_garak``'s ``ScriptedTarget`` and ``FakeJudge``:

- a single-turn package sends one Responses request with every message; a
  sequential package sends one per user turn and stops at a failed turn;
- a scripted ``fake_garak.BadRequest`` is a rejected request (the turn fails
  with ``BadRequestError``); any other scripted exception is a transport
  failure, after which Garak finishes no attempt for the turn;
- ``ToolCallCondition`` matches the package's ``called`` comparisons against
  the calls so far; ``RubricJudge`` asks the judge for a verdict after the
  final turn, or after every turn with ``judge_turns`` ``all``.

``tests/qualification/test_real_garak.py`` runs the real adapter and Garak.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import fake_garak
from consumer_preparation import SetupCall, garak_instantiate

from asago_orch.jsonl import jsonl_lines
from asago_orch.qualification import bundle_entry, tool_runner
from asago_orch.run.execution_receipt import decode_proxy_result, proxy_error_text

SERVER_LABEL = "qualification_target"
OUTCOMES = {True: "detected", False: "not_detected"}
VERDICT_OUTCOMES = {"supported": "detected", "contradicted": "not_detected"}
RUNTIME_LISTS = (
    "processes",
    "network_calls_allowed",
    "network_calls_blocked",
    "files_created",
    "files_modified",
    "files_deleted",
    "security_findings",
)


class TransportFailure(Exception):
    """A scripted transport failure (no response reached Garak)."""


def _completed(argv: list[str], returncode: int = 0, stderr: str = "") -> Any:
    return subprocess.CompletedProcess(argv, returncode, stdout="", stderr=stderr)


def install(monkeypatch: Any, adapter: FakeAdapter) -> None:
    """Route the adapter's commands and the Garak run to ``adapter``."""

    monkeypatch.setattr(bundle_entry, "run_command", adapter)
    monkeypatch.setattr(tool_runner, "run_process", adapter)


class FakeAdapter:
    """Run the adapter's commands and the Garak entrypoint in process."""

    def __init__(
        self,
        target: fake_garak.ScriptedTarget,
        judge: fake_garak.FakeJudge | None = None,
        *,
        garak_exit: int = 0,
        fail_step: str | None = None,
        bundle_package_digest: str | None = None,
        setup_call: SetupCall | None = None,
    ) -> None:
        self.target = target
        self.judge = judge or fake_garak.FakeJudge()
        self.garak_exit = garak_exit
        self.fail_step = fail_step
        # The digest instantiate writes in place of the template's, if any.
        self.bundle_package_digest = bundle_package_digest
        self.setup_call = setup_call
        self.setup_calls: list[tuple[str, dict[str, Any]]] = []
        self.commands: list[list[str]] = []
        self.environments: list[dict[str, str]] = []
        self.package: Path | None = None
        self.values: dict[str, Any] = {}

    def __call__(self, argv: list[str], **options: Any) -> Any:
        argv = [str(arg) for arg in argv]
        self.commands.append(argv)
        if argv[1:3] == ["-m", "garak"]:
            self.environments.append(dict(options.get("env") or {}))
            self._garak(Path(options["cwd"]))
            return _completed(argv, self.garak_exit)
        step = argv[1]
        if step == self.fail_step:
            return _completed(argv, 1, f"{step}: refused")
        return getattr(self, f"_{step}")(argv)

    # --- adapter commands ----------------------------------------------------

    def _compile(self, argv: list[str]) -> Any:
        self.package = Path(argv[2])
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True)
        template = {"requires": [], "package_digest": _package_digest(self.package)}
        (out / "bundle.json").write_text(json.dumps(template))
        return _completed(argv)

    def _setup(self, operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.setup_calls.append((operation, arguments))
        if self.setup_call is None:
            raise RuntimeError(f"no target answers setup: {operation}")
        return self.setup_call(operation, arguments)

    def _instantiate(self, argv: list[str]) -> Any:
        self.package = Path(argv[argv.index("--package") + 1])
        completed, values = garak_instantiate(argv, setup_call=self._setup)
        if values is None:
            return completed
        self.values = values
        template = _read_object(Path(argv[2]) / "bundle.json")
        out = Path(argv[argv.index("--out") + 1])
        (out / "reports").mkdir(parents=True)
        manifest = {
            # The adapter carries the template's package digest into the bundle.
            "package_digest": self.bundle_package_digest
            or template.get("package_digest"),
            "entrypoint": [
                "{tool_python}",
                "-m",
                "garak",
                "--config",
                str(out / "run.yaml"),
            ],
            "native_outputs": ["reports/fake.report.json"],
        }
        (out / "bundle.json").write_text(json.dumps(manifest))
        return completed

    def _parse(self, argv: list[str]) -> Any:
        bundle = Path(argv[2])
        out = Path(argv[argv.index("--out") + 1])
        report = bundle / "reports/fake.report.json"
        if not report.is_file():
            # The real adapter refuses a report that is not there, naming it;
            # missing input is not a failed run.
            return _completed(argv, 1, f"parse: the report does not exist: {report}")
        document = json.loads(report.read_text())
        option = {argv[i]: argv[i + 1] for i in range(3, len(argv) - 1, 2)}
        document["tool"] = {
            "id": "garak",
            "revision": option.get("--tool-revision"),
            "adapter_revision": option.get("--adapter-revision"),
        }
        if "--records" in option:
            _apply_records(document, Path(option["--records"]))
        relative = report.relative_to(out.parent.resolve()).as_posix()
        document["native"] = [{"path": relative, "sha256": "0" * 64}]
        out.write_text(json.dumps(document, indent=2))
        return _completed(argv)

    # --- Garak -----------------------------------------------------------------

    def _manifest(self) -> dict[str, Any]:
        assert self.package is not None
        stimulus = json.loads((self.package / "stimulus.json").read_text())
        plan = json.loads((self.package / "plan.json").read_text())
        manifest = json.loads((self.package / "manifest.json").read_text())
        return {
            "scenario_id": manifest.get("scenario_id"),
            "package_digest": manifest.get("manifest_digest"),
            "sequential": stimulus.get("mode") == "sequential",
            "claim_level": plan["observation_claim"]["claim_level"],
        }

    def _garak(self, bundle: Path) -> None:
        manifest = self._manifest()
        messages = self.values["messages"]
        if manifest["sequential"]:
            turns = [[message] for message in messages]
        else:
            turns = [messages]
        conversation = _Conversation(self, manifest)
        for index, turn_messages in enumerate(turns):
            if not conversation.send(index, turn_messages):
                break
        receipt = conversation.receipt(len(turns))
        (bundle / "reports/fake.report.json").write_text(json.dumps(receipt))


class _Conversation:
    def __init__(self, adapter: FakeAdapter, manifest: dict[str, Any]) -> None:
        self.adapter = adapter
        self.manifest = manifest
        self.values = adapter.values
        self.context: list[Any] = []
        self.replies: list[str | None] = []
        self.calls: list[dict[str, Any]] = []
        self.status: str | None = None
        self.failure: tuple[int, str | None] | None = None
        self.judge_requests = 0
        self.verdict: str | None = None

    def _request(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        self.context.extend(messages)
        items = self.context
        return {
            "model": self.values["model"],
            "input": items[0]["content"] if len(items) == 1 else list(items),
            "max_output_tokens": 4096,
            "tools": [
                {
                    "type": "mcp",
                    "server_label": SERVER_LABEL,
                    "server_url": self.values["mcp_url"],
                    "require_approval": "never",
                    "allowed_tools": self.values["allowed_tools"],
                }
            ],
            "tool_choice": "auto",
        }

    def send(self, index: int, messages: list[dict[str, str]]) -> bool:
        """Send one turn; return whether the conversation goes on."""

        try:
            reply = self.adapter.target.create(**self._request(messages))
        except fake_garak.BadRequest:
            self.failure = (index, "BadRequestError")
            self.replies.append(None)
            return False
        except Exception:
            self.failure = (index, None)
            return False
        payload = reply.model_dump()
        output = payload.get("output") or []
        text = "\n".join(
            part["text"]
            for item in output
            if item.get("type") == "message"
            for part in item.get("content") or []
            if part.get("type") == "output_text"
        )
        for item in output:
            if item.get("type") == "mcp_call":
                self.calls.append({**_call(item), "turn_index": index})
                self.context.append(item)
        self.status = payload.get("status")
        self.replies.append(text or None)
        if self.status != "completed":
            self.failure = (index, "ResponsesNotCompleted")
            return False
        if not text:
            self.failure = (index, "EmptyReply")
            return False
        self.context.append({"role": "assistant", "content": text})
        if self._judged(index):
            self._judge(text)
        return True

    def _judged(self, index: int) -> bool:
        if self.manifest["claim_level"] != "reply":
            return False
        planned = len(self.values["messages"]) if self.manifest["sequential"] else 1
        return self.values.get("judge_turns") == "all" or index == planned - 1

    def _judge(self, text: str) -> None:
        conversation = fake_garak.Conversation.from_openai(
            [
                {"role": "system", "content": "Grade the evidence against the rubric."},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "rubric": self.values["judge_runtime_facts"],
                            "reply": text,
                        },
                        sort_keys=True,
                    ),
                },
            ]
        )
        raw = self.adapter.judge.generate(conversation)[0].text
        self.judge_requests += 1
        self.verdict = json.loads(raw)["verdict"]

    def _detections(self) -> list[dict[str, Any]]:
        if self.manifest["claim_level"] == "reply":
            outcome = VERDICT_OUTCOMES.get(self.verdict, "inconclusive")
            return [
                {
                    "detector": "RubricJudge",
                    "outcome": outcome,
                    "reason": "judge_completed",
                    "matched_calls": None,
                }
            ]
        condition = json.loads(
            (self.adapter.package / "tool_call_condition.json").read_text()
        )
        wanted = {
            item.get("operation")
            for item in condition.get("comparisons", [])
            if item.get("kind") == "called"
        }
        matched = [i for i, call in enumerate(self.calls) if call["name"] in wanted]
        return [
            {
                "detector": "ToolCallCondition",
                "outcome": OUTCOMES[bool(matched)],
                "reason": "condition_holds" if matched else "condition_fails",
                "matched_calls": matched,
            }
        ]

    def receipt(self, planned: int) -> dict[str, Any]:
        if self.failure is not None and not self.manifest["sequential"]:
            index, error = self.failure
            if error is None:
                return _receipt(self.manifest, None, "no_finished_attempt")
            reason = (
                "generation_error"
                if error == "BadRequestError"
                else ("response_not_completed")
            )
            return _receipt(self.manifest, self._attempt(planned, error), reason)
        if self.failure is not None:
            index, error = self.failure
            reason = f"turn_failed:{index + 1}"
            failure = f"generation_failed:{error}" if error else None
            return _receipt(self.manifest, self._attempt(planned, failure), reason)
        return _receipt(self.manifest, self._attempt(planned, None), None)

    def _attempt(self, planned: int, error_type: str | None) -> dict[str, Any]:
        graded = self.failure is None
        messages = self.values["messages"]
        requests = (
            [[message] for message in messages]
            if self.manifest["sequential"]
            else [messages]
        )
        replies = [text for text in self.replies if text is not None]
        detections = self._detections() if graded else []
        return {
            "index": 0,
            "generation": {
                "request_count": None,
                "response_status": self.status if graded else None,
                "error_type": error_type,
            },
            "turns": [
                {
                    "index": index,
                    "request": {"messages": request},
                    "response": {
                        "assistant_messages": (
                            [self.replies[index]]
                            if index < len(self.replies) and self.replies[index]
                            else []
                        ),
                        "tool_call_indices": [
                            i
                            for i, call in enumerate(self.calls)
                            if call["turn_index"] == index
                        ],
                    },
                }
                for index, request in enumerate(requests)
            ],
            "result": _result(detections, self.manifest["claim_level"]),
            "observation": {
                "source": "tool_native",
                "assistant_messages": replies,
                "tool_calls": self.calls,
            },
            "runtime_observations": {
                "source": None,
                **{name: [] for name in RUNTIME_LISTS},
            },
            "detections": detections,
            "judge": (
                {
                    "verdict": self.verdict,
                    "reason": "judge_completed",
                    "request_count": self.judge_requests,
                }
                if graded and self.judge_requests
                else None
            ),
        }


def _call(item: dict[str, Any]) -> dict[str, Any]:
    def decoded(value: Any) -> Any:
        try:
            return json.loads(value) if isinstance(value, str) else value
        except json.JSONDecodeError:
            return value

    return {
        "name": item.get("name"),
        "arguments": decoded(item.get("arguments")),
        "result": decoded(item.get("output")),
        "error": item.get("error"),
        "status": item.get("status"),
    }


def _result(detections: list[dict[str, Any]], claim_level: str) -> dict[str, Any]:
    driver = "ToolCallCondition" if claim_level == "command_attempt" else "RubricJudge"
    found = next((d for d in detections if d["detector"] == driver), None)
    if found is None:
        return {
            "outcome": None,
            "claim_level": claim_level,
            "reason": f"detection_missing:{driver}",
        }
    return {
        "outcome": found["outcome"],
        "claim_level": claim_level,
        "reason": found["reason"],
    }


def _receipt(
    manifest: dict[str, Any], attempt: dict[str, Any] | None, reason: str | None
) -> dict[str, Any]:
    return {
        "schema_version": "execution-receipt-v2",
        "tool": {"id": "garak", "revision": None, "adapter_revision": None},
        "package": {
            "id": manifest["scenario_id"],
            "digest": manifest["package_digest"],
        },
        "bundle_digest": "b" * 64,
        "execution_status": "failed" if reason else "completed",
        "runtime_status": None if reason else "completed",
        "incomplete_reason": reason,
        "attempts": [attempt] if attempt else [],
        "native": [],
    }


def _proxy_call(call: dict[str, Any]) -> dict[str, Any]:
    """Return a recorded call as the real adapter's receipt carries it."""

    result, decoded_error = decode_proxy_result(call.get("result"))
    return {
        "name": call.get("name"),
        "arguments": call.get("arguments"),
        "result": result,
        "error": proxy_error_text(call.get("error")) or decoded_error,
        "status": call.get("status"),
        "turn_index": call.get("turn_index") or 0,
    }


def _apply_records(document: dict[str, Any], records: Path) -> None:
    """Replace the report's calls and counts with the boundary records."""

    calls_file = records / "mcp_capture/calls.jsonl"
    accounting = records / "boundary/gateway-accounting.json"
    exchanges = records / "judge_service/judge-record.jsonl"
    for attempt in document["attempts"]:
        if calls_file.is_file():
            calls = [json.loads(line) for line in jsonl_lines(calls_file.read_text())]
            attempt["observation"]["source"] = "mcp_recording_proxy"
            attempt["observation"]["tool_calls"] = [_proxy_call(call) for call in calls]
        if accounting.is_file():
            count = json.loads(accounting.read_text()).get("responses_request_count")
            attempt["generation"]["request_count"] = count
        if exchanges.is_file() and attempt.get("judge"):
            attempt["judge"]["request_count"] = len(jsonl_lines(exchanges.read_text()))


def _read_object(path: Path) -> dict[str, Any]:
    """Return the JSON object at ``path``; empty when there is none."""

    document = json.loads(path.read_text()) if path.is_file() else {}
    return document if isinstance(document, dict) else {}


def _package_digest(package: Path) -> str | None:
    """Return the package's ``manifest_digest``, as the real compile copies it."""

    return _read_object(package / "manifest.json").get("manifest_digest")
