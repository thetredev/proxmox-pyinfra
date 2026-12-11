"""Checks of the configured VM options against the node: does the storage exist, the bridge, the image, ...

The counterpart of ``ct_checks`` (whose ``Probe`` and generic checks it uses). Every check yields a ``Check``
that is ``ok``, ``failed`` or ``unchecked``; unchecked is reported, never silently treated as fine.
"""

from collections.abc import Mapping
from typing import Any

from proxmox.ct_checks import (
    Probe,
    bridge_changes,
    check_bridge,
    check_firewall_references,
    check_pool,
    failed,
    guarded,
    missing_storage,
    new_items,
    ok,
)
from proxmox.model_common import touched_options
from proxmox.plan_model import CHECK_OK, Change, Check, Op, parse_change_path

_SPECIAL_DISKS = ("efi_disk", "tpm")


def run_checks(
    desired: Mapping[str, Any],
    current: Mapping[str, Any],
    changes: list[Change],
    probe: Probe,
    *,
    create: bool,
) -> list[Check]:
    """Check everything the plan is going to apply (everything, for a new VM)."""
    scope = touched_options(changes)
    checks: list[Check] = []

    if create:
        if "pool" in desired:
            checks.extend(guarded("pool", lambda: check_pool(desired["pool"], probe)))
    else:
        checks.extend(_check_immutable(changes, current))

    for label in new_items(changes, "disk", desired.get("disks", {}), create):
        checks.extend(_check_disk(label, desired["disks"][label], probe))
    for name in _SPECIAL_DISKS:
        if name in scope and not current.get(name):
            checks.extend(_check_special_disk(name, desired[name], probe))
    for label in bridge_changes(changes, desired.get("networks", {}), create):
        checks.extend(check_bridge(label, desired["networks"][label]["bridge"], probe))
    if "firewall" in scope:
        checks.extend(check_firewall_references(desired, current, probe, "VM"))
    return checks


def _storage_allows(subject: str, storage: str, content: str, probe: Probe) -> list[Check]:
    """``storage`` exists and holds ``content`` ("images": VM disks, "import": disk images to import)."""
    entry = probe.storages().get(storage)
    if entry is None:
        return [failed(subject, missing_storage(storage))]
    if content not in str(entry.get("content", "")).split(","):
        return [failed(subject, f"storage {storage!r} does not allow content of type {content!r}")]
    return [ok(subject, f"storage {storage!r} allows content of type {content!r}")]


def _check_volume(subject: str, volume: str, content: str | None, probe: Probe) -> list[Check]:
    storage = volume.partition(":")[0]
    if storage not in probe.storages():
        return [failed(subject, missing_storage(storage))]
    if volume not in probe.volumes(storage, content):
        return [failed(subject, f"volume {volume} does not exist")]
    return [ok(subject, f"volume {volume} exists")]


def _check_disk(label: str, body: Mapping[str, Any], probe: Probe) -> list[Check]:
    """A disk that is added: its storage must take VM disks, an existing volume must exist, an image to import too."""
    subject = f"disk[{label}]"

    def lookup() -> list[Check]:
        if "volume" in body:
            return _check_volume(f"{subject}.volume", body["volume"], None, probe)
        checks = _storage_allows(f"{subject}.storage", body["storage"], "images", probe)
        if "import_from" in body:
            image = body["import_from"]
            storage = image.partition(":")[0]
            checks += _storage_allows(f"{subject}.import_from", storage, "import", probe)
            if checks[-1].status == CHECK_OK:
                checks += _check_volume(f"{subject}.import_from", image, "import", probe)
        return checks

    return guarded(subject, lookup)


def _check_special_disk(name: str, body: Mapping[str, Any], probe: Probe) -> list[Check]:
    """The ``efi_disk`` or ``tpm`` that is added: a storage that takes VM disks, or the existing volume."""

    def lookup() -> list[Check]:
        if "volume" in body:
            return _check_volume(f"{name}.volume", body["volume"], None, probe)
        return _storage_allows(f"{name}.storage", body["storage"], "images", probe)

    return guarded(name, lookup)


def _check_immutable(changes: list[Change], current: Mapping[str, Any]) -> list[Check]:
    """What cannot be changed on an existing VM, and what can only grow."""
    checks: list[Check] = []
    for change in changes:
        block = change.path.partition(".")[0]
        if block in _SPECIAL_DISKS and current.get(block):
            checks.append(failed(change.path, "cannot be changed after the disk was created"))
            continue
        item = parse_change_path(change.path)
        if item is None or item.name != "disk":
            continue
        match (item.key, change.op, change.note):
            case ("storage" | "volume", Op.CHANGE, _):
                detail = "moving or replacing a volume is not part of this plan (use qm disk move)"
                checks.append(failed(change.path, detail))
            case ("size", _, "shrink"):
                checks.append(failed(change.path, f"cannot shrink {change.before} to {change.after}"))
            case ("size", _, _):
                checks.append(ok(change.path, f"grows from {change.before} to {change.after}"))
    return checks
