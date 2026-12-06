"""Destroying a CT (``proxmox ct destroy``).

Like the Proxmox web UI's "Destroy" dialog: the CT's disks that its config references are always
destroyed. ``prune`` additionally purges the CT from job configurations (backup, replication, HA)
and destroys unreferenced disks that the CT owns.
"""

import re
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
    wait_for_task,
)
from proxmox.ct_state import Guest, PveReader

_DISK_KEY = re.compile(r"rootfs|mp[0-9]+|unused[0-9]+")


def referenced_disks(config: dict[str, Any]) -> list[tuple[str, str]]:
    """``(config key, volume)`` of every disk the CT's config references, bind mounts excluded."""
    disks = []
    for key, value in config.items():
        volume = str(value).split(",")[0]
        if _DISK_KEY.fullmatch(key) and not volume.startswith("/"):
            disks.append((key, volume))
    return disks


def destroy_params(prune: bool) -> dict[str, int]:
    """The parameters of ``DELETE nodes/<node>/lxc/<vmid>`` (names as the API has them)."""
    return {"purge": int(prune), "destroy-unreferenced-disks": int(prune)}


def destroy_ct(
    api: Any,
    guest: Guest,
    *,
    prune: bool,
    progress: Progress,
    task_timeout: float = DEFAULT_TASK_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    """Destroy ``guest`` and wait for the task. Nothing is retried; any failure is an ApplyError."""
    if guest.kind != "lxc":
        raise ApplyError(f"ID {guest.vmid} is a virtual machine ({guest.name}), not a CT")
    if guest.status == "running":
        raise ApplyError(
            f"CT {guest.vmid} - {guest.name} is running; stop it first (a running CT cannot be destroyed)"
        )

    progress(f"Destroying CT {guest.vmid} - {guest.name} on node {guest.node} ...")
    try:
        result = api(f"nodes/{guest.node}/lxc/{guest.vmid}").delete(**destroy_params(prune))
    except (ResourceException, requests.RequestException) as exc:
        raise ApplyError(f"destroying CT {guest.vmid} failed: {exc}") from exc
    if isinstance(result, str) and result.startswith("UPID:"):
        wait_for_task(api, result, task_timeout, poll_interval, sleep, monotonic)

    if any(g.vmid == guest.vmid for g in PveReader(api).guests()):
        raise ApplyError(f"CT {guest.vmid} still exists after the destroy task finished")
    progress(f"CT {guest.vmid} - {guest.name} is destroyed.")
