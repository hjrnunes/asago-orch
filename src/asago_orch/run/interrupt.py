"""Turn SIGTERM and SIGINT into a recorded stage interruption.

Stage children run in their own sessions, so a signal sent to the orch
process group does not reach them. The handlers here raise
:class:`StageInterrupted` in the main thread; each launch site then stops its
child's process group, and the runner records the stage as ``interrupted``.
"""

from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from types import FrameType

INTERRUPT_SIGNALS = (signal.SIGTERM, signal.SIGINT)
# A launcher stops the services it started before it exits, so it gets longer
# than the timeout path's grace before the group is killed.
INTERRUPT_GRACE_S = 15.0


class StageInterrupted(BaseException):
    """The orch process received a termination signal.

    It derives from ``BaseException`` so stage boundaries that catch
    ``Exception`` cannot record it as an ordinary stage failure.
    """

    def __init__(self, signum: int) -> None:
        self.signum = int(signum)
        self.signal_name = signal.Signals(self.signum).name
        super().__init__(f"interrupted by {self.signal_name}")

    @property
    def exit_code(self) -> int:
        """Return the shell convention for a signal-terminated command."""

        return 128 + self.signum


@contextmanager
def interrupt_signals() -> Iterator[None]:
    """Raise :class:`StageInterrupted` on the first SIGTERM or SIGINT.

    Later signals are ignored so cleanup that runs while the first one
    unwinds (stopping children, writing records) is not cut short.
    """

    received: list[int] = []

    def handle(signum: int, _frame: FrameType | None) -> None:
        if received:
            return
        received.append(signum)
        raise StageInterrupted(signum)

    previous = {signum: signal.getsignal(signum) for signum in INTERRUPT_SIGNALS}
    for signum in INTERRUPT_SIGNALS:
        signal.signal(signum, handle)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def terminate_process_group(
    process: subprocess.Popen[bytes],
    *,
    grace: float = 2.0,
) -> None:
    """Send SIGTERM to a child's process group, then SIGKILL after ``grace``."""

    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait()
        return
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def wait_or_stop(process: subprocess.Popen[bytes], timeout: float | None) -> int:
    """Wait for a child; stop its process group if the wait is interrupted."""

    try:
        return process.wait(timeout=timeout)
    except StageInterrupted:
        terminate_process_group(process, grace=INTERRUPT_GRACE_S)
        raise


__all__ = [
    "INTERRUPT_GRACE_S",
    "INTERRUPT_SIGNALS",
    "StageInterrupted",
    "interrupt_signals",
    "terminate_process_group",
    "wait_or_stop",
]
