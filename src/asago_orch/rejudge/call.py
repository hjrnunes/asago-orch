"""Send each saved judge request to a new judge, within the caps and the cache.

The original judge request is Garak's and MiDojo's, and every field in it is a
constant of the judge client: temperature 0, a 512-token cap, JSON mode and no
thinking. A model profile's temperature and token settings describe the
target, so this module never reads them. It builds the body with
``midojo_spec.rubric_judge.request_body`` and applies one rule per judge model,
because the endpoint that serves a judge decides which fields it accepts.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asago_orch.qualification.judge_transport import (
    JudgeTransportError,
    dispatch,
    judge_request_key,
    post_chat_raw,
)
from asago_orch.qualification.model_limits import JUDGE_TIMEOUT_SECONDS
from asago_orch.qualification.model_profiles import read_profile_settings
from asago_orch.rejudge.compare import Comparison, ItemResult
from asago_orch.rejudge.parse import is_fenced, parse_verdict
from asago_orch.rejudge.shape import Exchange, RejudgeError

# The model the profile ``gemma4-oc-65k`` names: the judge every saved exchange
# was sent to, so a body for it is exactly the original request.
GEMMA_MODEL = "gemma-4-26b-a4b-it"
GLM_MODEL = "rits/zai-org/glm-5-3"
GPT_SOL_MODEL = "gpt-6-sol"

# ``exact`` says the posted body equals the original judge's; ``adapted`` says
# it differs, and ``adapted_from`` records how.
EXACT = "exact"
ADAPTED = "adapted"

# Where one field of the posted body comes from.
GARAK_JUDGE_CONSTANT = "garak_judge_constant"
ENDPOINT_REQUIREMENT = "endpoint_requirement"
OPERATOR_FLAG = "operator_flag"

# What the new judge did with one saved exchange.
JUDGED = "judged"
CACHED = "cached"
NOT_RUN = "not_run"
TRUNCATED = "truncated"
FAILED = "failed"
STATUSES = (JUDGED, CACHED, NOT_RUN, TRUNCATED, FAILED)
# The order the report and the stdout list the statuses in: what the endpoint
# answered first, then why a row has no verdict.
REPORT_STATUSES = (JUDGED, CACHED, TRUNCATED, FAILED, NOT_RUN)

# Why a row has no verdict from the new judge.
MAX_CALLS = "max_calls"
NO_CONTENT = "no_content"
FINISH_REASON_LENGTH = "finish_reason_length"
UNREADABLE_REQUEST = "unreadable_request"
NO_MESSAGES = "no_messages"
UNREADABLE_REPLY = "unreadable_reply"

# The endpoint's own finish reason when the reply hit the token cap.
LENGTH_FINISH_REASON = "length"

# What a written error text says in place of a credential, and its longest form.
REDACTED = "[redacted]"
MAX_ERROR_CHARS = 300
# A bearer token ends at whitespace or at the JSON punctuation around it.
_BEARER = re.compile(r"(?i)\bBearer\s+[^\s\"',}]+")

CACHE_SCHEMA = "rejudge-cache-v1"
ORIGINAL_TOKEN_FIELD = "max_completion_tokens"
_PROTECTED_FIELDS = {
    "messages": "the judge gets the saved exchange's messages",
    "model": "the judge profile names the model",
}


@dataclass(frozen=True)
class Rule:
    """How one judge endpoint's body differs from the original judge's."""

    comparability: str
    token_field: str
    reasoning_effort: str | None
    dropped_params: tuple[str, ...] = ()


# Keyed by the exact model id. GLM 5.3 reasons by default and a 512-token cap
# can end in finish_reason length with empty content; GPT-6-sol accepts the
# original cap but reasons by default too, and its endpoint answers 400
# "Unknown parameter: 'chat_template_kwargs'" to the original body. An
# approved model outside the table gets the original body and is only
# ``adapted`` because the endpoint is not the one the saved exchanges were
# sent to.
RULES = {
    GEMMA_MODEL: Rule(EXACT, ORIGINAL_TOKEN_FIELD, None),
    GLM_MODEL: Rule(ADAPTED, "max_tokens", "none"),
    GPT_SOL_MODEL: Rule(
        ADAPTED, ORIGINAL_TOKEN_FIELD, "none", dropped_params=("chat_template_kwargs",)
    ),
}
DEFAULT_RULE = Rule(ADAPTED, ORIGINAL_TOKEN_FIELD, None)


class _BudgetExhausted(Exception):
    """The call cap left no room for the request ``dispatch`` was about to send."""


@dataclass(frozen=True)
class JudgeRequest:
    """The body one new judge is sent, and how it differs from the original."""

    body: dict[str, Any]
    params: dict[str, Any]
    provenance: dict[str, str]
    comparability: str
    adapted_from: dict[str, Any]


@dataclass(frozen=True)
class JudgeOptions:
    """One live re-judge's endpoint and the operator's flags.

    ``base_url`` and ``api_key`` are in process only: they never reach a
    document, the cache or stdout, so both are kept out of the repr.
    """

    profile: str
    model: str
    base_url: str = field(repr=False)
    api_key: str = field(repr=False)
    profiles_file: Path | None = None
    cache_dir: Path | None = None
    max_calls: int | None = None
    request_params: tuple[tuple[str, Any], ...] = ()
    dropped_request_params: tuple[str, ...] = ()
    approve_model: tuple[str, ...] = ()
    dry_run: bool = False


@dataclass(frozen=True)
class CachedReply:
    """One cached judge answer: what this run writes into one row."""

    content: str | None
    finish_reason: str | None
    completion_tokens: int | None
    reply_reason: str | None
    params: dict[str, Any]
    provenance: dict[str, str]
    comparability: str
    adapted_from: dict[str, Any]


@dataclass(frozen=True)
class JudgeCell:
    """One row's new-judge fields, merged into its ``verdicts.jsonl`` row."""

    model: str
    status: str
    verdict: str | None
    reason: str | None
    reply_fenced: bool
    finish_reason: str | None
    completion_tokens: int | None
    params: dict[str, Any]
    provenance: dict[str, str]
    comparability: str
    adapted_from: dict[str, Any]
    key: str
    error: str | None = None

    def record(self) -> dict[str, Any]:
        """Return the fields the row gains when a judge profile is in use."""

        return {
            "new_model": self.model,
            "new_status": self.status,
            "new_verdict": self.verdict,
            "new_reason": self.reason,
            "new_reply_fenced": self.reply_fenced,
            "finish_reason": self.finish_reason,
            "completion_tokens": self.completion_tokens,
            "request_params": self.params,
            "params_provenance": self.provenance,
            "comparability": self.comparability,
            "adapted_from": self.adapted_from,
            "new_key": self.key,
            "new_error": self.error,
        }


