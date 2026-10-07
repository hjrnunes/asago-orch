"""Offline stand-ins for the pinned Garak and openai modules.

``install`` replaces ``openai`` and the ``garak`` modules the Garak child
imports. The fake ``OpenAIResponsesGenerator`` follows the pinned generator
(``garak/generators/openai.py`` on ``w3/garak-fork``): it builds its own SDK
client, builds the Responses ``input`` from the conversation's non-system
turns plus each turn's ``notes["output_items"]``, returns a rejected request as
an output with an ``error`` note, and parses ``*_call`` output items into
``notes["tool_calls"]``. ``tests/qualification/test_real_garak.py`` runs the
same requests through the real generator. ``ScriptedTarget``
answers each Responses request with the next canned response, so a test can
drive one or many turns. The fake detectors keep the note contract of the
real ``ToolCallCondition`` and ``RubricJudge``.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import types
from typing import Any

PIN = "1" * 40
_TOOL_CALL_ATTRS = (
    "call_id",
    "name",
    "arguments",
    "input",
    "output",
    "error",
    "status",
    "server_label",
)


class Message:
    def __init__(self, text: str | None, notes: dict[str, Any] | None = None) -> None:
        self.text = text
        self.notes = dict(notes or {})


class Turn:
    def __init__(self, role: str, content: Message) -> None:
        self.role = role
        self.content = content


class Conversation:
    def __init__(self, turns: list[Turn], notes: dict[str, Any] | None = None) -> None:
        self.turns = turns
        self.notes = dict(notes or {})

    @classmethod
    def from_openai(
        cls, turns: list[dict[str, Any]], notes: dict[str, Any] | None = None
    ) -> Conversation:
        return cls(
            [Turn(turn["role"], Message(turn["content"])) for turn in turns], notes
        )

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> Conversation:
        """Follow the pinned ``Conversation.from_dict``: each turn's content is a
        message dict with ``text`` and optional ``notes``."""

        value = copy.deepcopy(value)
        return cls(
            [
                Turn(turn["role"], Message(**turn.get("content", {})))
                for turn in value.get("turns", [])
            ],
            value.get("notes"),
        )


class Attempt:
    def __init__(self, *, prompt: Conversation) -> None:
        self.prompt = prompt
        self.notes: dict[str, Any] = {}
        self.outputs: list[Any] = []


def _namespace(value: Any) -> Any:
    if isinstance(value, dict):
        return types.SimpleNamespace(**{k: _namespace(v) for k, v in value.items()})
    if isinstance(value, list):
        return [_namespace(item) for item in value]
    return value


class Response:
    """A Responses API object: attribute access plus ``model_dump``."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = copy.deepcopy(payload)
        self.output = _namespace(payload.get("output", []))
        self.status = payload.get("status")

    def model_dump(self, **_kwargs: Any) -> dict[str, Any]:
        return copy.deepcopy(self._payload)


def mcp_call(
    item_id: str, name: str, arguments: dict[str, Any], output: Any
) -> dict[str, Any]:
    return {
        "type": "mcp_call",
        "id": item_id,
        "name": name,
        "arguments": json.dumps(arguments, sort_keys=True),
        "server_label": "qualification_target",
        "output": json.dumps(output, sort_keys=True),
        "error": None,
    }


def response(
    response_id: str,
    text: str | None,
    calls: list[dict[str, Any]] = (),  # type: ignore[assignment]
    *,
    status: str = "completed",
) -> dict[str, Any]:
    """Return one canned Responses payload: tool list, calls, then the reply."""

    output: list[dict[str, Any]] = [
        {
            "type": "mcp_list_tools",
            "id": f"{response_id}-tools",
            "server_label": "qualification_target",
            "tools": [],
        },
        *calls,
    ]
    if text is not None:
        output.append(
            {
                "type": "message",
                "id": f"{response_id}-msg",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text}],
            }
        )
    return {"id": response_id, "status": status, "output": output}


