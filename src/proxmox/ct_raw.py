"""Lines of a container's config file (``/etc/pve/nodes/<node>/lxc/<vmid>.conf``) that are written
as text over SSH instead of through the API.

These are the raw ``lxc.*`` lines, which the API cannot read or write, and the ``devN`` lines
(device passthrough), which the API only lets ``root@pam`` set, never an API token. Only the
options in ``RAW_KEYS`` and the ``devN`` lines are managed; every other line stays exactly as it is. Like the other
collections, a managed option is replaced as a whole: all of its lines in the file become the
rules of the configuration.

Only the main section of the file is looked at. A ``[snapshot]`` or ``[pve:pending]`` section
starts at a line in square brackets and ends the main section.
"""

import re
from collections.abc import Callable, Mapping
from typing import Any

# canonical option (``lxc.<controller>.<name>``) -> the key in the config file
RAW_KEYS: dict[str, str] = {
    "cgroup2.devices_allow": "lxc.cgroup2.devices.allow",
    "cgroup2.devices_deny": "lxc.cgroup2.devices.deny",
}
_OPTION_BY_RAW_KEY = {raw: option for option, raw in RAW_KEYS.items()}
# the key of a step's params that holds the device entries ("<path>,deny-write=1,gid=100,...")
DEVICES_KEY = "devices"
# The config keys that hold a disk: rootfs, mount points and unused disks.
DISK_KEY = re.compile(r"rootfs|mp[0-9]+|unused[0-9]+")
# What every PVE node gives an unprivileged CT without its own lxc.idmap: host IDs 100000-165535.
DEFAULT_ID_MAP = (100000, 65536)
_IDMAP = re.compile(r"([ug])\s+([0-9]+)\s+([0-9]+)\s+([0-9]+)")
_DEV_LINE = re.compile(r"(dev[0-9]+):\s*(.*?)\s*")
_OWN_VOLUME = re.compile(
    r"[A-Za-z][A-Za-z0-9._-]*:(?:[0-9]+/)?(?:subvol|vm|base)-(?P<vmid>[0-9]+)-disk-[0-9]+(?:\.[a-z0-9]+)?"
)
_DEVICE_ENTRY = re.compile(r"/dev/[A-Za-z0-9_.+/-]+(?:,(?:deny-write=[01]|gid=[0-9]+|uid=[0-9]+|mode=0[0-7]{3,4}))*")
# how Proxmox reads a raw line: "lxc.key: value" or "lxc.key = value"
_LINE = re.compile(r"(lxc\.[a-z0-9_.-]+)(?::|\s*=)\s*(.*?)\s*")


def conf_path(node: str, vmid: int) -> str:
    """The config file of a CT. Under ``nodes/`` it is the same from every node of a cluster."""
    return f"/etc/pve/nodes/{node}/lxc/{vmid}.conf"


def _main_section(lines: list[str]) -> int:
    """The number of lines before the first ``[section]`` header."""
    for index, line in enumerate(lines):
        if line.startswith("["):
            return index
    return len(lines)


def raw_options(text: str) -> dict[str, list[str]]:
    """The managed options of the main section: raw key -> its values, in file order."""
    return {key: values for key, values in _raw_lines(text).items() if key in _OPTION_BY_RAW_KEY}


def _raw_lines(text: str) -> dict[str, list[str]]:
    """Every raw ``lxc.*`` key of the main section -> its values, in file order."""
    lines = text.splitlines()
    found: dict[str, list[str]] = {}
    for line in lines[: _main_section(lines)]:
        match = _LINE.fullmatch(line)
        if match:
            found.setdefault(match[1], []).append(match[2])
    return found