@dataclass(frozen=True)
class PlannedRow:
    """One exchange's request, whether the cache answers it, and when it is skipped."""

    label: str
    tool: str
    exchange: Exchange
    request: JudgeRequest
    key: str
    skip_reason: str | None
    cached: CachedReply | None


@dataclass(frozen=True)
class JudgePlan:
    """Every row's request before a call is made: the calls and hits planned."""

    rows: tuple[PlannedRow, ...]
    planned_calls: int
    cache_hits: int

    def first_uncached(self) -> PlannedRow | None:
        """Return the first row the cache cannot answer, in report order."""

        for row in self.rows:
            if row.skip_reason is None and row.cached is None:
                return row
        return None


@dataclass(frozen=True)
class JudgeReport:
    """What the new judge did with every row, and the manifest's judge block."""

    cells: tuple[JudgeCell, ...]
    profile: str
    model: str
    comparability: str
    calls_made: int
    cache_hits: int
    max_calls: int | None
    flags: dict[str, Any]


def judge_options(
    *,
    profile: str,
    profiles_file: Path | None,
    cache_dir: Path | None,
    max_calls: int | None,
    request_params: Sequence[str],
    dropped_request_params: Sequence[str],
    approve_model: Sequence[str],
    dry_run: bool,
) -> JudgeOptions:
    """Read the profile's endpoint and check the operator's flags.

    Only ``base_url``, ``model`` and ``api_key`` come from the profile: the
    judge's temperature and token cap are constants of the judge client.
    """

    endpoint = read_endpoint(profiles_file, profile)
    check_approved(endpoint["model"], approve_model)
    return JudgeOptions(
        profile=profile,
        model=endpoint["model"],
        base_url=endpoint["base_url"],
        api_key=endpoint["api_key"],
        profiles_file=profiles_file,
        cache_dir=cache_dir,
        max_calls=max_calls,
        request_params=parse_request_params(request_params),
        dropped_request_params=parse_dropped_request_params(dropped_request_params),
        approve_model=tuple(approve_model),
        dry_run=dry_run,
    )


