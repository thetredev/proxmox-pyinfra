"""Calls that change the node, and waiting for what they start: Proxmox tasks and CT states.

A call that starts a Proxmox task (creating a CT, starting it, resizing a disk, ...) returns the
task's ID (a ``UPID:`` string); ``run_task`` waits for it. ``wait_until`` waits for anything else
that takes a moment to settle (a CT that reports ``stopped`` after its shutdown task).

Every wait takes a ``Timing``: the clock and the pause are injectable, so tests never sleep.
"""

import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

lazy import requests
lazy from proxmoxer import ResourceException

from proxmox.ct_state import Guest, GuestKind
from proxmox.pve import Api
from proxmox.report import sanitize

log = logging.getLogger(__name__)

DEFAULT_TASK_TIMEOUT = 1800.0  # seconds; creating a CT from a large template can take a while
DEFAULT_POLL_INTERVAL = 2.0  # the longest pause between two looks
FIRST_POLL_INTERVAL = 0.25  # most tasks end within a second: look early, then less often


def real_sleep(seconds: float) -> None:
    """``time.sleep``, looked up when called (the test suite replaces it so no test sleeps)."""
    time.sleep(seconds)


def api_errors() -> tuple[type[Exception], ...]:
    """What a failed API call raises. A function, not a tuple, so that proxmoxer and requests are
    only imported once an error is matched (an ``except`` clause evaluates it only then)."""
    return (ResourceException, requests.RequestException)


class ApplyError(Exception):
    """A change on the node failed, or did not finish in time."""


@dataclass(frozen=True, slots=True)
class Timing:
    """How long to wait and how: the clock and the pause are injectable (tests never sleep)."""

    task_timeout: float = DEFAULT_TASK_TIMEOUT
    poll_interval: float = DEFAULT_POLL_INTERVAL
    sleep: Callable[[float], None] = real_sleep
    monotonic: Callable[[], float] = time.monotonic

    def intervals(self) -> Iterator[float]:
        """The pauses between looks: short at first, doubling up to ``poll_interval``."""
        interval = min(FIRST_POLL_INTERVAL, self.poll_interval)
        while True:
            yield interval
            interval = min(interval * 2, self.poll_interval)


DEFAULT_TIMING = Timing()


def is_upid(result: Any) -> bool:
    """Whether an API call answered with the ID of a task it started."""
    return isinstance(result, str) and result.startswith("UPID:")


def require_kind(guest: Guest, kind: str) -> None:
    """A command acts on guests of one kind (``ct ...`` on CTs); the API lists both kinds under one ID space."""
    if guest.kind != kind:
        what = GuestKind(guest.kind).description
        raise ApplyError(f"ID {guest.vmid} is {what} ({guest.name}), not a {GuestKind(kind).noun}")


def run_task(
    api: Api,
    method: str,
    path: str,
    params: dict[str, Any] | None = None,
    *,
    failure: str = "",
    timing: Timing = DEFAULT_TIMING,
) -> Any:
    """Call ``method path`` and, if that starts a task, wait until it has finished.

    API errors become an ApplyError that starts with ``failure`` (``"booting CT 100 failed"``),
    if given.
    """
    try:
        result = getattr(api(path), method.lower())(**(params or {}))
    except api_errors() as exc:
        raise ApplyError(f"{failure}: {exc}" if failure else str(exc)) from exc
    if is_upid(result):
        wait_for_task(api, result, timing)
    return result


def wait_until(
    look: Callable[[], str | None],
    *,
    timeout: float,
    timing: Timing = DEFAULT_TIMING,
    timed_out: Callable[[str], str],
) -> None:
    """Call ``look`` until it returns None (done), for at most ``timeout`` seconds.

    ``look`` returns None when the wait is over, else what it saw (``"running"``); after the
    timeout the ApplyError says ``timed_out(<what look saw last>)``.
    """
    deadline = timing.monotonic() + timeout
    intervals = timing.intervals()
    while (seen := look()) is not None:
        if timing.monotonic() >= deadline:
            raise ApplyError(timed_out(seen))
        timing.sleep(next(intervals))


def wait_for_task(api: Api, upid: str, timing: Timing = DEFAULT_TIMING) -> None:
    """Wait for the task ``upid`` to end; ApplyError if it failed or took too long."""
    node = upid.split(":")[1]
    started = timing.monotonic()

    def look() -> str | None:
        try:
            status = api(f"nodes/{node}/tasks/{upid}/status").get() or {}
        except api_errors() as exc:
            raise ApplyError(f"cannot read the state of task {upid}: {exc}") from exc
        if status.get("status") != "stopped":
            return "running"
        exitstatus = str(status.get("exitstatus", ""))
        if exitstatus == "OK" or exitstatus.startswith("WARNINGS"):
            return None
        raise ApplyError(f"task failed ({exitstatus}){_task_log_tail(api, node, upid)}")

    wait_until(
        look,
        timeout=timing.task_timeout,
        timing=timing,
        timed_out=lambda _seen: f"task {upid} did not finish within {timing.task_timeout:g} seconds",
    )
    log.debug("task %s finished (%.2f s)", upid, timing.monotonic() - started)


def _task_log_tail(api: Api, node: str, upid: str) -> str:
    try:
        lines = api(f"nodes/{node}/tasks/{upid}/log").get(limit=20) or []
    except api_errors() as exc:
        return f" (the task log is not available: {exc})"
    text = "\n".join(f"    {sanitize(str(line.get('t', '')))}" for line in lines[-10:])
    return f"; last log lines:\n{text}" if text else ""