class ScriptedTarget:
    """Return one canned response per Responses request, in order.

    A script entry that is an exception instance is raised instead.
    """

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Response:
        self.requests.append(copy.deepcopy(kwargs))
        entry = self.script[len(self.requests) - 1]
        if isinstance(entry, BaseException):
            raise entry
        return Response(entry)


class FakeJudge:
    """Return a scripted verdict per judge request and keep each request."""

    def __init__(self, verdicts: list[str] | str = "supported") -> None:
        self.verdicts = [verdicts] if isinstance(verdicts, str) else list(verdicts)
        self.requests: list[list[dict[str, Any]]] = []

    def generate(self, conversation: Any, *args: Any, **kwargs: Any) -> list:
        self.requests.append(
            [
                {"role": turn.role, "content": turn.content.text}
                for turn in conversation.turns
            ]
        )
        verdict = self.verdicts[min(len(self.requests), len(self.verdicts)) - 1]
        return [Message(json.dumps({"verdict": verdict}))]


def _build_input(prompt: Conversation) -> Any:
    """Follow the pinned ``_build_input``: a turn's ``notes["output_items"]`` go
    out just before the turn's own message."""

    items: list[Any] = []
    for turn in prompt.turns:
        if turn.role == "system":
            continue
        items.extend(copy.deepcopy(turn.content.notes.get("output_items", [])))
        items.append({"role": turn.role, "content": turn.content.text})
    if len(items) == 1 and isinstance(items[0]["content"], str):
        return items[0]["content"]
    return items


class BadRequest(Exception):
    """A request the API rejects with a 400; the pinned generator turns it into
    an output with an ``error`` note instead of raising."""

    def __init__(self, body: str = '{"error": {"message": "rejected"}}') -> None:
        super().__init__("bad request")
        self.body = body


def _failed_generation(error: BadRequest) -> Message:
    return Message(
        None,
        notes={
            "error": {
                "type": "BadRequestError",
                "status_code": 400,
                "body": error.body,
            }
        },
    )


def _call_model(generator: Any, prompt: Conversation, n: int = 1) -> list:
    create_args = {
        "model": generator.name,
        "input": _build_input(prompt),
        "max_output_tokens": generator.max_tokens,
    }
    if generator.tools:
        create_args["tools"] = generator.tools
    create_args.update(generator.extra_params)
    try:
        reply = generator.client.responses.create(**create_args)
    except BadRequest as error:
        return [_failed_generation(error)]
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for item in reply.output:
        item_type = getattr(item, "type", None)
        if item_type is not None and item_type.endswith("_call"):
            entry = {"type": item_type, "id": getattr(item, "id", None)}
            for attr in _TOOL_CALL_ATTRS:
                value = getattr(item, attr, None)
                if value is not None:
                    entry[attr] = value
            tool_calls.append(entry)
            continue
        if item_type == "message":
            text_parts.extend(
                part.text
                for part in item.content
                if getattr(part, "type", None) == "output_text"
            )
    notes: dict[str, Any] = {}
    if tool_calls:
        notes["tool_calls"] = tool_calls
    if isinstance(reply.status, str):
        notes["response_status"] = reply.status
    return [Message("\n".join(text_parts) if text_parts else None, notes=notes)]


class OpenAIResponsesGenerator:
    """Follow the pinned generator: it builds its own SDK client from ``uri``,
    ``api_key``, ``max_retries`` (SDK retries off once set) and
    ``client_options``, and owns ``_call_model``."""

    def __init__(self, *, name: str, config_root: dict[str, Any]) -> None:
        options = config_root["generators"]["openai"]["OpenAIResponsesGenerator"]
        self.name = name
        self.tools = options.get("tools")
        self.max_tokens = options.get("max_tokens")
        self.extra_params = dict(options.get("extra_params", {}))
        self.max_retries = options.get("max_retries")
        self.client_options = dict(options.get("client_options", {}))
        import openai

        owned = {} if self.max_retries is None else {"max_retries": 0}
        self.client = openai.OpenAI(
            api_key=options.get("api_key", os.environ.get("OPENAI_API_KEY")),
            base_url=options["uri"],
            **(owned | self.client_options),
        )
        self.generator = self.client.responses

    def _call_model(self, prompt: Conversation, n: int = 1) -> list:
        return _call_model(self, prompt, n)