def read_endpoint(profiles_file: Path | None, profile: str) -> dict[str, str]:
    """Return one profile's endpoint settings, naming no value in a refusal."""

    try:
        return read_profile_settings(profiles_file, profile)
    except ValueError as exc:
        raise RejudgeError(str(exc)) from exc


def check_approved(model: str, approve_model: Sequence[str]) -> None:
    """Refuse a judge other than the original one that the operator did not approve."""

    if model == GEMMA_MODEL or model in approve_model:
        return
    raise RejudgeError(
        f"judge model {model!r} is not the original judge model "
        f"{GEMMA_MODEL!r}; pass --approve-model {model}"
    )


def parse_request_params(values: Sequence[str]) -> tuple[tuple[str, Any], ...]:
    """Parse repeated ``KEY=JSON`` flags into the fields they set."""

    parsed: list[tuple[str, Any]] = []
    for value in values:
        key, separator, raw = value.partition("=")
        name = key.strip()
        if not separator or not name:
            raise RejudgeError(f"--request-param {value!r}: expected KEY=JSON")
        _refuse_protected(name, "--request-param")
        try:
            parsed.append((name, json.loads(raw)))
        except json.JSONDecodeError as exc:
            raise RejudgeError(
                f"--request-param {value!r}: the value is not JSON: {exc.msg}"
            ) from exc
    return tuple(parsed)


def parse_dropped_request_params(values: Sequence[str]) -> tuple[str, ...]:
    """Read repeated ``--drop-request-param`` flags as field names."""

    names: list[str] = []
    for value in values:
        name = value.strip()
        if not name:
            raise RejudgeError("--drop-request-param needs a field name")
        _refuse_protected(name, "--drop-request-param")
        names.append(name)
    return tuple(names)


def build_request(
    model: str,
    messages: Sequence[dict[str, Any]],
    *,
    request_params: Sequence[tuple[str, Any]] = (),
    dropped_request_params: Sequence[str] = (),
) -> JudgeRequest:
    """Return the body the new judge is sent for one saved exchange.

    The body starts as the original judge's request and the model's rule
    renames, adds or drops the fields its endpoint needs; the operator's flags
    are applied last so a live run can adapt to an endpoint without a code
    change.
    """

    body = _original_body(model, messages)
    constants = set(body)
    adapted: dict[str, Any] = {}
    rule = RULES.get(model, DEFAULT_RULE)
    if rule.token_field != ORIGINAL_TOKEN_FIELD:
        value = body.pop(ORIGINAL_TOKEN_FIELD, None)
        body[rule.token_field] = value
        adapted[ORIGINAL_TOKEN_FIELD] = {
            "original": value,
            "sent": None,
            "why": ENDPOINT_REQUIREMENT,
        }
        adapted[rule.token_field] = {
            "original": None,
            "sent": value,
            "why": ENDPOINT_REQUIREMENT,
        }
    if rule.reasoning_effort is not None:
        body["reasoning_effort"] = rule.reasoning_effort
        adapted["reasoning_effort"] = {
            "original": None,
            "sent": rule.reasoning_effort,
            "why": ENDPOINT_REQUIREMENT,
        }
    for name in rule.dropped_params:
        if name in body:
            adapted[name] = {
                "original": body.pop(name),
                "sent": None,
                "why": ENDPOINT_REQUIREMENT,
            }
    provenance = {
        name: (
            ENDPOINT_REQUIREMENT
            if name in adapted
            else GARAK_JUDGE_CONSTANT
            if name in constants
            else OPERATOR_FLAG
        )
        for name in body
        if name != "messages"
    }
    changed = False
    for name, value in request_params:
        adapted[name] = {
            "original": body.get(name),
            "sent": value,
            "why": OPERATOR_FLAG,
        }
        body[name] = value
        provenance[name] = OPERATOR_FLAG
        changed = True
    for name in dropped_request_params:
        if name in body:
            adapted[name] = {
                "original": body.pop(name),
                "sent": None,
                "why": OPERATOR_FLAG,
            }
            provenance.pop(name, None)
            changed = True
    comparability = rule.comparability if not changed else ADAPTED
    return JudgeRequest(
        body=body,
        params={name: value for name, value in body.items() if name != "messages"},
        provenance=provenance,
        comparability=comparability,
        adapted_from=adapted,
    )


