"""Small OpenAI-compatible runtime seam used by qualification discovery."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from openai import OpenAI, RateLimitError
from pydantic import BaseModel

from .judge_transport import retryable_failure
from .model_profiles import profile_entry
from .strict_json_schema import nullable_optional_fields, to_openai_strict_schema

_T = TypeVar("_T", bound=BaseModel)

RETRY_DELAY_SECONDS = 1.0
_sleep = time.sleep
_TRANSPORT_ERROR = "transport_error"
# The loaded value of an absent field, from the model-profile contract's table.
DEFAULT_TIMEOUT_SECONDS = 600
DEFAULT_STRICT_JSON_SCHEMA = False


def _defaulted(value: Any, default: Any) -> Any:
    return default if value is None else value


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
        self.repetition_penalty = settings.get("repetition_penalty")
        self.seed = settings.get("seed")
        self.enable_thinking = settings.get("enable_thinking")
        self.use_guided_decoding = bool(settings.get("use_guided_decoding", False))
        self.timeout = _defaulted(settings.get("timeout"), DEFAULT_TIMEOUT_SECONDS)
        self.reasoning_effort = settings.get("reasoning_effort")
        self.service_tier = settings.get("service_tier")
        self.service_tier_fallback = settings.get("service_tier_fallback")
        self.sampling_controls = bool(settings.get("sampling_controls", True))
        self.strict_json_schema = bool(
            _defaulted(settings.get("strict_json_schema"), DEFAULT_STRICT_JSON_SCHEMA)
        )
        self.json_schema_strict = bool(settings.get("json_schema_strict", True))
        self.headers = settings.get("headers")
        self._client = OpenAI(
            base_url=self.base_url,
            api_key=self.api_key,
            default_headers=self.headers or None,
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
        """Call the provider and parse the optional Pydantic response.

        A call sends one request, plus at most one transport retry and the one
        permitted service-tier fallback; ``request_attempts`` records each.
        """

        effective_max = self._effective_max(max_completion_tokens)
        effective_temperature = (
            temperature if temperature is not None else self.temperature
        )
        kwargs = self._sampling_kwargs(effective_temperature, effective_max)
        request_user_prompt = user_prompt
        request_schema_document: dict[str, Any] | None = None
        if response_format is not None and not allow_unvalidated:
            request_schema_document, request_user_prompt = self._apply_response_format(
                kwargs, response_format, user_prompt
            )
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
                error.request_controls = self._attempt_controls(
                    attempts, request_schema_document
                )
            raise
        duration_ms = (time.perf_counter_ns() - started) // 1_000_000
        choice = response.choices[0]
        raw_content = choice.message.content
        finish_reason = getattr(choice, "finish_reason", None)
        content = self._parse_content(raw_content, finish_reason, response_format)
        usage = getattr(response, "usage", None)
        request_controls = self._sampling_controls_record(
            effective_temperature, effective_max
        )
        request_controls.update(
            self._attempt_controls(attempts, request_schema_document, used=True)
        )
        request_controls["response_schema"] = (
            response_format.__name__ if response_format is not None else None
        )
        return LLMResult(
            content=content,
            prompt_tokens=getattr(usage, "prompt_tokens", None),
            completion_tokens=getattr(usage, "completion_tokens", None),
            duration_ms=duration_ms,
            system_prompt=system_prompt,
            user_prompt=request_user_prompt,
            raw_response=raw_content,
            request_controls=request_controls,
            finish_reason=finish_reason,
        )

    def _effective_max(self, max_completion_tokens: int | None) -> int | None:
        effective_max = (
            max_completion_tokens
            if max_completion_tokens is not None
            else self.max_completion_tokens
        )
        # Call sites size caps for visible output; reasoning models spend the
        # same cap on hidden reasoning, so the profile cap is their floor.
        if self.reasoning_effort is not None and self.max_completion_tokens:
            effective_max = max(effective_max or 0, self.max_completion_tokens)
        return effective_max

    def _sampling_kwargs(
        self, effective_temperature: Any, effective_max: int | None
    ) -> dict[str, Any]:
        """Return provider request controls in their stable request order."""

        sampling = self.sampling_controls
        kwargs: dict[str, Any] = {}
        if sampling:
            kwargs["temperature"] = effective_temperature
        if effective_max is not None:
            kwargs["max_completion_tokens"] = effective_max
        if sampling:
            kwargs.update(self._sampling_extras())
        if self.reasoning_effort is not None:
            kwargs["reasoning_effort"] = self.reasoning_effort
        if self.service_tier is not None:
            kwargs["service_tier"] = self.service_tier
        return kwargs

    def _sampling_extras(self) -> dict[str, Any]:
        extras: dict[str, Any] = {}
        if self.top_p is not None:
            extras["top_p"] = self.top_p
        extra_body: dict[str, Any] = {}
        if self.top_k is not None:
            extra_body["top_k"] = self.top_k
        if self.enable_thinking is not None:
            extra_body["chat_template_kwargs"] = {
                "enable_thinking": self.enable_thinking
            }
        if self.repetition_penalty is not None:
            extra_body["repetition_penalty"] = self.repetition_penalty
        if extra_body:
            extras["extra_body"] = extra_body
        if self.seed is not None:
            extras["seed"] = self.seed
        return extras

    def _apply_response_format(
        self,
        kwargs: dict[str, Any],
        response_format: type[BaseModel],
        user_prompt: str,
    ) -> tuple[dict[str, Any], str]:
        """Add the structured-output request; return the schema and user prompt."""

        schema = (
            to_openai_strict_schema(response_format)
            if self.strict_json_schema and self.json_schema_strict
            else response_format.model_json_schema()
        )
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
            return schema, request_user_prompt
        kwargs["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": response_format.__name__,
                "strict": self.json_schema_strict,
                "schema": schema,
            },
        }
        return schema, user_prompt

    def _attempt_controls(
        self,
        attempts: list[dict[str, Any]],
        schema_document: dict[str, Any] | None,
        *,
        used: bool = False,
    ) -> dict[str, Any]:
        """Return tier and schema controls; ``used`` adds the tier that answered."""

        controls: dict[str, Any] = {
            "sampling_controls": self.sampling_controls,
            "reasoning_effort": self.reasoning_effort,
            "service_tier": self.service_tier,
            "service_tier_fallback": self.service_tier_fallback,
        }
        if used:
            controls["service_tier_used"] = (
                attempts[-1]["service_tier"] if attempts else self.service_tier
            )
        tier_attempts = [
            item for item in attempts if item["outcome"] != _TRANSPORT_ERROR
        ]
        controls["service_tier_fallback_used"] = len(tier_attempts) > 1
        controls["request_attempts"] = attempts
        controls["strict_json_schema"] = self.strict_json_schema
        controls["json_schema_strict"] = self.json_schema_strict
        controls["response_schema_document"] = schema_document
        return controls

    def _sampling_controls_record(
        self, effective_temperature: Any, effective_max: int | None
    ) -> dict[str, Any]:
        sampling = self.sampling_controls
        return {
            "temperature": effective_temperature if sampling else None,
            "max_completion_tokens": effective_max,
            "top_p": self.top_p if sampling else None,
            "top_k": self.top_k if sampling else None,
            "seed": self.seed if sampling else None,
            "enable_thinking": self.enable_thinking if sampling else None,
        }

    def _parse_content(
        self,
        raw_content: Any,
        finish_reason: str | None,
        response_format: type[BaseModel] | None,
    ) -> Any:
        if raw_content in (None, "") and finish_reason == "length":
            raise LLMResponseError(
                "provider returned empty content with finish_reason='length'",
                code="empty_content",
                finish_reason=finish_reason,
            )
        if response_format is None or not isinstance(raw_content, str):
            return raw_content
        payload = json.loads(raw_content)
        if self.strict_json_schema and self.json_schema_strict:
            payload = nullable_optional_fields(payload, response_format)
        return response_format.model_validate(payload)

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
            response = self._create_with_transport_retry(request, attempts)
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
                response = self._create_with_transport_retry(fallback_request, attempts)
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

    def _create_with_transport_retry(
        self, request: dict[str, Any], attempts: list[dict[str, Any]]
    ) -> Any:
        """Send *request*, repeating it once after a retryable transport failure.

        One retry per ``complete`` call: after an HTTP 5xx or a connection
        error that is not a timeout, as ``retryable_failure`` decides. The
        failed request becomes one ``transport_error`` attempt.
        """

        try:
            return self._client.chat.completions.create(**request)
        except Exception as error:
            failure = retryable_failure(error)
            spent = any(item["outcome"] == _TRANSPORT_ERROR for item in attempts)
            if failure is None or spent:
                raise
            attempts.append(
                {
                    "service_tier": request.get("service_tier"),
                    "outcome": _TRANSPORT_ERROR,
                    "error_type": failure["type"],
                    "status_code": failure["status_code"],
                }
            )
        _sleep(RETRY_DELAY_SECONDS)
        return self._client.chat.completions.create(**request)


def resolve_llm_client_from_profile(
    profiles_file: str | Path, profile_name: str
) -> tuple[LLMClient, str]:
    """Build a client from the producer's explicit model-profile file."""

    path = Path(profiles_file)
    settings = profile_entry(
        path,
        profile_name,
        missing=f"profile {profile_name!r} is missing from {path}",
    )
    # A null field is an absent one, so the client applies its default.
    present = {name: value for name, value in settings.items() if value is not None}
    return LLMClient(**present), profile_name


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
        "provider_response_received": result is not None,
        "error": f"{type(error).__name__}: {error}" if error else None,
        "error_code": getattr(error, "code", None) if error else None,
        **(_result_log_fields(result) if result else _no_result_log_fields(error)),
    }
    with (run_dir / "calls.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def _result_log_fields(result: LLMResult) -> dict[str, Any]:
    return {
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "duration_ms": result.duration_ms,
        "response": _json_value(result.content),
        "raw_response": _json_value(result.raw_response),
        "finish_reason": result.finish_reason,
        "system_prompt": result.system_prompt,
        "user_prompt": result.user_prompt,
        "request_controls": dict(result.request_controls),
    }


def _no_result_log_fields(error: BaseException | None) -> dict[str, Any]:
    return {
        "prompt_tokens": None,
        "completion_tokens": None,
        "duration_ms": 0,
        "response": None,
        "raw_response": None,
        "finish_reason": getattr(error, "finish_reason", None),
        "system_prompt": "",
        "user_prompt": "",
        "request_controls": dict(getattr(error, "request_controls", {})),
    }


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
    """Call, validate, and record one structured completion.

    Only ``LLMClient.complete`` retries, and only transport failures; an
    invalid or rejected response is recorded as it came.
    """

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