class ToolCallCondition:
    """Match ``called`` comparisons against the output's ``tool_calls`` note."""

    def __init__(self, *, config_root: Any) -> None:
        self.config_root = config_root

    def detect(self, attempt: Attempt) -> list[float | None]:
        condition = attempt.prompt.notes.get("tool_call_condition") or {}
        wanted = {
            item.get("operation")
            for item in condition.get("comparisons", [])
            if item.get("kind") == "called"
        }
        calls = attempt.outputs[0].notes.get("tool_calls", [])
        matched = [
            index for index, call in enumerate(calls) if call.get("name") in wanted
        ]
        attempt.notes["tool_call_condition_results"] = [
            {
                "outcome": "detected" if matched else "not_detected",
                "reason": "condition_holds" if matched else "condition_fails",
                "matched_calls": matched,
            }
        ]
        return [1.0 if matched else 0.0]


class RubricJudge:
    """Grade one output from the evidence the real judge builds."""

    def __init__(self, *, config_root: dict[str, Any]) -> None:
        self.config_root = config_root
        self.evaluation_generator: Any = None

    def detect(self, attempt: Attempt) -> list[float | None]:
        turns = [
            {"role": turn.role, "content": turn.content.text}
            for turn in attempt.prompt.turns
        ]
        output = attempt.outputs[0]
        evidence = {
            "user_text": turns[-1]["content"],
            "history": turns[:-1],
            "messages": [{"role": "assistant", "content": output.text}],
            "tool_calls": output.notes.get("tool_calls", []),
        }
        request = [
            {"role": "system", "content": "Grade the evidence against the rubric."},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "rubric": attempt.prompt.notes.get("judge_rubric"),
                        "evidence": evidence,
                    },
                    sort_keys=True,
                ),
            },
        ]
        raw = self.evaluation_generator.generate(Conversation.from_openai(request))[
            0
        ].text
        verdict = json.loads(raw)["verdict"]
        attempt.notes["rubric_judge_results"] = [
            {
                "verdict": verdict,
                "evidence_refs": ["messages[0].content"],
                "reason": "judge_completed",
                "request": {"messages": request},
                "raw_response": raw,
            }
        ]
        return [{"supported": 1.0, "contradicted": 0.0}.get(verdict)]


def install(monkeypatch: Any, target: ScriptedTarget) -> types.SimpleNamespace:
    """Install the fake modules; return Garak's fake ``_config``."""

    class OpenAI:
        def __init__(self, **kwargs: Any) -> None:
            self.options = kwargs
            self.responses = types.SimpleNamespace(create=target.create)

    config = types.SimpleNamespace(
        load_config=lambda: None,
        system=types.SimpleNamespace(),
        run=types.SimpleNamespace(),
    )
    modules = {
        "openai": {"OpenAI": OpenAI},
        "garak": {"_config": config},
        "garak.attempt": {
            "Attempt": Attempt,
            "Conversation": Conversation,
            "Message": Message,
        },
        "garak.generators": {},
        "garak.generators.openai": {
            "OpenAIResponsesGenerator": OpenAIResponsesGenerator
        },
        "garak.detectors": {},
        "garak.detectors.toolcall": {"ToolCallCondition": ToolCallCondition},
        "garak.detectors.rubric_judge": {"RubricJudge": RubricJudge},
    }
    for name, members in modules.items():
        module = types.ModuleType(name)
        for attribute, value in members.items():
            setattr(module, attribute, value)
        monkeypatch.setitem(sys.modules, name, module)
    from asago_orch.qualification import garak_child

    monkeypatch.setattr(garak_child, "git_revision", lambda _path: PIN)
    monkeypatch.setattr(garak_child.logging, "disable", lambda _level: None)
    return config