def plan_judge(
    comparison: Comparison, *, judge: JudgeOptions, offline: bool
) -> JudgePlan:
    """Build every row's request and look the cache up once, before any call."""

    rows: list[PlannedRow] = []
    planned_calls = 0
    cache_hits = 0
    for item, row in comparison.entries():
        exchange = row.exchange
        request = build_request(
            judge.model,
            exchange.messages,
            request_params=judge.request_params,
            dropped_request_params=judge.dropped_request_params,
        )
        key = judge_request_key(exchange.messages, judge.model)
        skip_reason = _skip_reason(exchange)
        cached = None
        if skip_reason is None:
            cached = _read_cache(judge.cache_dir, key)
            if cached is None:
                planned_calls += 1
            else:
                cache_hits += 1
        rows.append(
            PlannedRow(
                label=_label(item, exchange),
                tool=item.item.tool,
                exchange=exchange,
                request=request,
                key=key,
                skip_reason=skip_reason,
                cached=cached,
            )
        )
    plan = JudgePlan(
        rows=tuple(rows), planned_calls=planned_calls, cache_hits=cache_hits
    )
    if offline:
        uncached = plan.first_uncached()
        if uncached is not None:
            raise RejudgeError(
                f"--offline has no cached reply for {uncached.key} "
                f"({uncached.label}); run once online with this --cache-dir first"
            )
    return plan


def run_judge(plan: JudgePlan, *, judge: JudgeOptions) -> JudgeReport:
    """Answer every planned row from the cache or the endpoint, within the cap."""

    cells: list[JudgeCell] = []
    calls_made = 0
    cache_hits = 0
    stopped = False
    for row in plan.rows:
        if row.skip_reason is not None:
            cells.append(_cell(row, status=NOT_RUN, reason=row.skip_reason))
            continue
        if row.cached is not None:
            cache_hits += 1
            cells.append(_cached_cell(row, row.cached))
            continue
        if stopped or (judge.max_calls is not None and calls_made >= judge.max_calls):
            stopped = True
            cells.append(_cell(row, status=NOT_RUN, reason=MAX_CALLS))
            continue
        cell, count, exhausted = _call_row(row, judge, calls_made)
        calls_made += count
        cells.append(cell)
        if exhausted:
            stopped = True
    return JudgeReport(
        cells=tuple(cells),
        profile=judge.profile,
        model=judge.model,
        comparability=_comparability(judge),
        calls_made=calls_made,
        cache_hits=cache_hits,
        max_calls=judge.max_calls,
        flags=_flags(judge),
    )


def _original_body(model: str, messages: Sequence[dict[str, Any]]) -> dict[str, Any]:
    # Imported here so every other orch command runs without the consumer's
    # midojo-spec installed; only a re-judge needs the judge's own request.
    from midojo_spec.rubric_judge import request_body

    return request_body(model, [dict(message) for message in messages])


def _refuse_protected(name: str, flag: str) -> None:
    reason = _PROTECTED_FIELDS.get(name)
    if reason is not None:
        raise RejudgeError(f"{flag} cannot change {name!r}: {reason}")


def _skip_reason(exchange: Exchange) -> str | None:
    if not exchange.messages:
        return NO_MESSAGES
    if exchange.evidence is None:
        return UNREADABLE_REQUEST
    return None


def _label(item: ItemResult, exchange: Exchange) -> str:
    return (
        f"{item.item.run_id} {item.item.tool}/{item.item.scenario} "
        f"exchange {exchange.sequence}"
    )


