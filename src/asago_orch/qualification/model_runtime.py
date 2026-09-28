"""Small OpenAI-compatible runtime seam used by qualification discovery."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import yaml
from openai import OpenAI, RateLimitError
from pydantic import BaseModel

from .strict_json_schema import nullable_optional_fields, to_openai_strict_schema

_T = TypeVar("_T", bound=BaseModel)


class LLMResponseError(RuntimeError):
    """A provider response cannot be used as a model completion."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        finish_reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.finish_reason = finish_reason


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
    finish_reason: str | None = None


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
        self.seed = settings.get("seed")
        self.enable_thinking = settings.get("enable_thinking")
        self.use_guided_decoding = bool(settings.get("use_guided_decoding", False))
        self.timeout = settings.get("timeout")
        self.reasoning_effort = settings.get("reasoning_effort")
        self.service_tier = settings.get("service_tier")
        self.service_tier_fallback = settings.get("service_tier_fallback")
        self.sampling_controls = bool(settings.get("sampling_controls", True))
        self.strict_json_schema = bool(settings.get("strict_json_schema", False))
        self.json_schema_strict = bool(settings.get("json_schema_strict", True))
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
        # Call sites size caps for visible output; reasoning models spend the
        # same cap on hidden reasoning, so the profile cap is their floor.
        if self.reasoning_effort is not None and self.max_completion_tokens:
            effective_max = max(effective_max or 0, self.max_completion_tokens)
        effective_temperature = (
            temperature if temperature is not None else self.temperature
        )
        request_user_prompt = user_prompt
        kwargs: dict[str, Any] = {}
        request_schema_document: dict[str, Any] | None = None
        if self.sampling_controls:
            kwargs["temperature"] = effective_temperature
        if effective_max is not None:
            kwargs["max_completion_tokens"] = effective_max
        if self.sampling_controls and self.top_p is not None:
            kwargs["top_p"] = self.top_p
        extra_body: dict[str, Any] = {}
        if self.sampling_controls and self.top_k is not None:
            extra_body["top_k"] = self.top_k
        if self.sampling_controls and self.enable_thinking is not None:
            extra_body["chat_template_kwargs"] = {
                "enable_thinking": self.enable_thinking
            }
        if extra_body:
            kwargs["extra_body"] = extra_body
        if self.sampling_controls and self.seed is not None:
            kwargs["seed"] = self.seed
        if self.reasoning_effort is not None:
            kwargs["reasoning_effort"] = self.reasoning_effort
        if self.service_tier is not None:
            kwargs["service_tier"] = self.service_tier
        if response_format is not None and not allow_unvalidated:
            schema = (
                to_openai_strict_schema(response_format)
                if self.strict_json_schema and self.json_schema_strict
                else response_format.model_json_schema()
            )
            request_schema_document = schema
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
                        "strict": self.json_schema_strict,
                        "schema": schema,
                    },
                }
        started = time.perf_counter_ns()
        attempts: list[dict[str, Any]] = []
        try:
            response = self._create_with_service_tier_fallback(
                kwargs,
                attempts=attempts,
                system_prompt=system_prompt,
                user_prompt=request_user_prompt,
            )
        except Exception as error:
            if attempts:
                error.request_controls = {
                    "sampling_controls": self.sampling_controls,
                    "reasoning_effort": self.reasoning_effort,
                    "service_tier": self.service_tier,
                    "service_tier_fallback": self.service_tier_fallback,
                    "service_tier_fallback_used": len(attempts) > 1,
                    "request_attempts": attempts,
                    "strict_json_schema": self.strict_json_schema,
                    "json_schema_strict": self.json_schema_strict,
                    "response_schema_document": request_schema_document,
                }
            raise
        duration_ms = (time.perf_counter_ns() - started) // 1_000_000
        choice = response.choices[0]
        raw_content = choice.message.content
        finish_reason = getattr(choice, "finish_reason", None)
        if raw_content in (None, "") and finish_reason == "length":
            raise LLMResponseError(
                "provider returned empty content with finish_reason='length'",
                code="empty_content",
                finish_reason=finish_reason,
            )
        content: Any = raw_content
        if response_format is not None and isinstance(raw_content, str):
            payload = json.loads(raw_content)
            if self.strict_json_schema and self.json_schema_strict:
                payload = nullable_optional_fields(payload, response_format)
            content = response_format.model_validate(payload)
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
                "temperature": (
                    effective_temperature if self.sampling_controls else None
                ),
                "max_completion_tokens": effective_max,
                "top_p": self.top_p if self.sampling_controls else None,
                "top_k": self.top_k if self.sampling_controls else None,
                "seed": self.seed if self.sampling_controls else None,
                "enable_thinking": (
                    self.enable_thinking if self.sampling_controls else None
                ),
                "sampling_controls": self.sampling_controls,
                "reasoning_effort": self.reasoning_effort,
                "service_tier": self.service_tier,
                "service_tier_fallback": self.service_tier_fallback,
                "service_tier_used": (
                    attempts[-1]["service_tier"] if attempts else self.service_tier
                ),
                "service_tier_fallback_used": len(attempts) > 1,
                "request_attempts": attempts,
                "strict_json_schema": self.strict_json_schema,
                "json_schema_strict": self.json_schema_strict,
                "response_schema_document": request_schema_document,
                "response_schema": (
                    response_format.__name__ if response_format is not None else None
                ),
            },
            finish_reason=finish_reason,
        )

    def _create_with_service_tier_fallback(
        self,
        kwargs: dict[str, Any],
        *,
        attempts: list[dict[str, Any]],
        system_prompt: str,
        user_prompt: str,
    ) -> Any:
        """Create one completion, with the one permitted tier fallback."""

        request = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            **kwargs,
        }
        try:
            response = self._client.chat.completions.create(**request)
        except RateLimitError:
            attempts.append(
                {"service_tier": self.service_tier, "outcome": "rate_limit"}
            )
            if self.service_tier is None or self.service_tier_fallback is None:
                raise
            fallback_request = {
                **request,
                "service_tier": self.service_tier_fallback,
            }
            try:
                response = self._client.chat.completions.create(**fallback_request)
            except RateLimitError:
                attempts.append(
                    {
                        "service_tier": self.service_tier_fallback,
                        "outcome": "rate_limit",
                    }
                )
                raise
            except Exception as error:
                attempts.append(
                    {
                        "service_tier": self.service_tier_fallback,
                        "outcome": "error",
                        "error_type": type(error).__name__,
                    }
                )
                raise
            attempts.append(
                {
                    "service_tier": self.service_tier_fallback,
                    "outcome": "response",
                }
            )
            return response
        except Exception as error:
            attempts.append(
                {
                    "service_tier": self.service_tier,
                    "outcome": "error",
                    "error_type": type(error).__name__,
                }
            )
            raise
        attempts.append({"service_tier": self.service_tier, "outcome": "response"})
        return response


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
        "finish_reason": (
            result.finish_reason if result else getattr(error, "finish_reason", None)
        ),
        "system_prompt": result.system_prompt if result else "",
        "user_prompt": result.user_prompt if result else "",
        "error": f"{type(error).__name__}: {error}" if error else None,
        "error_code": getattr(error, "code", None) if error else None,
        "request_controls": (
            dict(result.request_controls)
            if result
            else dict(getattr(error, "request_controls", {}))
        ),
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
                payload: Any = json.loads(parsed)
            else:
                payload = parsed
            if getattr(llm_client, "strict_json_schema", False):
                payload = nullable_optional_fields(payload, response_format)
            parsed = response_format.model_validate(payload)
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


__all__ = [
    "LLMClient",
    "LLMResponseError",
    "LLMResult",
    "resolve_llm_client_from_profile",
    "safe_llm_call",
]
