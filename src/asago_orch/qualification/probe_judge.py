"""Semantic judge access for detector probes.

The score stage probes reply-graded packages with gold assistant replies. A
package that declares ``judge.json`` needs a semantic judge verdict for each
probe; this module supplies the live client (the same Gemma profile, prompt,
and request controls as the execute stage's runtime judge) and the saved
verdict records that make a rescore deterministic.

Each judged probe writes one ``judge-<probe>.json`` record. A later probe run
loads those records as ``reuse`` for ``evaluate_frozen_judge``: a request
whose digest matches a saved record takes the saved verdict without a model
call. A record is reusable only when its prompt version and model match the
current judge, so a prompt or model change dispatches every request again.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .frozen_judge import FrozenJudgeResult, judge_request_key
from .frozen_judge_transport import (
    JUDGE_PROMPT_VERSION,
    JUDGE_SYSTEM_PROMPT,
    CompletionCreate,
    JudgeTransportResult,
    request_judge,
)
from .live_helpers import (
    GENERATION_MODEL,
    JUDGE_MAX_COMPLETION_TOKENS,
    JUDGE_TIMEOUT_SECONDS,
)

JUDGE_RECORD_SCHEMA = "detector-probe-judge-v1"
JUDGE_RECORD_PREFIX = "judge-"
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def judge_record_path(directory: Path, probe_id: str) -> Path:
    """Return the record file for one probe inside ``directory``."""

    return directory / f"{JUDGE_RECORD_PREFIX}{_UNSAFE_NAME.sub('-', probe_id)}.json"


def load_saved_verdicts(
    directories: Iterable[Path],
    *,
    prompt_version: str = JUDGE_PROMPT_VERSION,
    model: str = GENERATION_MODEL,
) -> dict[str, dict[str, Any]]:
    """Return ``{request key: judge response}`` from saved judge records.

    Only records whose judge returned a response object under
    ``prompt_version`` and ``model`` are reusable; a transport failure, an
    unanswered request, or a verdict from another prompt or model (including
    a record that names neither) is dispatched again.
    """

    saved: dict[str, dict[str, Any]] = {}
    for directory in directories:
        for path in sorted(Path(directory).glob(f"{JUDGE_RECORD_PREFIX}*.json")):
            verdict = _record_verdict(_read_record(path), prompt_version, model)
            if verdict is not None:
                saved[verdict[0]] = verdict[1]
    return saved


def _read_record(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _record_verdict(
    record: Any, prompt_version: str, model: str
) -> tuple[str, dict[str, Any]] | None:
    """Return ``(key, response)`` when the record is reusable, else ``None``."""

    if (
        not isinstance(record, dict)
        or record.get("schema") != JUDGE_RECORD_SCHEMA
        or record.get("prompt_version") != prompt_version
        or record.get("model") != model
    ):
        return None
    key = record.get("key")
    result = record.get("result")
    output = result.get("output") if isinstance(result, dict) else None
    if isinstance(key, str) and isinstance(output, dict):
        return key, dict(output)
    return None


@dataclass
class LiveJudgeClient:
    """Dispatch one judge request per probe to the configured Gemma profile."""

    profile: str
    model: str
    completion_create: CompletionCreate
    last_transport: JudgeTransportResult | None = field(default=None, init=False)

    def __call__(self, request: dict[str, Any]) -> dict[str, Any]:
        self.last_transport = None
        transport = request_judge(
            JUDGE_SYSTEM_PROMPT,
            json.dumps(request, ensure_ascii=False, sort_keys=True, indent=2),
            model=self.model,
            completion_create=self.completion_create,
            temperature=0.0,
            enable_thinking=False,
            max_completion_tokens=JUDGE_MAX_COMPLETION_TOKENS,
            timeout=JUDGE_TIMEOUT_SECONDS,
            max_retries=0,
        )
        self.last_transport = transport
        if transport.status != "parsed":
            raise RuntimeError(f"probe judge transport {transport.status}")
        return transport.parsed


def openai_completion_create(profile: dict[str, Any]) -> CompletionCreate:
    """Build the chat-completions callable the execute stage's judge uses."""

    from openai import OpenAI

    client = OpenAI(
        base_url=profile["base_url"],
        api_key=profile["api_key"],
        timeout=JUDGE_TIMEOUT_SECONDS,
        max_retries=0,
        default_headers=profile.get("headers") or None,
    )

    def completion_create(**kwargs: Any) -> Any:
        # request_judge records its retry and timeout controls; the SDK
        # client owns those transport settings rather than the body.
        kwargs.pop("timeout", None)
        kwargs.pop("max_retries", None)
        return client.chat.completions.create(**kwargs)

    return completion_create


def live_judge_client(
    profile_name: str,
    profiles_file: Path,
    *,
    completion_factory: Callable[[dict[str, Any]], CompletionCreate] | None = None,
) -> LiveJudgeClient:
    """Return a live client for ``profile_name``; credentials stay in memory."""

    from .run_recipe import read_profile_settings

    profile = read_profile_settings(profiles_file, profile_name)
    if profile.get("model") != GENERATION_MODEL:
        raise ValueError(
            "selected judge profile does not resolve to the approved judge model"
        )
    if not profile.get("api_key") or not profile.get("base_url"):
        raise ValueError("selected judge profile is missing its credentials")
    factory = completion_factory or openai_completion_create
    return LiveJudgeClient(
        profile=profile_name, model=profile["model"], completion_create=factory(profile)
    )


@dataclass
class ProbeJudge:
    """The judge context one probe run evaluates package judges with."""

    client: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    reuse: dict[str, dict[str, Any]] = field(default_factory=dict)
    record_dir: Path | None = None
    # The model saved verdicts were matched against, recorded when the client
    # does not name one so that reused records stay reusable.
    model: str | None = None

    def record(self, probe_id: str, result: FrozenJudgeResult) -> None:
        """Persist the judge request, verdict, and transport for one probe."""

        if self.record_dir is None:
            return
        transport = getattr(self.client, "last_transport", None)
        record = {
            "schema": JUDGE_RECORD_SCHEMA,
            "probe_id": probe_id,
            "key": judge_request_key(result.request) if result.request else None,
            "prompt_version": JUDGE_PROMPT_VERSION,
            "profile": getattr(self.client, "profile", None),
            "model": getattr(self.client, "model", None) or self.model,
            "result": result.as_dict(),
            "transport": (
                transport.as_dict()
                if result.dispatched and isinstance(transport, JudgeTransportResult)
                else None
            ),
        }
        path = judge_record_path(self.record_dir, probe_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def before_probe(self) -> None:
        if isinstance(self.client, LiveJudgeClient):
            self.client.last_transport = None


__all__ = [
    "JUDGE_RECORD_SCHEMA",
    "LiveJudgeClient",
    "ProbeJudge",
    "judge_record_path",
    "live_judge_client",
    "load_saved_verdicts",
    "openai_completion_create",
]
