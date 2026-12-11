"""What planning a VM needs: what a new VM has to set, and the warnings (see ``ct_planning`` for the CT's)."""

from collections.abc import Mapping
from typing import Any

from proxmox.plan_model import OP_ADD, OP_REMOVE, Change, parse_change_path
from proxmox.vm_model import CREATE_ONLY_KEYS

_SPECIAL_DISKS = ("efi_disk", "tpm")


def _disk_has_source(body: Mapping[str, Any]) -> bool:
    """A disk that says where it comes from: an existing volume, a new one (``storage`` and ``size``) or an image."""
    return "volume" in body or ("storage" in body and ("size" in body or "import_from" in body))


def _special_has_source(body: Mapping[str, Any]) -> bool:
    return "volume" in body or "storage" in body


def _unsourced(labels: list[str], special: list[str]) -> list[str]:
    """What a new disk (by slot) and a new EFI disk or TPM (by name) still has to say."""
    missing = [f"disk[{label}].storage and size (or import_from, or volume)" for label in labels]
    return missing + [f"{name}.storage (or volume)" for name in special]


def create_problems(desired: Mapping[str, Any], has_shell: bool) -> list[str]:
    """Why a new VM cannot be planned from ``desired``: what it lacks. A VM needs no SSH login."""
    missing = [] if "name" in desired else ["name"]
    missing += _unsourced(
        [label for label, body in desired.get("disks", {}).items() if not _disk_has_source(body)],
        [name for name in _SPECIAL_DISKS if name in desired and not _special_has_source(desired[name])],
    )
    if missing:
        return [f"the VM does not exist yet, so the configuration must set: {', '.join(missing)}"]
    return []


def update_problems(wanted: Mapping[str, Any], changes: list[Change], has_shell: bool) -> list[str]:
    """Why an existing VM cannot be planned: a new disk, EFI disk or TPM that does not say where it comes from."""
    labels = []
    for change in changes:
        item = parse_change_path(change.path)
        is_new_disk = item is not None and item.name == "disk" and item.key is None and change.op == OP_ADD
        if item is not None and is_new_disk and not _disk_has_source(wanted["disks"][item.label]):
            labels.append(item.label)
    special = [
        name
        for name in _SPECIAL_DISKS
        if any(change.path.startswith(f"{name}.") and change.op == OP_ADD for change in changes)
        and not _special_has_source(wanted[name])
    ]
    missing = _unsourced(labels, special)
    if missing:
        return [f"a new disk needs a source; the configuration must set: {', '.join(missing)}"]
    return []


def needs_ssh(desired: Mapping[str, Any], changes: list[Change]) -> bool:
    """A VM is planned and applied through the API alone."""
    return False


def update_warnings(desired: Mapping[str, Any], changes: list[Change], destroy_volumes: bool) -> list[str]:
    """Create-only options are ignored for a VM that exists; a removed disk is detached, not destroyed."""
    warnings = []
    ignored = [key for key in CREATE_ONLY_KEYS if key in desired and key not in ("vmid", "node")]
    if ignored:
        warnings.append(f"only used when a VM is created, so ignored: {', '.join(ignored)}")
    for change in changes:
        item = parse_change_path(change.path)
        if item is not None and item.name == "disk" and item.key is None and change.op == OP_REMOVE:
            volume = (change.before or {}).get("volume", "?")
            warnings.append(
                f"disk[{item.label}]: the disk {volume} is detached and stays as an unused disk of the VM "
                f"(destroy it on the node if its data is not needed)"
            )
    return warnings
