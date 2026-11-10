"""MiDojo's remote interceptor service, run on loopback around one opted-in item.

MiDojo's evaluation handle either serves the interceptor in the process that
drives an injection spec (host interception, the default) or dials a service
that serves it (``interception=RemoteInterception(url, credential)``). This
module runs that service for one item: ``midojo-intercept-serve`` from
MiDojo's own runtime interpreter, on a port drawn from the run's free-port
range, started after the boundary relays and stopped before the item's
records are written, however the item ends.

The service's bind credential is random per item and reaches only its own
environment and the item's tool run (:meth:`InterceptorEndpoint.environment`):
the launcher never writes it to a settings file, a capture or a report, and
:func:`~asago_orch.qualification.safe_lifecycle.scrub_service_log` replaces it
in the service's log once the service has stopped. The service never inherits
a credential variable from the launcher (``child_environment``), nor an
ambient ``MIDOJO_INTERCEPTOR_URL``/``MIDOJO_INTERCEPTOR_CREDENTIAL`` pair: a
pair in the operator's shell must never select a service for a run that did
not ask for one.

The ready line is the interface: the service prints
``midojo-intercept-serve listening on <url>`` once it listens, and the URL it
names (its binding endpoint) is what the drivers dial.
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

from .child_protocol import child_environment
from .safe_lifecycle import (
    SafeService,
    scrub_service_log,
    select_free_port,
    start_safe_service,
    stop_safe_service,
)

SERVICE_NAME = "midojo-interceptor"
# The console script orchid runs, beside MiDojo's interpreter.
COMMAND = "midojo-intercept-serve"
# The line the service prints once it listens, before its binding URL.
READY = "midojo-intercept-serve listening on"
# What a driver reads: the service's binding URL and its bind credential.
URL_ENV = "MIDOJO_INTERCEPTOR_URL"
CREDENTIAL_ENV = "MIDOJO_INTERCEPTOR_CREDENTIAL"
# What the runner reads to reach MiDojo's interceptor service: only a remote
# item's own endpoint sets them, and an in-process item's run drops any
# inherited pair, so an ambient export never switches a run to remote.
INTERCEPTOR_SERVICE_ENV = (URL_ENV, CREDENTIAL_ENV)
# Where the service's identity, stop result and log go, under the run directory.
STATE_DIR = "interceptor_service"
LOG_NAME = "service.log"
READY_TIMEOUT_SECONDS = 30.0
STOP_TIMEOUT_SECONDS = 10.0
READY_POLL_SECONDS = 0.05


@dataclass(frozen=True)
class InterceptorEndpoint:
    """Where a driver reaches the interceptor service, and the credential it sends."""

    url: str
    credential: str = field(repr=False)

    def environment(self) -> dict[str, str]:
        """Return the variables MiDojo's remote interception reads."""

        return {URL_ENV: self.url, CREDENTIAL_ENV: self.credential}


class InterceptorServiceError(RuntimeError):
    """The interceptor service did not start listening."""


class InterceptorService:
    """Run ``midojo-intercept-serve`` on a free loopback port, as a ``SafeService``.

    ``executable`` is the console script in MiDojo's runtime environment.
    ``excluded`` names ports the service must not take. Use it as a context
    manager: entering starts the service and waits until it prints its ready
    line; leaving stops it and scrubs its credential from the log.
    """

    def __init__(
        self,
        *,
        executable: Path,
        run_dir: Path,
        excluded: Collection[int] = (),
        popen: Callable[..., Any] = subprocess.Popen,
        ready_timeout: float = READY_TIMEOUT_SECONDS,
    ) -> None:
        self.executable = Path(executable)
        self.state_dir = Path(run_dir) / STATE_DIR
        self.log_path = self.state_dir / LOG_NAME
        self.excluded = tuple(excluded)
        self._popen = popen
        self._ready_timeout = ready_timeout
        self._credential = secrets.token_urlsafe(32)
        self._service: SafeService | None = None
        self._process: Any = None
        self.endpoint: InterceptorEndpoint | None = None
        self.stop_result: dict[str, Any] | None = None

    def __enter__(self) -> InterceptorService:
        self.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.stop()

    def _environment(self) -> dict[str, str]:
        return {CREDENTIAL_ENV: self._credential}

    def start(self) -> InterceptorEndpoint:
        """Start the service and return its endpoint once it listens."""

        if self._service is not None:
            raise RuntimeError("the interceptor service is already started")
        port = select_free_port(excluded=self.excluded)
        # Every credential the launcher's environment holds, and any
        # interceptor pair, stays out: only ``_environment`` sets the bind
        # credential.
        kept = child_environment()
        withheld = {name for name in os.environ if name not in kept}
        self._service = SafeService(
            name=SERVICE_NAME,
            port=port,
            start=(str(self.executable), "--host", "127.0.0.1", "--port", str(port)),
            stop=("pid", str(port)),
            healthcheck=("port", str(port)),
            unset_env=tuple(sorted(withheld | {URL_ENV, CREDENTIAL_ENV})),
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
            url = self._wait_ready()
        except BaseException:
            self.stop()
            raise
        self.endpoint = InterceptorEndpoint(url, self._credential)
        return self.endpoint

    def _wait_ready(self) -> str:
        """Block until the log holds the ready line, and return the URL it names."""

        prefix = READY.encode()
        deadline = time.monotonic() + self._ready_timeout
        while True:
            try:
                for line in self.log_path.read_bytes().splitlines():
                    if line.startswith(prefix):
                        url = line[len(prefix) :].strip().decode("utf-8", "replace")
                        if url:
                            return url
            except OSError:
                pass
            code = self._process.poll() if self._process is not None else None
            if code is not None:
                raise InterceptorServiceError(
                    f"the interceptor service exited {code} before it listened; "
                    f"see {self.log_path}"
                )
            if time.monotonic() >= deadline:
                raise InterceptorServiceError(
                    f"the interceptor service did not listen within "
                    f"{self._ready_timeout:g}s; see {self.log_path}"
                )
            time.sleep(READY_POLL_SECONDS)

    def _wait_stopped(self, _pid: int) -> None:
        try:
            self._process.wait(timeout=STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            raise TimeoutError(
                f"the interceptor service did not stop within {STOP_TIMEOUT_SECONDS:g}s"
            ) from None

    def stop(self) -> None:
        """Stop the service, if it runs, then scrub its credential from the log.

        The identity-checked stop signals the service; a service it did not
        stop that way, because it refused or raised, is the launcher's own
        child, so it is killed. The process is reaped whatever the stop did,
        and only then is the log scrubbed, so nothing writes to it after the
        scrub. An error of the stop is raised once that is done.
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
            scrub_service_log(self.log_path, [self._credential])


__all__ = [
    "COMMAND",
    "CREDENTIAL_ENV",
    "INTERCEPTOR_SERVICE_ENV",
    "InterceptorEndpoint",
    "InterceptorService",
    "InterceptorServiceError",
    "LOG_NAME",
    "READY",
    "STATE_DIR",
    "URL_ENV",
]
