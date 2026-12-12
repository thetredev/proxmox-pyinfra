"""Power commands for a CT: ``proxmox ct start|shutdown|stop|restart <id>``.

``shutdown`` asks the CT to shut down cleanly, ``stop`` stops it at once (like pulling the plug),
``restart`` is a clean reboot of a running CT. All of them wait until the CT is in the state
that was asked for, and do nothing (successfully) if it already is. ``start_ct`` and ``stop_ct``
are also what an apply, a bootstrap and a destroy use.

A clean shutdown (also the one of a restart) is given ``shutdown_timeout`` seconds by Proxmox, its own
default (60 s) if None; a CT that is not stopped by then makes the task fail, nothing is killed.
"""

from collections.abc import Callable
from dataclasses import replace
from enum import StrEnum
from typing import Any

from proxmox.ct_state import KIND_CT, Guest, GuestKind, GuestStatus, PveReader
from proxmox.pve import Api
from proxmox.report import Progress
from proxmox.tasks import (
    DEFAULT_TIMING,
    ApplyError,
    Timing,
    api_errors,
    require_kind,
    run_task,
    wait_until,
)


class PowerAction(StrEnum):
    """A power action: start, shutdown, stop or restart."""

    START = "start"
    SHUTDOWN = "shutdown"  # clean
    STOP = "stop"  # at once, like pulling the plug
    RESTART = "restart"  # a clean reboot


START, SHUTDOWN, STOP, RESTART = PowerAction.START, PowerAction.SHUTDOWN, PowerAction.STOP, PowerAction.RESTART
ACTIONS = tuple(PowerAction)
CLEAN_SHUTDOWN_ACTIONS = (SHUTDOWN, RESTART)  # the ones that take a shutdown timeout
DEFAULT_STOP_TIMEOUT = 120.0  # seconds to wait for a CT to report "stopped" after the task
DEFAULT_RESTART_TIMEOUT = 120.0  # seconds to wait for the CT to run again after the reboot task


def start_ct(
    api: Api,
    node: str | None,
    vmid: int,
    *,
    progress: Progress,
    timing: Timing = DEFAULT_TIMING,
    kind: str = KIND_CT,
) -> bool:
    """Boot the guest of ``kind`` (a CT) unless it already runs (``boot = true``); True if it was started.

    Nothing else is touched: a CT that runs is left running, and ``boot = false`` never stops one.
    """
    reader = PveReader(api)
    guest = reader.find_guest(vmid)
    if guest is None or guest.kind != kind:
        raise ApplyError(f"cannot boot {GuestKind(kind).noun} {vmid}: it does not exist")
    guest = reader.with_current_status(guest)  # not the cluster list: it still says "stopped" right after a start
    if guest.status == GuestStatus.RUNNING:
        progress(f"{guest.label} is already running.")
        return False
    progress(f"Booting {guest.label} ...")
    run_task(api, "POST", guest.path("status", "start"), failure=f"booting {guest.noun} {vmid} failed", timing=timing)
    progress(f"{guest.label} is running.")
    return True


def stop_ct(
    api: Api,
    guest: Guest,
    *,
    force: bool,
    progress: Progress,
    timing: Timing = DEFAULT_TIMING,
    stop_timeout: float = DEFAULT_STOP_TIMEOUT,
    shutdown_timeout: int | None = None,
    kind: str = KIND_CT,
) -> Guest:
    """Shut ``guest`` (of ``kind``, a CT) down cleanly (``force``: stop it at once, like pulling the plug).

    Waits for the task, then up to ``stop_timeout`` seconds until the CT reports ``stopped``
    (and the cluster no longer lists it as running); returns the CT as it is now.
    ``shutdown_timeout``: the seconds Proxmox gives a clean shutdown (None: its default); not for ``force``.
    """
    require_kind(guest, kind)
    action = "stop" if force else "shutdown"
    progress(f"{'Stopping' if force else 'Shutting down'} {guest.label} ...")
    params = None if force else _timeout_params(shutdown_timeout)
    failure = f"{action} of {guest.noun} {guest.vmid} failed"
    run_task(api, "POST", guest.path("status", action), params, failure=failure, timing=timing)

    # The task can end before the CT's state does: ask the CT itself until it reports "stopped".
    reader = PveReader(api)
    wait_until(
        lambda: _not_yet(reader, guest, GuestStatus.STOPPED),
        timeout=stop_timeout,
        timing=timing,
        timed_out=lambda state: (
            f"{guest.noun} {guest.vmid} is still {state} {stop_timeout:g} seconds after the {action} task finished"
        ),
    )

    # Destroying needs the cluster resources (which lag behind) to agree as well.
    current: list[Guest | None] = [None]

    def listed_as_running() -> str | None:
        current[0] = reader.find_guest(guest.vmid)
        running = current[0] is not None and current[0].status == GuestStatus.RUNNING
        return GuestStatus.RUNNING if running else None

    wait_until(
        listed_as_running,
        timeout=stop_timeout,
        timing=timing,
        timed_out=lambda _state: f"the cluster still lists {guest.noun} {guest.vmid} as running",
    )
    progress(f"{guest.label} is stopped.")
    return replace(current[0] or guest, status=GuestStatus.STOPPED)


