"""Building a plan: compare the configuration with the live CT and decide what has to be done.

Like ``terraform plan`` this only reads; it never changes anything on the node.
"""

import copy
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

lazy from proxmoxer import ResourceException

from proxmox.ct_checks import Probe
from proxmox.ct_model import CREATE_ONLY_KEYS, manages_lxc
from proxmox.ct_params import removed_volumes
from proxmox.ct_state import CurrentCt, Guest, GuestKind, PveReader
from proxmox.guest_types import CT_TYPE, GuestType
from proxmox.plan_model import (
    ACTION_CREATE,
    ACTION_NONE,
    ACTION_UPDATE,
    CHECK_UNCHECKED,
    OP_ADD,
    Change,
    Check,
    Plan,
    state_digest,
)
from proxmox.selection import Selection, restore

Confirm = Callable[[Guest], bool]


_DEVICES_NEED_SSH = (
    "the configuration sets devices, which only root@pam may set through the API (an API token "
    "never may), so they are written over SSH: set PROXMOX_SSH_PUBKEY to the path of your "
    "public SSH key (see configs/ct.hcl)"
)


class PlanError(Exception):
    """The plan cannot be made (an ambiguous target, a missing node, an unconfirmed CT, ...)."""


def build_plan(
    config: Mapping[str, Any],
    reader: PveReader,
    *,
    config_path: str,
    config_sha256: str,
    confirm: Confirm,
    now: datetime | None = None,
    destroy_volumes: bool = False,
    vmid: int | None = None,
    guest_type: GuestType = CT_TYPE,
    select: Selection | None = None,
) -> Plan:
    """Plan what it takes to make the CT (a guest of ``guest_type``) described by ``config`` exist and match it.

    ``select`` (``--hcl``): plan only the selected parts of the configuration; the other changes are left out
    (``Plan.deselected``). Only for a CT that exists: a new CT can only be created as a whole.

    ``vmid`` names the CT explicitly and wins over the ``vmid`` and ``hostname`` of the file.

    ``destroy_volumes``: also destroy the disks of mount points that the configuration removes
    (otherwise Proxmox keeps them as unused disks of the CT).

    ``config`` is a validated config (see ``load_ct_config``). ``confirm`` is asked whether an
    existing CT with the same hostname is the one meant.
    """
    if vmid is not None:
        config = {**config, "vmid": vmid}
    return plan_desired(
        guest_type.canonicalize(config),
        reader,
        config_path=config_path,
        config_sha256=config_sha256,
        confirm=confirm,
        now=now,
        destroy_volumes=destroy_volumes,
        config=copy.deepcopy(dict(config)),
        guest_type=guest_type,
        select=select,
    )


def plan_desired(
    desired: dict[str, Any],
    reader: PveReader,
    *,
    config_path: str,
    config_sha256: str,
    confirm: Confirm,
    now: datetime | None = None,
    destroy_volumes: bool = False,
    config: dict[str, Any] | None = None,
    guest_type: GuestType = CT_TYPE,
    select: Selection | None = None,
) -> Plan:
    """Like ``build_plan`` for a configuration that is already in canonical form.

    ``config`` is the validated configuration ``desired`` was made from, kept in the plan so a
    diff file can be checked when it is loaded (see ``planfile``).

    This is what applying a diff file with ``--replan`` uses: the plan stores the canonical
    configuration, so it can be planned again against the node as it is now.
    """
    guests = reader.guests()
    target = find_target(desired, guests, confirm, kind=guest_type.kind)
    created = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    common: dict[str, Any] = {
        "kind": guest_type.kind.value,
        "hostname": desired.get("hostname") or (target.name if target else None) or "",
        "config_file": config_path,
        "config_sha256": config_sha256,
        "created": created,
        "desired": desired,
        "config": config or {},
    }

    if target is None:
        if select is not None:
            raise PlanError(
                f"the {guest_type.noun} does not exist yet, and a new {guest_type.noun} can only be created "
                f"fully: --hcl ({select}) works on an existing {guest_type.noun} only"
            )
        return _plan_create(desired, reader, guests, common, guest_type)
    return _plan_update(desired, reader, target, common, destroy_volumes, guest_type, select)


