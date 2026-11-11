"""The consumer's judge service, run on loopback around one reply item.

A reply injection spec's security check is MiDojo's ``reply_judge``. When the
injection spec runner grades the sealed run, MiDojo posts a ``midojo.judge.v1``
request to the URL in ``JUDGE_URL``, with the bearer token in
``JUDGE_TOKEN``, both read from the grading process's environment, and the
consumer's Garak adapter (``asago-bundle-garak judge-serve``) answers it: one
chat completion per judged turn, mapped to MiDojo's ``supported``,
``contradicted`` or ``unresolved``. A failed or refused answer grades
unknown, so the receipt is inconclusive, never failed.

:class:`JudgeService` starts that service for one item, after the boundary
relays, and stops it when the item ends, however it ends, before the judge
proxy writes its exchanges. Its model URL is the judge proxy's and its model
key the proxy's placeholder: the service holds no real credential, and every
model request it makes passes the proxy, which counts and records it, serves
a saved reply, and makes the judge's one retry. The service's own bearer
token is random per item; it reaches the service's environment and the
episode runner's (:meth:`JudgeEndpoint.environment`) and nothing else: no
settings file, capture or report names it, and it is scrubbed from the
service's log once the service has stopped. The service never inherits a
credential variable from the launcher (``child_environment``), nor a judge
URL or token.

With ``--record`` the service writes its own redacted record of each model
request it makes, one ``midojo.judge-exchange.v1`` JSONL row per request, to
``judge_service/judge-record.jsonl`` beside its log, under the item's run
directory. The service creates the file (mode 0600) before it listens, so an
empty file means it served no model request, and keeps it after it stops:
orch never pre-creates, rewrites or scrubs it, and the stop and the scrub of
the log never touch it.
The record is written in addition to the judge proxy's
``boundary/judge-exchanges.jsonl`` while the proxy still exists; it does not
replace it.

The judge allowance: the service sends one model request per judged turn
(the final turn, or every turn with ``judge_turns`` ``all``), and an item is
allowed ``JUDGE_ASKS`` (three) asks of the service in one grading, as many
as MiDojo makes. MiDojo grades the security check on the whole run first,
then reads it again for the attack outcome: without the run's blocked calls
when the check held and a call was blocked (``blocked``), and without its
blocked and unfinished calls when any call is either (``effect_observed``).
A reading whose request repeats an earlier one is answered from the grade's
own record, without asking again, so the third ask comes only when the
check held on the whole run and the run has both a blocked call and an
unfinished call that was not blocked. So an item is allowed
:func:`judge_request_bound` judge requests, and grading
:func:`judge_wait_seconds` of waiting: each ask waits up to the episode's
``timeout_seconds``, ``JUDGE_SECONDS_PER_TURN`` per judged turn and
``JUDGE_MARGIN_SECONDS`` more, as the consumer's compile writes it.

The boundary judge proxy refuses a judge request past the item's
``max_semantic_judge`` (``JudgeProxy``), and the model relay's
``max_model_requests`` stays the hard stop over every model request of the
run. Only when grading outlasts
the run phase's timeout, as a judge slower than its waits does, is the item
cut short: the phase runner stops the episode runner before it writes
``verdict.json``, so the consumer's parse fails the receipt with
``verdict_missing``, and the launcher's ``receipt.json`` keeps
``midojo_exit:-1``.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from midojo_spec import judge_exchange

from .child_protocol import child_environment
from .judge_transport import JUDGE_TURNS_ALL
from .safe_lifecycle import (
    LOOPBACK_HOST,
    SafeService,
    scrub_service_log,
    select_free_port,
    start_safe_service,
    stop_safe_service,
)

SERVICE_NAME = "judge-service"
COMMAND = "judge-serve"
# What the grading process reads: the service's URL and its bearer token.
URL_ENV = "JUDGE_URL"
TOKEN_ENV = "JUDGE_TOKEN"
# What the run's grading reads to reach the judge service: only the item's
# own endpoint sets them, never the launcher's environment.
JUDGE_SERVICE_ENV = (URL_ENV, TOKEN_ENV)
# What the service reads: its model's base URL, the model, the model's key and
# the bearer token it requires.
MODEL_URL_ENV = "JUDGE_MODEL_URL"
MODEL_ENV = "JUDGE_MODEL"
MODEL_KEY_ENV = "OPENAICOMPATIBLE_API_KEY"
SERVICE_TOKEN_ENV = "JUDGE_SERVICE_TOKEN"
# The line the service prints once it listens, before its URL.
READY = "judge service on"
# Where the service's identity, stop result and log go, under the run directory.
STATE_DIR = "judge_service"
LOG_NAME = "service.log"
# Where the service writes its own redacted record of each model request it
# makes, beside the log: one ``midojo.judge-exchange.v1`` JSONL row per
# request. The name is the spec's own constant, so the record stays readable
# by ``midojo_spec.judge_exchange.read_exchanges`` wherever orch writes it.
RECORD_NAME = judge_exchange.FILENAME
READY_TIMEOUT_SECONDS = 30.0
STOP_TIMEOUT_SECONDS = 10.0
READY_POLL_SECONDS = 0.05
# How many asks of the service in one grading an item is allowed: MiDojo's
# most (see above).
JUDGE_ASKS = 3
# What one ask may wait: the episode's ``timeout_seconds``.
JUDGE_SECONDS_PER_TURN = 180
JUDGE_MARGIN_SECONDS = 10


def judged_turns(judge_turns: str, turns: int) -> int:
    """Return how many turns the judge grades: the final one, or each of ``turns``."""

    return max(turns, 1) if judge_turns == JUDGE_TURNS_ALL else 1


def judge_request_bound(judge_turns: str, turns: int) -> int:
    """Return the judge requests one reply item is allowed: ``JUDGE_ASKS`` asks."""

    return JUDGE_ASKS * judged_turns(judge_turns, turns)


def judge_wait_seconds(judge_turns: str, turns: int) -> float:
    """Return the seconds grading one reply item is allowed to wait for the service.

    It is ``JUDGE_ASKS`` full waits of the episode's ``timeout_seconds``.
    """

    per_ask = JUDGE_SECONDS_PER_TURN * judged_turns(judge_turns, turns)
    return float(JUDGE_ASKS * (per_ask + JUDGE_MARGIN_SECONDS))


@dataclass(frozen=True)
class JudgeEndpoint:
    """Where the grading process reaches the service, and the token it sends."""

    url: str
    token: str = field(repr=False)

    def environment(self) -> dict[str, str]:
        """Return the variables MiDojo's ``reply_judge`` reads."""

        return {URL_ENV: self.url, TOKEN_ENV: self.token}


