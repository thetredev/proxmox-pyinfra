"""Destroying a CT (``proxmox ct destroy``).

Like the Proxmox web UI's "Destroy" dialog: the CT's disks that its config references are always
destroyed. ``prune`` additionally purges the CT from job configurations (backup, replication, HA)
and destroys unreferenced disks that the CT owns. A running CT has to be stopped first
(``proxmox.power.stop_ct``).
"""

from typing import Any

lazy from proxmoxer import ResourceException

from proxmox.ct_raw import DISK_KEY
from proxmox.ct_state import Guest, GuestStatus, PveReader, does_not_exist
from proxmox.pve import Api
from proxmox.report import Progress
from proxmox.tasks import DEFAULT_TIMING, ApplyError, Timing, api_errors, require_ct, run_task, wait_until

DEFAULT_GONE_TIMEOUT = 60.0  # seconds for a destroyed CT to disappear after the task ended


def referenced_disks(config: dict[str, Any]) -> list[tuple[str, str]]:
    """``(config key, volume)`` of every disk the CT's config references, bind mounts excluded."""
    disks = []
    for key, value in config.items():
        volume = str(value).split(",")[0]
        if DISK_KEY.fullmatch(key) and not volume.startswith("/"):
            disks.append((key, volume))
    return disks


def destroy_params(prune: bool) -> dict[str, int]:
    """The parameters of ``DELETE nodes/<node>/lxc/<vmid>`` (names as the API has them)."""
    return {"purge": int(prune), "destroy-unreferenced-disks": int(prune)}


def destroy_ct(
    api: Api,
    guest: Guest,
    *,
    prune: bool,
    progress: Progress,
    timing: Timing = DEFAULT_TIMING,
    gone_timeout: float = DEFAULT_GONE_TIMEOUT,
) -> None:
    """Destroy ``guest``, wait for the task and until the CT is gone; any failure is an ApplyError.

    Nothing is retried. The CT counts as gone when its node says it does not exist.
    """
    require_ct(guest)
    if guest.status == GuestStatus.RUNNING:
        raise ApplyError(f"{guest.label} is running; stop it first (a running CT cannot be destroyed)")

    progress(f"Destroying {guest.label} on node {guest.node} ...")
    path = f"nodes/{guest.node}/lxc/{guest.vmid}"
    run_task(api, "DELETE", path, destroy_params(prune), failure=f"destroying CT {guest.vmid} failed", timing=timing)

    reader = PveReader(api)
    wait_until(
        lambda: _still_there(reader, guest),
        timeout=gone_timeout,
        timing=timing,
        timed_out=lambda _seen: (
            f"CT {guest.vmid} still exists {gone_timeout:g} seconds after the destroy task finished"
        ),
    )
    progress(f"{guest.label} is destroyed.")


def _still_there(reader: PveReader, guest: Guest) -> str | None:
    """None once the node says the CT does not exist (404, or 500 "does not exist")."""
    try:
        reader.ct_status(guest)
    except ResourceException as exc:
        if does_not_exist(exc):
            return None
        raise ApplyError(f"cannot read the state of CT {guest.vmid}: {exc}") from exc
    except api_errors() as exc:
        raise ApplyError(f"cannot read the state of CT {guest.vmid}: {exc}") from exc
    return "still there"