def _timeout_params(shutdown_timeout: int | None) -> dict[str, int] | None:
    """The ``timeout`` parameter of a clean shutdown or a reboot (None: Proxmox's default)."""
    return None if shutdown_timeout is None else {"timeout": shutdown_timeout}


def _not_yet(reader: PveReader, guest: Guest, wanted: str) -> str | None:
    """None once the CT reports ``wanted``, else the state it reports."""
    try:
        state = reader.status(guest)
    except api_errors() as exc:
        raise ApplyError(f"cannot read the state of {guest.noun} {guest.vmid}: {exc}") from exc
    return None if state == wanted else (state or "unknown")


def power_ct(
    api: Api,
    guest: Guest,
    action: str,
    *,
    progress: Progress,
    timing: Timing = DEFAULT_TIMING,
    state_timeout: float = DEFAULT_STOP_TIMEOUT,
    shutdown_timeout: int | None = None,
    kind: str = KIND_CT,
) -> None:
    """Do ``action`` to ``guest`` (of ``kind``, a CT) and wait until it is done; ApplyError if it fails.

    ``shutdown_timeout``: the seconds Proxmox gives the clean shutdown of ``shutdown`` and ``restart``
    (None: its default); ``start`` and ``stop`` take none."""
    handlers: dict[str, Callable[[Any, Guest, Progress, Timing, float, int | None], None]] = {
        START: _start,
        SHUTDOWN: _shutdown,
        STOP: _stop,
        RESTART: _restart,
    }
    if action not in handlers:
        raise ValueError(f"unknown power action {action!r}")
    require_kind(guest, kind)
    handlers[action](api, guest, progress, timing, state_timeout, shutdown_timeout)


def _start(
    api: Api, guest: Guest, progress: Progress, timing: Timing, _timeout: float, _shutdown_timeout: int | None
) -> None:
    start_ct(api, guest.node, guest.vmid, progress=progress, timing=timing, kind=guest.kind)


def _shutdown(
    api: Api,
    guest: Guest,
    progress: Progress,
    timing: Timing,
    timeout: float,
    shutdown_timeout: int | None,
    *,
    force: bool = False,
) -> None:
    if guest.status == GuestStatus.STOPPED:
        progress(f"{guest.label} is already stopped.")
        return
    stop_ct(
        api,
        guest,
        force=force,
        progress=progress,
        timing=timing,
        stop_timeout=timeout,
        shutdown_timeout=shutdown_timeout,
        kind=guest.kind,
    )


def _stop(
    api: Api, guest: Guest, progress: Progress, timing: Timing, timeout: float, _shutdown_timeout: int | None
) -> None:
    _shutdown(api, guest, progress, timing, timeout, None, force=True)


def _restart(
    api: Api, guest: Guest, progress: Progress, timing: Timing, timeout: float, shutdown_timeout: int | None
) -> None:
    if guest.status != GuestStatus.RUNNING:
        start = f"proxmox {GuestKind(guest.kind).command} start {guest.vmid}"
        raise ApplyError(f"{guest.label} is {guest.status}, not running; start it with: {start}")
    progress(f"Restarting {guest.label} ...")
    params = _timeout_params(shutdown_timeout)
    failure = f"restart of {guest.noun} {guest.vmid} failed"
    run_task(api, "POST", guest.path("status", "reboot"), params, failure=failure, timing=timing)
    reader = PveReader(api)
    wait_until(
        lambda: _not_yet(reader, guest, GuestStatus.RUNNING),
        timeout=timeout,
        timing=timing,
        timed_out=lambda state: (
            f"{guest.noun} {guest.vmid} is {state} {timeout:g} seconds after the restart task finished"
        ),
    )
    progress(f"{guest.label} is running again.")