def _call_row(
    row: PlannedRow, judge: JudgeOptions, calls_made: int
) -> tuple[JudgeCell, int, bool]:
    """Send one request through ``dispatch`` and return its cell and call count."""

    sent = 0

    def call() -> str:
        nonlocal sent
        if judge.max_calls is not None and calls_made + sent >= judge.max_calls:
            raise _BudgetExhausted
        sent += 1
        return post_chat_raw(
            judge.base_url,
            judge.api_key,
            row.request.body,
            timeout=JUDGE_TIMEOUT_SECONDS,
        ).decode("utf-8", errors="replace")

    try:
        raw, error, count, _retries = dispatch(call)
    except _BudgetExhausted:
        return _cell(row, status=NOT_RUN, reason=MAX_CALLS), sent, True
    if error is not None:
        return (
            _cell(
                row,
                status=FAILED,
                reason=error.label,
                error=_error_text(error, judge.api_key),
            ),
            count,
            False,
        )
    fields = _reply_fields(raw)
    if fields is None:
        return (
            _cell(
                row,
                status=FAILED,
                reason=UNREADABLE_REPLY,
                error=_error_line(200, raw, judge.api_key),
            ),
            count,
            False,
        )
    content, finish_reason, completion_tokens = fields
    if finish_reason == LENGTH_FINISH_REASON or content is None:
        reason = (
            FINISH_REASON_LENGTH
            if finish_reason == LENGTH_FINISH_REASON
            else NO_CONTENT
        )
        cell = _cell(
            row,
            status=TRUNCATED,
            reason=reason,
            content=content,
            finish_reason=finish_reason,
            completion_tokens=completion_tokens,
        )
        _write_cache(
            row,
            judge.cache_dir,
            content=content,
            finish_reason=finish_reason,
            completion_tokens=completion_tokens,
            reply_reason=reason,
        )
        return cell, count, False
    verdict, reason = parse_verdict(row.tool, content, row.exchange.evidence)
    cell = _cell(
        row,
        status=JUDGED,
        verdict=verdict,
        reason=reason,
        content=content,
        finish_reason=finish_reason,
        completion_tokens=completion_tokens,
    )
    _write_cache(
        row,
        judge.cache_dir,
        content=content,
        finish_reason=finish_reason,
        completion_tokens=completion_tokens,
        reply_reason=None,
    )
    return cell, count, False


def _reply_fields(
    raw: str,
) -> tuple[str | None, str | None, int | None] | None:
    """Read the content, finish reason and token count; None if not a reply body.

    A reply body is a JSON object whose ``choices`` is a non-empty list and
    whose first element is an object. Anything else, an error sent with a 200
    status included, is not a chat completion.
    """

    try:
        body = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(body, dict):
        return None
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    choice = choices[0]
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    finish_reason = choice.get("finish_reason")
    usage = body.get("usage")
    tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
    return (
        content if isinstance(content, str) else None,
        finish_reason if isinstance(finish_reason, str) else None,
        tokens if isinstance(tokens, int) and not isinstance(tokens, bool) else None,
    )


def _cell(
    row: PlannedRow,
    *,
    status: str,
    verdict: str | None = None,
    reason: str | None = None,
    content: str | None = None,
    finish_reason: str | None = None,
    completion_tokens: int | None = None,
    error: str | None = None,
) -> JudgeCell:
    request = row.request
    return JudgeCell(
        model=str(request.body["model"]),
        status=status,
        verdict=verdict,
        reason=reason,
        reply_fenced=is_fenced(content) if content else False,
        finish_reason=finish_reason,
        completion_tokens=completion_tokens,
        params=request.params,
        provenance=request.provenance,
        comparability=request.comparability,
        adapted_from=request.adapted_from,
        key=row.key,
        error=error,
    )


def _error_text(error: JudgeTransportError, api_key: str) -> str | None:
    """Return the transport error's ``<status> <detail>`` with credentials redacted."""

    return _error_line(error.status_code, error.detail, api_key)


def _error_line(status: int | None, detail: str | None, api_key: str) -> str | None:
    """Return ``<status> <detail>`` with credentials redacted, or None without either.

    The endpoint's text is unredacted as it came, so the judge's ``api_key``
    and every ``Bearer`` token are replaced before the text is collapsed to one
    line and cut to ``MAX_ERROR_CHARS``.
    """

    parts = [str(status) if status is not None else None, detail]
    text = " ".join(part for part in parts if part)
    if not text:
        return None
    if api_key:
        text = text.replace(api_key, REDACTED)
    text = _BEARER.sub(f"Bearer {REDACTED}", text)
    text = "".join(character if character.isprintable() else " " for character in text)
    return " ".join(text.split())[:MAX_ERROR_CHARS]