def find_target(
    desired: Mapping[str, Any], guests: list[Guest], confirm: Confirm, *, kind: str = GuestKind.CT
) -> Guest | None:
    """The existing guest of ``kind`` (a CT) the configuration is about, or None if a new one has to be created."""
    vmid = desired.get("vmid")
    if vmid is not None:
        match = next((guest for guest in guests if guest.vmid == vmid), None)
        if match is not None and match.kind != kind:
            what = GuestKind(match.kind).description
            raise PlanError(f"ID {vmid} belongs to {what} ({match.name}), not a {GuestKind(kind).noun}")
        return match

    hostname = desired.get("hostname")
    if hostname is None:
        raise PlanError("nothing says which CT is meant: set vmid or hostname in the configuration")
    named = [guest for guest in guests if guest.kind == kind and guest.name == hostname]
    if len(named) > 1:
        ids = ", ".join(str(guest.vmid) for guest in named)
        raise PlanError(f"several CTs are named {hostname!r} (IDs {ids}); set vmid to choose one")
    if named and not confirm(named[0]):
        raise PlanError(
            f"CT {named[0].vmid} - {hostname} was not confirmed; set vmid in the configuration "
            f"to name the CT explicitly"
        )
    return named[0] if named else None


def _choose_node(desired: Mapping[str, Any], nodes: list[str]) -> str:
    node = desired.get("node")
    if node is not None:
        if node not in nodes:
            raise PlanError(f"node {node!r} does not exist (nodes: {', '.join(nodes)})")
        return node
    if len(nodes) == 1:
        return nodes[0]
    raise PlanError(f"the cluster has several nodes ({', '.join(nodes)}); set node in the configuration")


def _plan_create(
    desired: dict[str, Any], reader: PveReader, guests: list[Guest], common: dict[str, Any], guest_type: GuestType
) -> Plan:
    _require_creatable(desired)
    if reader.shell is None and desired.get("devices"):
        raise PlanError(_DEVICES_NEED_SSH)
    if reader.shell is None and any(rules for body in desired.get("lxc", {}).values() for rules in body.values()):
        raise PlanError(
            "the configuration sets raw LXC options, which are written over SSH: set "
            "PROXMOX_SSH_PUBKEY to the path of your public SSH key (see configs/ct.hcl)"
        )
    node = _choose_node(desired, reader.nodes())
    warnings = [
        f"a CT named {desired['hostname']!r} already exists (ID {guest.vmid}); the new one has ID {desired['vmid']}"
        for guest in guests
        if guest.kind == guest_type.kind and guest.name == desired["hostname"]
    ]
    changes = guest_type.diff_config(desired, {}, existing=False)
    checks = guest_type.run_checks(desired, {}, changes, Probe(reader, node), create=True)
    checks += _ssh_checks(desired, reader, devices=bool(desired.get("devices")))
    return Plan(
        action=ACTION_CREATE,
        node=node,
        vmid=desired.get("vmid"),
        prior=None,
        prior_digest=None,
        api_digest=None,
        changes=changes,
        checks=checks,
        steps=guest_type.create_steps(node, desired.get("vmid"), desired),
        warnings=warnings,
        **common,
    )


def _plan_update(
    desired: dict[str, Any],
    reader: PveReader,
    target: Guest,
    common: dict[str, Any],
    destroy_volumes: bool,
    guest_type: GuestType,
    select: Selection | None = None,
) -> Plan:
    if desired.get("node") not in (None, target.node):
        raise PlanError(
            f"CT {target.vmid} is on node {target.node!r}, but the configuration says "
            f"{desired['node']!r}; moving a CT to another node is not part of the plan"
        )
    # Raw LXC options can only be compared over SSH; without a login they are left out.
    compare_lxc = reader.shell is not None
    current, read_checks = _read_current(reader, target, desired, compare_lxc, guest_type)
    comparable = dict(desired)
    if not compare_lxc:
        comparable.pop("lxc", None)
    wanted = guest_type.complete_with_defaults(comparable, current.canonical)  # what is left out is reset
    changes = guest_type.diff_config(wanted, current.canonical, existing=True)
    deselected: list[Change] = []
    if select is not None:
        # the steps are made from what is wanted of the selected parts only: the rest stays as it is
        changes, deselected = select.split(changes, wanted, current.canonical)
        wanted = restore(wanted, current.canonical, deselected)
    _require_new_volumes(wanted, changes)
    devices_change = any(change.path.startswith("device[") for change in changes)
    if devices_change and reader.shell is None:
        raise PlanError(_DEVICES_NEED_SSH)
    probe = Probe(reader, target.node)
    checks = read_checks + guest_type.run_checks(wanted, current.canonical, changes, probe, create=False)
    lxc_change = any(change.path.startswith("lxc.") for change in changes)
    checks += _ssh_checks(desired, reader, devices=devices_change or lxc_change)

    steps = guest_type.update_steps(
        target.node,
        target.vmid,
        wanted,
        current.canonical,
        current.slots,
        changes,
        api_digest=current.api_digest,
        destroy_volumes=destroy_volumes,
    )
    return Plan(
        action=ACTION_UPDATE if changes else ACTION_NONE,
        node=target.node,
        vmid=target.vmid,
        prior=current.canonical,
        prior_digest=state_digest(current.canonical),
        api_digest=current.api_digest,
        changes=changes,
        checks=checks,
        steps=steps,
        warnings=_ignored_warnings(desired) + _volume_warnings(changes, destroy_volumes),
        deselected=deselected,
        **common,
    )


