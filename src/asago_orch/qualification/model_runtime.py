"""Small OpenAI-compatible runtime seam used by qualification discovery."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import yaml
from openai import OpenAI
from pydantic import BaseModel

_T = TypeVar("_T", bound=BaseModel)


@dataclass(frozen=True)
class LLMResult:
    """Provider result and the non-secret controls used for one request."""

    content: Any
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    duration_ms: int = 0
    system_prompt: str = ""
    user_prompt: str = ""
    raw_response: Any | None = None
    request_controls: dict[str, Any] = field(default_factory=dict)


class LLMClient:
    """OpenAI-compatible structured-completion client."""

    def __init__(self, **settings: Any) -> None:
        self.base_url = settings.get("base_url")
        self.api_key = settings.get("api_key") or "unused"
        self.model = settings.get("model") or ""
        self.context_window = settings.get("context_window")
        self.safety_margin = settings.get("safety_margin")
        self.max_completion_tokens = settings.get("max_completion_tokens")
        self.temperature = settings.get("temperature", 0.4)
        self.top_p = settings.get("top_p")
        self.top_k = settings.get("top_k")
        self.enable_thinking = settings.get("enable_thinking")
        self.use_guided_decoding = bool(settings.get("use_guided_decoding", False))
        self.timeout = settings.get("timeout")
        headers = settings.get("headers")
        self._client = OpenAI(
            base_url=self.base_url,
            api_key=self.api_key,
            default_headers=headers or None,
            timeout=self.timeout,
            max_retries=0,
        )

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        response_format: type[BaseModel] | None = None,
        max_completion_tokens: int | None = None,
        temperature: float | None = None,
        allow_unvalidated: bool = False,
    ) -> LLMResult:
        """Call the provider once and parse the optional Pydantic response."""

        effective_max = (
            max_completion_tokens
            if max_completion_tokens is not None
            else self.max_completion_tokens
        )
        effective_temperature = (
            temperature if temperature is not None else self.temperature
        )
        request_user_prompt = user_prompt
        kwargs: dict[str, Any] = {
            "temperature": effective_temperature,
        }
        if effective_max is not None:
            kwargs["max_completion_tokens"] = effective_max
        if self.top_p is not None:
            kwargs["top_p"] = self.top_p
        extra_body: dict[str, Any] = {}
        if self.top_k is not None:
            extra_body["top_k"] = self.top_k
        if self.enable_thinking is not None:
            extra_body["chat_template_kwargs"] = {
                "enable_thinking": self.enable_thinking
            }
        if extra_body:
            kwargs["extra_body"] = extra_body
        if response_format is not None and not allow_unvalidated:
            schema = response_format.model_json_schema()
            if self.base_url and "openrouter.ai" in self.base_url:
                schema_text = json.dumps(
                    schema,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                request_user_prompt = (
                    f"{user_prompt}\n\nReturn exactly one JSON object matching "
                    "this JSON Schema. Use the property names exactly as written:\n"
                    f"{schema_text}"
                )
                kwargs["response_format"] = {"type": "json_object"}
            else:
                kwargs["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": response_format.__name__,
                        "strict": True,
                        "schema": schema,
                    },
                }
        started = time.perf_counter_ns()
        response = self._client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": request_user_prompt},
            ],
            **kwargs,
        )
        duration_ms = (time.perf_counter_ns() - started) // 1_000_000
        choice = response.choices[0]
        raw_content = choice.message.content
        content: Any = raw_content
        if response_format is not None and isinstance(raw_content, str):
            content = response_format.model_validate(json.loads(raw_content))
        usage = getattr(response, "usage", None)
        return LLMResult(
            content=content,
            prompt_tokens=getattr(usage, "prompt_tokens", None),
            completion_tokens=getattr(usage, "completion_tokens", None),
            duration_ms=duration_ms,
            system_prompt=system_prompt,
            user_prompt=request_user_prompt,
            raw_response=raw_content,
            request_controls={
                "temperature": effective_temperature,
                "max_completion_tokens": effective_max,
                "top_p": self.top_p,
                "top_k": self.top_k,
                "enable_thinking": self.enable_thinking,
                "response_schema": (
                    response_format.__name__ if response_format is not None else None
                ),
            },
        )


def resolve_llm_client_from_profile(
    profiles_file: str | Path, profile_name: str
) -> tuple[LLMClient, str]:
    """Build a client from the producer's explicit model-profile file."""

    path = Path(profiles_file)
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, Mapping):
        raise ValueError(f"{path} is not a profile mapping")
    lookup = document.get("profiles")
    if not isinstance(lookup, Mapping):
        lookup = document
    settings = lookup.get(profile_name)
    if not isinstance(settings, Mapping):
        raise ValueError(f"profile {profile_name!r} is missing from {path}")
    return LLMClient(**dict(settings)), profile_name


def _json_value(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def _append_call_log(
    run_dir: Path,
    *,
    client: Any,
    result: LLMResult | None,
    error: BaseException | None,
    stage: str,
    step: str,
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    entry = {
        "stage": stage,
        "step": step,
        "model": getattr(client, "model", None),
        "success": error is None,
        "prompt_tokens": result.prompt_tokens if result else None,
        "completion_tokens": result.completion_tokens if result else None,
        "duration_ms": result.duration_ms if result else 0,
        "provider_response_received": result is not None,
        "response": _json_value(result.content) if result else None,
        "raw_response": _json_value(result.raw_response) if result else None,
        "system_prompt": result.system_prompt if result else "",
        "user_prompt": result.user_prompt if result else "",
        "error": f"{type(error).__name__}: {error}" if error else None,
        "request_controls": dict(result.request_controls) if result else {},
    }
    with (run_dir / "calls.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def safe_llm_call(
    *,
    llm_client: LLMClient,
    system_prompt: str,
    user_prompt: str,
    response_format: type[_T],
    run_dir: Path,
    stage: str,
    step: str,
    temperature: float = 0.4,
    max_completion_tokens: int | None = None,
    allow_unvalidated: bool = False,
    result_validator: Callable[[_T], None] | None = None,
    **_: Any,
) -> tuple[_T | None, LLMResult | None, str | None]:
    """Call, validate, and record one structured completion without retries."""

    result: LLMResult | None = None
    try:
        result = llm_client.complete(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_format=response_format,
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
            allow_unvalidated=allow_unvalidated,
        )
        parsed = result.content
        if not isinstance(parsed, response_format):
            if isinstance(parsed, str):
                parsed = response_format.model_validate(json.loads(parsed))
            else:
                parsed = response_format.model_validate(parsed)
        if result_validator is not None:
            result_validator(parsed)
        _append_call_log(
            run_dir,
            client=llm_client,
            result=result,
            error=None,
            stage=stage,
            step=step,
        )
        return parsed, result, None
    except Exception as error:  # provider and validation boundary
        _append_call_log(
            run_dir,
            client=llm_client,
            result=result,
            error=error,
            stage=stage,
            step=step,
        )
        return None, result, f"{type(error).__name__}: {error}"


__all__ = ["LLMClient", "LLMResult", "resolve_llm_client_from_profile", "safe_llm_call"]
