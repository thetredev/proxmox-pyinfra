"""What planning a CT needs that planning a VM does not: its requirements, SSH, and the warnings.

``plan`` is generic; it asks the ``GuestType`` of the kind (see ``guest_types``) for these. Each function
returns plain texts (a problem is the text of a ``PlanError``), so this module imports nothing from ``plan``.
"""

from collections.abc import Mapping
from typing import Any

from proxmox.ct_model import CREATE_ONLY_KEYS, manages_lxc
from proxmox.ct_params import removed_volumes
from proxmox.plan_model import OP_ADD, Change

DEVICES_NEED_SSH = (
    "the configuration sets devices, which only root@pam may set through the API (an API token "
    "never may), so they are written over SSH: set PROXMOX_SSH_PUBKEY to the path of your "
    "public SSH key (see configs/ct.hcl)"
)
LXC_NEEDS_SSH = (
    "the configuration sets raw LXC options, which are written over SSH: set "
    "PROXMOX_SSH_PUBKEY to the path of your public SSH key (see configs/ct.hcl)"
)


def has_volume(body: Mapping[str, Any]) -> bool:
    """A rootfs or mount point that says where its volume comes from (new or existing)."""
    return "volume" in body or ("storage" in body and "size" in body)


def create_problems(desired: Mapping[str, Any], has_shell: bool) -> list[str]:
    """Why a new CT cannot be planned from ``desired`` (what it lacks, what needs an SSH login)."""
    problems = []
    missing = [key for key in ("hostname", "rootfs") if key not in desired]
    if "rootfs" in desired and not has_volume(desired["rootfs"]):
        missing.append("rootfs.storage and rootfs.size (or rootfs.volume)")
    missing += [
        f"mount_point[{path}].storage and size (or volume)"
        for path, body in desired.get("mount_points", {}).items()
        if not has_volume(body)
    ]
    if missing:
        problems.append(f"the CT does not exist yet, so the configuration must set: {', '.join(missing)}")
    if not has_shell and desired.get("devices"):
        problems.append(DEVICES_NEED_SSH)
    if not has_shell and any(rules for body in desired.get("lxc", {}).values() for rules in body.values()):
        problems.append(LXC_NEEDS_SSH)
    return problems


def update_problems(wanted: Mapping[str, Any], changes: list[Change], has_shell: bool) -> list[str]:
    """Why an existing CT cannot be planned: a new mount point without a volume, devices without an SSH login."""
    problems = []
    missing = [
        f"mount_point[{path}].storage and size (or volume)"
        for change in changes
        if change.op == OP_ADD and change.path.startswith("mount_point[") and change.path.endswith("]")
        for path in [change.path[len("mount_point[") : -1]]
        if not has_volume(wanted["mount_points"][path])
    ]
    if missing:
        problems.append(f"a new mount point needs a volume; the configuration must set: {', '.join(missing)}")
    if not has_shell and any(change.path.startswith("device[") for change in changes):
        problems.append(DEVICES_NEED_SSH)
    return problems


def needs_ssh(desired: Mapping[str, Any], changes: list[Change]) -> bool:
    """Whether the plan reads or writes the CT's config file over SSH (raw LXC options, devices)."""
    return manages_lxc(desired) or any(change.path.startswith(("device[", "lxc.")) for change in changes)


def update_warnings(desired: Mapping[str, Any], changes: list[Change], destroy_volumes: bool) -> list[str]:
    """Create-only options in the configuration are ignored for a CT that exists; what happens to a removed disk."""
    warnings = []
    if "ostemplate" in desired:
        warnings.append("ostemplate is ignored: the CT already has a root filesystem")
    ignored = [key for key in CREATE_ONLY_KEYS if key in desired and key not in ("ostemplate", "vmid", "node")]
    if ignored:
        warnings.append(f"only used when a CT is created, so ignored: {', '.join(ignored)}")
    for label, volume in removed_volumes(changes).items():
        if destroy_volumes:
            warnings.append(f"mount_point[{label}]: the disk {volume} will be DESTROYED, its data is gone")
        else:
            warnings.append(
                f"mount_point[{label}]: the disk {volume} stays as an unused disk of the CT "
                f"(--destroy-removed-disks destroys it)"
            )
    return warnings
