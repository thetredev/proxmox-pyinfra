"""Destroying a CT or VM (``proxmox ct destroy``, ``proxmox vm destroy``).

Like the Proxmox web UI's "Destroy" dialog: the CT's disks that its config references are always
destroyed. ``prune`` additionally purges the CT from job configurations (backup, replication, HA)
and destroys unreferenced disks that the CT owns. A running CT has to be stopped first
(``proxmox.power.stop_ct``).
"""

from typing import Any

lazy from proxmoxer import ResourceException

from proxmox.ct_raw import DISK_KEY
from proxmox.ct_state import KIND_CT, KIND_VM, Guest, GuestStatus, PveReader, does_not_exist
from proxmox.pve import Api
from proxmox.report import Progress
from proxmox.tasks import DEFAULT_TIMING, ApplyError, Timing, api_errors, require_kind, run_task, wait_until
from proxmox.vm_model import DISK_KEY as VM_DISK_KEY

DEFAULT_GONE_TIMEOUT = 60.0  # seconds for a destroyed CT to disappear after the task ended


def referenced_disks(config: dict[str, Any], kind: str = KIND_CT) -> list[tuple[str, str]]:
    """``(config key, volume)`` of every disk the config of a CT (or VM) references, bind mounts excluded.

    A VM's CD-ROM drives (ISO images) and empty drives (``none``) are not disks that go with it.
    """
    pattern = VM_DISK_KEY if kind == KIND_VM else DISK_KEY
    disks = []
    for key, value in config.items():
        volume = str(value).split(",")[0]
        if pattern.fullmatch(key) and not volume.startswith("/") and volume != "none" and ":iso/" not in volume:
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
    kind: str = KIND_CT,
) -> None:
    """Destroy ``guest`` (of ``kind``, a CT), wait for the task and until it is gone; any failure is an ApplyError.

    Nothing is retried. The CT counts as gone when its node says it does not exist.
    """
    require_kind(guest, kind)
    if guest.status == GuestStatus.RUNNING:
        raise ApplyError(f"{guest.label} is running; stop it first (a running {guest.noun} cannot be destroyed)")

    progress(f"Destroying {guest.label} on node {guest.node} ...")
    failure = f"destroying {guest.noun} {guest.vmid} failed"
    run_task(api, "DELETE", guest.path(), destroy_params(prune), failure=failure, timing=timing)

    reader = PveReader(api)
    wait_until(
        lambda: _still_there(reader, guest),
        timeout=gone_timeout,
        timing=timing,
        timed_out=lambda _seen: (
            f"{guest.noun} {guest.vmid} still exists {gone_timeout:g} seconds after the destroy task finished"
        ),
    )
    progress(f"{guest.label} is destroyed.")


def _still_there(reader: PveReader, guest: Guest) -> str | None:
    """None once the node says the CT does not exist (404, or 500 "does not exist")."""
    try:
        reader.status(guest)
    except ResourceException as exc:
        if does_not_exist(exc):
            return None
        raise ApplyError(f"cannot read the state of {guest.noun} {guest.vmid}: {exc}") from exc
    except api_errors() as exc:
        raise ApplyError(f"cannot read the state of {guest.noun} {guest.vmid}: {exc}") from exc
    return "still there"