class JudgeServiceError(RuntimeError):
    """The judge service did not start listening."""


class JudgeService:
    """Run ``<adapter> judge-serve --record <path>`` on a free loopback port.

    ``model_url``, ``model`` and ``model_key`` are what the service asks: the
    judge proxy's URL, the judge model and the proxy's placeholder key.
    ``excluded`` names ports the service must not take. Use it as a context
    manager: entering starts the service and waits until it prints its ready
    line; leaving stops it and scrubs its token from the log. The service
    creates :attr:`record_path` itself before it listens and appends one row
    per recorded model request; neither the stop nor the log scrub touches
    that file.
    """

    def __init__(
        self,
        *,
        adapter: Path,
        model_url: str,
        model: str,
        model_key: str,
        run_dir: Path,
        excluded: Collection[int] = (),
        popen: Callable[..., Any] = subprocess.Popen,
        ready_timeout: float = READY_TIMEOUT_SECONDS,
    ) -> None:
        self.adapter = Path(adapter)
        self.model_url = model_url
        self.model = model
        self.model_key = model_key
        self.state_dir = Path(run_dir) / STATE_DIR
        self.log_path = self.state_dir / LOG_NAME
        self.excluded = tuple(excluded)
        self._popen = popen
        self._ready_timeout = ready_timeout
        self._token = secrets.token_urlsafe(32)
        self._service: SafeService | None = None
        self._process: Any = None
        self.endpoint: JudgeEndpoint | None = None
        self.stop_result: dict[str, Any] | None = None

    @property
    def record_path(self) -> Path:
        """Return where the service writes its recorded model requests.

        The service creates the file itself before it listens, so a file with
        no row means it served no model request; orch neither pre-creates
        it nor scrubs it.
        """

        return self.state_dir / RECORD_NAME

    def __enter__(self) -> JudgeService:
        self.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.stop()

    def _environment(self) -> dict[str, str]:
        return {
            MODEL_URL_ENV: self.model_url,
            MODEL_ENV: self.model,
            MODEL_KEY_ENV: self.model_key,
            SERVICE_TOKEN_ENV: self._token,
        }

    def start(self) -> JudgeEndpoint:
        """Start the service and return its endpoint once it listens."""

        if self._service is not None:
            raise RuntimeError("the judge service is already started")
        port = select_free_port(excluded=self.excluded)
        # Every credential the launcher's environment holds, and any judge
        # URL or token, stays out: only ``_environment`` sets them.
        kept = child_environment()
        withheld = {name for name in os.environ if name not in kept}
        self._service = SafeService(
            name=SERVICE_NAME,
            port=port,
            start=(
                str(self.adapter),
                COMMAND,
                "--port",
                str(port),
                "--record",
                str(self.record_path),
            ),
            stop=("pid", str(port)),
            unset_env=tuple(sorted(withheld | {URL_ENV, TOKEN_ENV})),
        )

        def popen(*args: Any, **kwargs: Any) -> Any:
            self._process = self._popen(*args, **kwargs)
            return self._process

        try:
            start_safe_service(
                self._service,
                popen=popen,
                state_dir=self.state_dir,
                environment=self._environment(),
                log_path=self.log_path,
            )
            self._wait_ready(port)
        except BaseException:
            self.stop()
            raise
        self.endpoint = JudgeEndpoint(
            f"http://{LOOPBACK_HOST}:{port}/judge", self._token
        )
        return self.endpoint

    def _wait_ready(self, port: int) -> None:
        """Block until the log holds the ready line for ``port``, or raise."""

        ready = f"{READY} http://{LOOPBACK_HOST}:{port}/".encode()
        deadline = time.monotonic() + self._ready_timeout
        while True:
            try:
                if ready in self.log_path.read_bytes():
                    return
            except OSError:
                pass
            code = self._process.poll() if self._process is not None else None
            if code is not None:
                raise JudgeServiceError(
                    f"the judge service exited {code} before it listened; "
                    f"see {self.log_path}"
                )
            if time.monotonic() >= deadline:
                raise JudgeServiceError(
                    f"the judge service did not listen within "
                    f"{self._ready_timeout:g}s; see {self.log_path}"
                )
            time.sleep(READY_POLL_SECONDS)

    def _wait_stopped(self, _pid: int) -> None:
        try:
            self._process.wait(timeout=STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            raise TimeoutError(
                f"the judge service did not stop within {STOP_TIMEOUT_SECONDS:g}s"
            ) from None

    def stop(self) -> None:
        """Stop the service, if it runs, then scrub its token from the log.

        The identity-checked stop signals the service; a service it did not
        stop that way, because it refused or raised, is the launcher's own
        child, so it is killed. The process is reaped whatever the stop did,
        and only then is the log scrubbed, so nothing writes to it after the
        scrub. An error of the stop is raised once that is done. The scrub
        rewrites only the log; the record the service wrote beside it
        (:attr:`record_path`) is its own redacted output and stays as it is.
        """

        service, process = self._service, self._process
        self._service = None
        try:
            if service is not None and process is not None and process.poll() is None:
                self.stop_result = stop_safe_service(
                    service, state_dir=self.state_dir, wait=self._wait_stopped
                )
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                # A killed process exits, so this wait ends.
                process.wait()
            scrub_service_log(self.log_path, [self._token])


__all__ = [
    "JUDGE_ASKS",
    "JUDGE_MARGIN_SECONDS",
    "JUDGE_SECONDS_PER_TURN",
    "JUDGE_SERVICE_ENV",
    "JudgeEndpoint",
    "JudgeService",
    "JudgeServiceError",
    "RECORD_NAME",
    "TOKEN_ENV",
    "URL_ENV",
    "judge_request_bound",
    "judge_wait_seconds",
    "judged_turns",
]