def id_map(text: str, vmid: int) -> tuple[int, int]:
    """``(first host ID, count)`` of an unprivileged CT's ID range, from its config file.

    Without ``lxc.idmap`` lines it is ``DEFAULT_ID_MAP``. With them, they must map the user and
    the group IDs from 0 to the same contiguous range (``u 0 B N`` and ``g 0 B N``): that is all
    ``systemd-nspawn --private-users=B:N`` can express. Anything else is a ValueError.
    """
    lines = _raw_lines(text).get("lxc.idmap", [])
    if not lines:
        return DEFAULT_ID_MAP
    matches = [_IDMAP.fullmatch(line) for line in lines]
    parsed = sorted(match.groups() for match in matches if match is not None)
    if len(parsed) == len(lines) == 2:
        (kind_g, inside_g, base_g, count_g), (kind_u, inside_u, base_u, count_u) = parsed
        if (kind_g, kind_u, inside_g, inside_u) == ("g", "u", "0", "0") and (base_g, count_g) == (base_u, count_u):
            return int(base_u), int(count_u)
    shown = "; ".join(lines)
    raise ValueError(
        f"CT {vmid} has its own ID map (lxc.idmap: {shown}); the initial scripts can only run with one "
        f"contiguous range for users and groups (u 0 BASE COUNT and g 0 BASE COUNT)"
    )


def lxc_from_conf(text: str) -> dict[str, Any]:
    """The managed options of the file in canonical form (see ``ct_model.canonicalize``)."""
    lxc: dict[str, Any] = {}
    for raw_key, values in raw_options(text).items():
        controller, _, name = _OPTION_BY_RAW_KEY[raw_key].partition(".")
        lxc.setdefault(controller, {})[name] = sorted(values)
    return lxc


def raw_params(lxc: Mapping[str, Mapping[str, list[str]]]) -> dict[str, list[str]]:
    """Canonical options -> raw key -> values (an empty list clears the option)."""
    return {
        RAW_KEYS[f"{controller}.{name}"]: list(values)
        for controller, body in lxc.items()
        for name, values in body.items()
    }


def is_own_volume(volume: str, vmid: int | None) -> bool:
    """True for a volume that Proxmox allocated for a CT (``ct:subvol-100-disk-1``, ...).

    With ``vmid`` it must belong to that CT; a host path (a bind mount) never matches.
    """
    match = _OWN_VOLUME.fullmatch(volume)
    return match is not None and (vmid is None or int(match["vmid"]) == vmid)


def is_device_entry(entry: Any) -> bool:
    """True for a device as ``dev0:`` takes it after the slot: a path and a few known options."""
    return (
        isinstance(entry, str)
        and _DEVICE_ENTRY.fullmatch(entry) is not None
        and ".." not in entry.partition(",")[0].split("/")
    )


def _rewrite(text: str, drop: Callable[[str], bool], added: list[str]) -> str:
    """The file without the main-section lines ``drop`` selects, and ``added`` at its end."""
    lines = text.splitlines()
    end = _main_section(lines)
    main = [line for line in lines[:end] if not drop(line)]
    rest = lines[end:]
    while main and not main[-1].strip():  # new lines go before the blank lines that end the section
        main.pop()
        rest.insert(0, "")
    result = "\n".join([*main, *added, *rest])
    return result + "\n" if result else result


def replace_raw_options(text: str, options: Mapping[str, list[str]]) -> str:
    """The file with the lines of each key in ``options`` replaced by the given values.

    The new lines go at the end of the main section; the rest of the file is kept as it is.
    """
    unknown = sorted(set(options) - set(_OPTION_BY_RAW_KEY))
    if unknown:
        raise ValueError(f"not a managed raw LXC option: {', '.join(unknown)}")

    def replaced(line: str) -> bool:
        match = _LINE.fullmatch(line)
        return bool(match) and match[1] in options

    added = [f"{key}: {value}" for key, values in options.items() for value in values]
    return _rewrite(text, replaced, added)


def replace_devices(text: str, entries: list[str]) -> str:
    """The file with its ``devN`` lines replaced by ``entries`` (``/dev/x,gid=1``, ...).

    A device that is already in the file keeps its slot; new ones take the lowest free one.
    """
    slots = {}
    lines = text.splitlines()
    for line in lines[: _main_section(lines)]:
        match = _DEV_LINE.fullmatch(line)
        if match:
            slots[match[2].partition(",")[0]] = match[1]
    used = set(slots.values())
    numbered = []
    for entry in entries:
        slot = slots.get(entry.partition(",")[0])
        if slot is None:
            slot = next(f"dev{n}" for n in range(len(used) + 1) if f"dev{n}" not in used)
            used.add(slot)
        numbered.append((int(slot[3:]), f"{slot}: {entry}"))
    return _rewrite(text, lambda line: _DEV_LINE.fullmatch(line) is not None, [line for _, line in sorted(numbered)])