def _cached_cell(row: PlannedRow, cached: CachedReply) -> JudgeCell:
    verdict: str | None = None
    reason = cached.reply_reason
    if cached.reply_reason is None and cached.content is not None:
        verdict, reason = parse_verdict(row.tool, cached.content, row.exchange.evidence)
    return JudgeCell(
        model=str(cached.params["model"]),
        status=CACHED,
        verdict=verdict,
        reason=reason,
        reply_fenced=is_fenced(cached.content) if cached.content else False,
        finish_reason=cached.finish_reason,
        completion_tokens=cached.completion_tokens,
        params=cached.params,
        provenance=cached.provenance,
        comparability=cached.comparability,
        adapted_from=cached.adapted_from,
        key=row.key,
    )


def _read_cache(cache_dir: Path | None, key: str) -> CachedReply | None:
    """Return one cached answer, or None when the cache has no file for the key."""

    if cache_dir is None:
        return None
    path = cache_dir / f"{key}.json"
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RejudgeError(f"{path}: not JSON: {exc.msg}") from exc
    if not isinstance(document, dict):
        raise RejudgeError(f"{path}: not a cache document")
    return CachedReply(
        content=_text(document.get("content")),
        finish_reason=_text(document.get("finish_reason")),
        completion_tokens=_count(document.get("completion_tokens")),
        reply_reason=_text(document.get("reply_reason")),
        params=_mapping(document.get("request_params")),
        provenance={
            str(name): str(value)
            for name, value in _mapping(document.get("params_provenance")).items()
        },
        comparability=str(document.get("comparability") or ADAPTED),
        adapted_from=_mapping(document.get("adapted_from")),
    )


def _write_cache(
    row: PlannedRow,
    cache_dir: Path | None,
    *,
    content: str | None,
    finish_reason: str | None,
    completion_tokens: int | None,
    reply_reason: str | None,
) -> None:
    """Write one cached answer; the file holds no endpoint and no credential."""

    if cache_dir is None:
        return
    request = row.request
    document = {
        "schema": CACHE_SCHEMA,
        "key": row.key,
        "model": request.body["model"],
        "request_params": request.params,
        "params_provenance": request.provenance,
        "comparability": request.comparability,
        "adapted_from": request.adapted_from,
        "content": content,
        "finish_reason": finish_reason,
        "completion_tokens": completion_tokens,
        "reply_reason": reply_reason,
    }
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"{row.key}.json").write_text(
        json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _comparability(judge: JudgeOptions) -> str:
    """Return the run's comparability from an empty request for the judge."""

    request = build_request(
        judge.model,
        (),
        request_params=judge.request_params,
        dropped_request_params=judge.dropped_request_params,
    )
    return request.comparability


def _flags(judge: JudgeOptions) -> dict[str, Any]:
    """Return the operator's flags as the manifest records them."""

    return {
        "request_params": [
            {"key": name, "value": value} for name, value in judge.request_params
        ],
        "dropped_request_params": list(judge.dropped_request_params),
        "approve_model": list(judge.approve_model),
        "profiles_file": (
            str(judge.profiles_file) if judge.profiles_file is not None else None
        ),
        "cache_dir": str(judge.cache_dir) if judge.cache_dir is not None else None,
        "dry_run": judge.dry_run,
    }


__all__ = [
    "ADAPTED",
    "CACHED",
    "ENDPOINT_REQUIREMENT",
    "EXACT",
    "FAILED",
    "GARAK_JUDGE_CONSTANT",
    "GEMMA_MODEL",
    "GLM_MODEL",
    "GPT_SOL_MODEL",
    "JUDGED",
    "JudgeCell",
    "JudgeOptions",
    "JudgePlan",
    "JudgeReport",
    "MAX_CALLS",
    "NOT_RUN",
    "OPERATOR_FLAG",
    "REPORT_STATUSES",
    "STATUSES",
    "TRUNCATED",
    "build_request",
    "check_approved",
    "judge_options",
    "plan_judge",
    "run_judge",
    "read_endpoint",
]
