"""Power commands for a CT: ``proxmox ct start|shutdown|stop|restart <id>``.

``shutdown`` asks the CT to shut down cleanly, ``stop`` stops it at once (like pulling the plug),
``restart`` is a clean reboot of a running CT. All of them wait until the CT is in the state
that was asked for, and do nothing (successfully) if it already is.
"""

import time
from collections.abc import Callable
from typing import Any

import requests
from proxmoxer import ResourceException

from proxmox.apply import (
    DEFAULT_POLL_INTERVAL,
    DEFAULT_TASK_TIMEOUT,
    ApplyError,
    Progress,
    start_ct,
    wait_for_task,
)
from proxmox.ct_state import Guest
from proxmox.destroy import DEFAULT_STOP_TIMEOUT, stop_ct

START = "start"
SHUTDOWN = "shutdown"
STOP = "stop"
RESTART = "restart"
ACTIONS = (START, SHUTDOWN, STOP, RESTART)
DEFAULT_RESTART_TIMEOUT = 120.0  # seconds to wait for the CT to run again after the reboot task


def power_ct(
    api: Any,
    guest: Guest,
    action: str,
    *,
    progress: Progress,
    task_timeout: float = DEFAULT_TASK_TIMEOUT,
    state_timeout: float = DEFAULT_STOP_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    """Do ``action`` to ``guest`` (a CT) and wait until it is done; ApplyError if it fails."""
    if action not in ACTIONS:
        raise ValueError(f"unknown power action {action!r}")
    if guest.kind != "lxc":
        raise ApplyError(f"ID {guest.vmid} is a virtual machine ({guest.name}), not a CT")
    label = f"CT {guest.vmid} - {guest.name}"
    timing = {"poll_interval": poll_interval, "sleep": sleep, "monotonic": monotonic}

    if action == START:
        start_ct(api, guest.node, guest.vmid, progress=progress, task_timeout=task_timeout, **timing)
    elif action in (SHUTDOWN, STOP):
        if guest.status == "stopped":
            progress(f"{label} is already stopped.")
            return
        stop_ct(
            api, guest, force=action == STOP, progress=progress, task_timeout=task_timeout,
            stop_timeout=state_timeout, **timing,
        )
    else:
        if guest.status != "running":
            raise ApplyError(
                f"{label} is {guest.status}, not running; start it with: proxmox ct start {guest.vmid}"
            )
        progress(f"Restarting {label} ...")
        try:
            result = api(f"nodes/{guest.node}/lxc/{guest.vmid}/status/reboot").post()
        except (ResourceException, requests.RequestException) as exc:
            raise ApplyError(f"restart of CT {guest.vmid} failed: {exc}") from exc
        if isinstance(result, str) and result.startswith("UPID:"):
            wait_for_task(api, result, task_timeout, poll_interval, sleep, monotonic)
        _wait_until_running(api, guest, state_timeout, poll_interval, sleep, monotonic)
        progress(f"{label} is running again.")


def _wait_until_running(
    api: Any,
    guest: Guest,
    timeout: float,
    poll_interval: float,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> None:
    deadline = monotonic() + timeout
    while True:
        try:
            state = (api(f"nodes/{guest.node}/lxc/{guest.vmid}/status/current").get() or {}).get("status")
        except (ResourceException, requests.RequestException) as exc:
            raise ApplyError(f"cannot read the state of CT {guest.vmid}: {exc}") from exc
        if state == "running":
            return
        if monotonic() >= deadline:
            raise ApplyError(
                f"CT {guest.vmid} is {state or 'not running'} {timeout:g} seconds after the restart task finished"
            )
        sleep(poll_interval)
