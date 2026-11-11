"""The values orch supplies to fill a tool's bundle template.

A tool whose adapter's ``instantiate`` takes the values already resolved gets
them here, with the rendered messages and judge facts of the consumer's
preparation; Garak's adapter prepares the package and fills its template
itself from orch's run settings, and MiDojo's entry keeps only the values its
episode runner reads (``midojo_entry.RUN_VALUES``). A template names the
values it needs in its manifest ``requires`` list. The catalog holds the keys orch can
supply. Ten names are always written, as they were when only Garak ran:
``gateway_url``, ``mcp_url``, ``allowed_tools``, ``model``, ``messages``,
``user_turn_<n>``, ``judge_url``, ``judge_model``, ``judge_runtime_facts``,
and ``judge_turns``. A key beyond them is supplied
only when ``requires`` names it, and orch refuses a ``requires`` key outside
the catalog before the tool starts. Such keys are ``service_port``, a free
loopback port outside the ports the run already uses, ``interceptor_ports``,
the free loopback ports a MiDojo item's host interceptor may bind in turn,
and the sandbox keys of an item whose tool runs the target or its agent in
OpenShell: ``image_id``, ``relay_port``, ``relay_url``, ``instructions``,
``gateway`` and ``agent_timeout``. Such an item writes ``gateway_url`` as
null, since its gateway runs in the sandbox, and ``mcp_url`` as null unless
orch still runs the target and the MCP proxy on the host (a MiDojo item,
whose host interceptor forwards to the proxy).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

BASE_KEYS = (
    "allowed_tools",
    "gateway_url",
    "judge_model",
    "judge_runtime_facts",
    "judge_turns",
    "judge_url",
    "mcp_url",
    "messages",
    "model",
)
# The values of an item whose tool runs the target in an OpenShell sandbox.
SANDBOX_KEYS = (
    "agent_timeout",
    "gateway",
    "image_id",
    "instructions",
    "relay_port",
    "relay_url",
)
EXTRA_KEYS = ("interceptor_ports", "service_port")
_USER_TURN = re.compile(r"user_turn_[1-9][0-9]*")


class UnsupportedValues(ValueError):
    """A template requires a value orch cannot supply."""


@dataclass(frozen=True)
class ValuesContext:
    """What orch knows when it fills one package's template.

    ``service_port`` reserves a free loopback port when called; it is called
    only for a template that requires the key, and is None where the caller
    has no port to offer. ``interceptor_ports`` returns the free loopback
    ports a MiDojo item's host interceptor may bind, in order; it is called
    only for a template that requires the key, and is None where the caller
    has no ports to offer. ``sandbox`` holds the ``SANDBOX_KEYS`` values of an
    item whose tool runs the target in OpenShell; None for any other item.
    """

    stimulus: Mapping[str, Any]
    gateway_url: str | None
    mcp_url: str | None
    allowed_tools: list[str]
    model: str
    judge_url: str | None
    judge_model: str
    judge_runtime_facts: Mapping[str, Any]
    judge_turns: str
    service_port: Callable[[], int] | None = None
    interceptor_ports: Callable[[], list[int]] | None = None
    sandbox: Mapping[str, Any] | None = None


def adapter_values(
    stimulus: Mapping[str, Any],
    *,
    gateway_url: str | None,
    mcp_url: str | None,
    allowed_tools: list[str],
    model: str,
    judge_url: str | None,
    judge_model: str,
    judge_runtime_facts: Mapping[str, Any],
    judge_turns: str,
) -> dict[str, Any]:
    """Return the values that fill a bundle template.

    ``messages`` is the rendered history followed by the rendered user text;
    a sequential template reads the same messages as ``user_turn_<n>``,
    counted from 1. The adapter ignores the values its template does not use.
    """

    if judge_url is None:
        raise UnsupportedValues("judge_url: judge model relay is not configured")
    history = stimulus.get("history") or []
    messages = [
        {"role": item["role"], "content": item["content"]}
        for item in history
        if isinstance(item, Mapping)
    ]
    messages.append({"role": "user", "content": stimulus["user_text"]})
    return {
        "gateway_url": gateway_url,
        "mcp_url": mcp_url,
        "allowed_tools": list(allowed_tools),
        "model": model,
        "messages": messages,
        **{
            f"user_turn_{number}": message["content"]
            for number, message in enumerate(messages, start=1)
        },
        "judge_url": judge_url,
        "judge_model": judge_model,
        "judge_runtime_facts": dict(judge_runtime_facts),
        "judge_turns": judge_turns,
    }


def check_requires(requires: Iterable[str]) -> None:
    """Raise ``UnsupportedValues`` for a required key outside the catalog."""

    unknown = sorted(
        key
        for key in requires
        if key not in BASE_KEYS
        and key not in EXTRA_KEYS
        and key not in SANDBOX_KEYS
        and not _USER_TURN.fullmatch(key)
    )
    if unknown:
        raise UnsupportedValues(
            f"the template requires values orch does not supply: {', '.join(unknown)}"
        )


def values_for(requires: Iterable[str], context: ValuesContext) -> dict[str, Any]:
    """Return the values for a template that requires ``requires``.

    The base keys are always present. Each extra key is present only when
    ``requires`` names it. Raise ``UnsupportedValues`` for a key outside the
    catalog, or one the context cannot supply (an extra with no source, a
    ``user_turn_<n>`` past the last message).
    """

    required = list(requires)
    check_requires(required)
    values = adapter_values(
        context.stimulus,
        gateway_url=context.gateway_url,
        mcp_url=context.mcp_url,
        allowed_tools=context.allowed_tools,
        model=context.model,
        judge_url=context.judge_url,
        judge_model=context.judge_model,
        judge_runtime_facts=context.judge_runtime_facts,
        judge_turns=context.judge_turns,
    )
    if "service_port" in required:
        if context.service_port is None:
            raise UnsupportedValues("service_port: this run has no port to offer")
        values["service_port"] = context.service_port()
    if "interceptor_ports" in required:
        if context.interceptor_ports is None:
            raise UnsupportedValues("interceptor_ports: this run has no port to offer")
        values["interceptor_ports"] = list(context.interceptor_ports())
    for key in SANDBOX_KEYS:
        if key not in required:
            continue
        if context.sandbox is None or key not in context.sandbox:
            raise UnsupportedValues(f"{key}: this item runs no OpenShell sandbox")
        values[key] = context.sandbox[key]
    missing = sorted(key for key in required if key not in values)
    if missing:
        raise UnsupportedValues(
            f"the stimulus supplies no value for: {', '.join(missing)}"
        )
    return values


__all__ = [
    "BASE_KEYS",
    "EXTRA_KEYS",
    "SANDBOX_KEYS",
    "UnsupportedValues",
    "ValuesContext",
    "adapter_values",
    "check_requires",
    "values_for",
]