def _volume_warnings(changes: list[Change], destroy_volumes: bool) -> list[str]:
    """What happens to the disk of a mount point that is removed."""
    if destroy_volumes:
        return [
            f"mount_point[{label}]: the disk {volume} will be DESTROYED, its data is gone"
            for label, volume in removed_volumes(changes).items()
        ]
    return [
        f"mount_point[{label}]: the disk {volume} stays as an unused disk of the CT "
        f"(--destroy-removed-disks destroys it)"
        for label, volume in removed_volumes(changes).items()
    ]


def _read_current(
    reader: PveReader, target: Guest, desired: Mapping[str, Any], with_lxc: bool, guest_type: GuestType
) -> tuple[CurrentCt, list[Check]]:
    """The live CT with its firewall; what the configuration leaves out is compared too.

    If the firewall cannot be read and the configuration has none, it is left out, and an
    ``unchecked`` check says so: a token without the right to see it is no reason to refuse to
    plan, but whatever firewall the node has is then not reset. A network error
    (``requests.RequestException``) is not a missing right: it propagates.
    """
    try:
        return guest_type.read_current(reader, target, with_firewall=True, with_lxc=with_lxc), []
    except ResourceException as exc:
        if "firewall" in desired:
            raise
        detail = (
            f"could not be read: {exc.status_code} {exc.status_message} (does the token have VM.Audit?); "
            f"rules, aliases and IP sets on the node are left as they are"
        )
        current = guest_type.read_current(reader, target, with_firewall=False, with_lxc=with_lxc)
        return current, [Check("firewall", CHECK_UNCHECKED, detail)]


def _has_volume(body: Mapping[str, Any]) -> bool:
    """A rootfs or mount point that says where its volume comes from (new or existing)."""
    return "volume" in body or ("storage" in body and "size" in body)


def _require_creatable(desired: Mapping[str, Any]) -> None:
    """What a new CT needs; a CT that exists needs none of it (it is already there)."""
    missing = [key for key in ("hostname", "rootfs") if key not in desired]
    if "rootfs" in desired and not _has_volume(desired["rootfs"]):
        missing.append("rootfs.storage and rootfs.size (or rootfs.volume)")
    missing += [
        f"mount_point[{path}].storage and size (or volume)"
        for path, body in desired.get("mount_points", {}).items()
        if not _has_volume(body)
    ]
    if missing:
        raise PlanError(f"the CT does not exist yet, so the configuration must set: {', '.join(missing)}")


def _require_new_volumes(desired: Mapping[str, Any], changes: list[Change]) -> None:
    """A mount point that is added to an existing CT needs a volume."""
    missing = [
        f"mount_point[{path}].storage and size (or volume)"
        for change in changes
        if change.op == OP_ADD and change.path.startswith("mount_point[") and change.path.endswith("]")
        for path in [change.path[len("mount_point[") : -1]]
        if not _has_volume(desired["mount_points"][path])
    ]
    if missing:
        raise PlanError(f"a new mount point needs a volume; the configuration must set: {', '.join(missing)}")


def _ssh_checks(desired: Mapping[str, Any], reader: PveReader, *, devices: bool) -> list[Check]:
    """Whether the node can be reached over SSH, if the configuration needs that."""
    if not (manages_lxc(desired) or devices):
        return []
    if reader.shell is None:
        detail = "not compared: raw LXC options are read over SSH, but PROXMOX_SSH_PUBKEY is not set"
        return [Check("lxc", CHECK_UNCHECKED, detail)]
    return [reader.shell.check()]


def _ignored_warnings(desired: Mapping[str, Any]) -> list[str]:
    """Create-only options in the configuration are ignored for a CT that already exists."""
    warnings = []
    if "ostemplate" in desired:
        warnings.append("ostemplate is ignored: the CT already has a root filesystem")
    ignored = [key for key in CREATE_ONLY_KEYS if key in desired and key not in ("ostemplate", "vmid", "node")]
    if ignored:
        warnings.append(f"only used when a CT is created, so ignored: {', '.join(ignored)}")
    return warnings
