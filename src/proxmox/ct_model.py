"""Canonical form of a CT definition, and the diff between a definition and a live CT.

Both the HCL configuration and Proxmox's API view of a container are converted to the same
*canonical form* (plain dicts/lists, normalised values) so that they can be compared:

- single blocks (``features``, ``cpu``, ``memory``, ``startup``, ``rootfs``, ``dns``) are dicts;
- ``network``, ``mount_points`` and ``devices`` are dicts keyed by label, label and path;
- ``firewall`` holds ``options``, ``rules`` (an ordered list), ``aliases`` and ``ipsets``.

Only what the configuration sets is managed: an option that is not in the file is left alone, so
values Proxmox generates itself (a MAC address, the volume name, ...) never show up as changes.
Collections (networks, mount points, devices, firewall rules, aliases and IP sets) are managed
as a whole once the file mentions them: entries that are not in the file are reported as removed.
"""

import copy
import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from proxmox.plan_model import OP_ADD, OP_CHANGE, OP_REMOVE, Change
from proxmox.pve_firewall_data import MACRO_NAMES

# Options that only matter when a CT is created; they are not part of a CT's config afterwards.
CREATE_ONLY_KEYS = (
    "vmid",
    "node",
    "pool",
    "ostemplate",
    "password",
    "ssh_public_keys",
    "start",
    "ha_managed",
)
# Options of this tool, not of the CT: what to do once an apply has succeeded. Never compared.
APPLY_ONLY_KEYS = ("boot",)
SCALAR_KEYS = (
    "hostname",
    "description",
    "tags",
    "ostype",
    "architecture",
    "unprivileged",
    "start_on_boot",
    "protection",
    "template",
    "debug",
    "console",
    "console_mode",
    "tty",
    "entrypoint",
    "environment",
    "hookscript",
    "timezone",
)
BLOCK_KEYS = ("features", "cpu", "memory", "startup", "rootfs", "dns")
FIREWALL_OPTION_KEYS = (
    "enable",
    "radv",
    "dhcp",
    "ipfilter",
    "macfilter",
    "ndp",
    "log_level_in",
    "log_level_out",
    "policy_in",
    "policy_out",
)

# What Proxmox assumes when an option is not in a CT's config. An option the file sets to one of
# these values is not a change.
_SCALAR_DEFAULTS: dict[str, Any] = {
    "description": "",
    "tags": [],
    "architecture": "amd64",
    "unprivileged": False,
    "start_on_boot": False,
    "protection": False,
    "template": False,
    "debug": False,
    "console": True,
    "console_mode": "tty",
    "tty": 2,
    "entrypoint": "/sbin/init",
    "environment": {},
}
_BLOCK_DEFAULTS: dict[str, dict[str, Any]] = {
    "features": {
        "force_rw_sys": False,
        "fuse": False,
        "keyctl": False,
        "mknod": False,
        "nesting": False,
        "mount": [],
    },
    "cpu": {"limit": 0},
    "memory": {"dedicated": 512, "swap": 512},
    "rootfs": {"replicate": True, "shared": False, "read_only": False, "quota": False},
}
_ITEM_DEFAULTS: dict[str, dict[str, Any]] = {
    "mount_point": {
        "backup": False,
        "keepattrs": False,
        "replicate": True,
        "shared": False,
        "read_only": False,
        "quota": False,
    },
    "device": {"deny_write": False},
    "network": {"firewall": False, "link_down": False, "host_managed": False, "type": "veth"},
}
_FIREWALL_DEFAULTS: dict[str, Any] = {
    "enable": False,
    "radv": False,
    "dhcp": False,
    "ipfilter": False,
    "macfilter": True,
    "ndp": True,
    "log_level_in": "nolog",
    "log_level_out": "nolog",
}

# What an option that the configuration leaves out is set back to on an existing CT: the value
# Proxmox assumes, or None when the option is simply removed. Left alone are what cannot change
# after creation or says which CT is meant (hostname, ostype, architecture, unprivileged,
# template, the volume itself, a network's name, bridge, type and MAC address).
_RESET_SCALARS: dict[str, Any] = {
    "description": "",
    "tags": [],
    "start_on_boot": False,
    "protection": False,
    "debug": False,
    "console": True,
    "console_mode": "tty",
    "tty": 2,
    "entrypoint": None,
    "environment": {},
    "hookscript": None,
    "timezone": None,
}
_RESET_BLOCKS: dict[str, dict[str, Any]] = {
    "features": {
        "force_rw_sys": False,
        "fuse": False,
        "keyctl": False,
        "mknod": False,
        "nesting": False,
        "mount": [],
    },
    "cpu": {"cores": None, "limit": 0, "units": None},
    "memory": {"dedicated": 512, "swap": 512},
    "startup": {"order": None, "up": None, "down": None},
    "dns": {"domain": None, "servers": None},
}
_RESET_VOLUME: dict[str, Any] = {
    "acl": None,
    "idmap": None,
    "mount_options": None,
    "quota": False,
    "replicate": True,
    "read_only": False,
    "shared": False,
}
_RESET_MOUNT_POINT = {**_RESET_VOLUME, "backup": False, "keepattrs": False}
_RESET_NETWORK: dict[str, Any] = {
    "firewall": False,
    "link_down": False,
    "host_managed": False,
    "mtu": None,
    "ip": None,
    "gateway": None,
    "ip6": None,
    "gateway6": None,
    "vlan_tag": None,
    "trunks": None,
    "rate_limit": None,
}
_RESET_DEVICE: dict[str, Any] = {"deny_write": False, "gid": None, "mode": None, "uid": None}
_RESET_FIREWALL: dict[str, Any] = {
    "enable": False,
    "radv": False,
    "dhcp": False,
    "ipfilter": False,
    "macfilter": True,
    "ndp": True,
    "log_level_in": "nolog",
    "log_level_out": "nolog",
    "policy_in": None,
    "policy_out": None,
}

_VOLUME_FLAGS = ("acl", "quota", "replicate", "read_only", "shared", "backup", "keepattrs")
_NETWORK_FLAGS = ("firewall", "link_down", "host_managed")
_IP_KEYWORDS = frozenset({"dhcp", "manual", "auto"})
_ALIAS_NAME = re.compile(r"(?:dc/|guest/)?[A-Za-z][A-Za-z0-9_-]+")
_MACROS_BY_LOWERCASE = {name.lower(): name for name in MACRO_NAMES}
_SIZE = re.compile(r"([0-9]+(?:\.[0-9]+)?)([KMGT](?:iB)?)?")
_UNITS = (("T", 1024**4), ("G", 1024**3), ("M", 1024**2), ("K", 1024))
MISSING: Any = object()

# Options that Proxmox cannot apply to a running CT: a change takes effect after a reboot. Growing
# a volume (``size``) is the exception and happens live. Networks, CPU, memory and the like are
# applied live. ``lxc`` holds the raw lxc.* keys of the config file.
_REBOOT_OPTIONS = frozenset(
    {
        "features",
        "mount_point",
        "rootfs",
        "device",
        "architecture",
        "ostype",
        "console_mode",
        "tty",
        "hostname",
        "dns",
        "timezone",
        "entrypoint",
        "environment",
        "lxc",
    }
)
_VOLUME_OPTIONS = frozenset({"rootfs", "mount_point"})
REBOOT_NOTE = "requires reboot"
RECREATE_NOTE = "requires backup and restore, not just a reboot"


# --- sizes -----------------------------------------------------------------------------


def parse_size(text: str) -> int:
    """Bytes in a size like ``8G`` or ``512M`` (without a unit, the number is bytes)."""
    match = _SIZE.fullmatch(text)
    if not match:
        raise ValueError(f"not a size: {text!r}")
    number, unit = match.groups()
    multiplier = dict(_UNITS)[unit[0]] if unit else 1
    return int(float(number) * multiplier)


def format_size(size: int) -> str:
    """The shortest exact form of a size in bytes, e.g. ``8G``."""
    for unit, multiplier in _UNITS:
        if size and size % multiplier == 0:
            return f"{size // multiplier}{unit}"
    return str(size)


def gib(size: str) -> str:
    """A size as a number of GiB for ``storage:SIZE_IN_GiB``, e.g. ``8`` or ``0.5``."""
    value = parse_size(size) / 1024**3
    return f"{value:.9f}".rstrip("0").rstrip(".")


# --- the configuration (desired state) -------------------------------------------------


def canonicalize(config: Mapping[str, Any]) -> dict[str, Any]:
    """Convert a validated, parsed HCL config (see ``load_ct_config``) to canonical form."""
    out: dict[str, Any] = {}
    for key in (*CREATE_ONLY_KEYS, *SCALAR_KEYS, *APPLY_ONLY_KEYS):
        if key in config:
            out[key] = copy.deepcopy(config[key])
    if "description" in out:
        out["description"] = out["description"].rstrip()
    if "tags" in out:
        out["tags"] = sorted(out["tags"])

    for name in ("features", "cpu", "memory", "startup"):
        if name in config:
            out[name] = dict(config[name][0])
    if "mount" in out.get("features", {}):
        out["features"]["mount"] = sorted(out["features"]["mount"])
    if "dns" in config:
        out["dns"] = {
            key: canonical_domains(value) if key == "domain" else copy.deepcopy(value)
            for key, value in config["dns"][0].items()
        }
    if "rootfs" in config:
        out["rootfs"] = canonical_volume(config["rootfs"][0])
    if "mount_point" in config:
        out["mount_points"] = {
            path: canonical_volume(body) for item in config["mount_point"] for path, body in item.items()
        }
    if "devices" in config or "device" in config:
        devices: dict[str, Any] = {path: {} for path in config.get("devices", [])}
        for item in config.get("device", []):
            devices.update({path: dict(body) for path, body in item.items()})
        out["devices"] = devices
    if "network" in config:
        out["networks"] = {
            label: canonical_network(body) for item in config["network"] for label, body in item.items()
        }
    if "firewall" in config:
        out["firewall"] = _canonical_firewall(config["firewall"][0])
    if "lxc" in config:
        out["lxc"] = _canonical_lxc(config["lxc"][0])
    if "bootstrap" in config:
        body = config["bootstrap"][0]
        out["bootstrap"] = {key: list(body.get(key, [])) for key in ("initial", "booted")}
        if "internet" in body:
            out["bootstrap"]["internet"] = dict(body["internet"][0])
    return out


def _canonical_lxc(block: Mapping[str, Any]) -> dict[str, Any]:
    """Raw LXC options: ``{"cgroup2": {"devices_allow": [...]}}`` with sorted rules."""
    out: dict[str, Any] = {}
    for controller, bodies in block.items():
        out[controller] = {name: sorted(rules) for name, rules in bodies[0].items()}
    return out


def manages_lxc(desired: Mapping[str, Any]) -> bool:
    """True if the configuration sets raw LXC options (which are read and written over SSH)."""
    return any(body for body in desired.get("lxc", {}).values())


def canonical_domains(domains: list[str] | str | None) -> list[str] | str | None:
    """Search domains as the configuration writes them: one name is a string, several a list."""
    if isinstance(domains, list) and len(domains) == 1:
        return domains[0]
    return copy.deepcopy(domains)




def canonical_volume(body: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(body)
    if "size" in out:
        out["size"] = format_size(parse_size(out["size"]))
    if "mount_options" in out:
        out["mount_options"] = sorted(out["mount_options"])
    return out


def canonical_network(body: Mapping[str, Any]) -> dict[str, Any]:
    out = {key: value for key, value in body.items() if not (key == "mac_address" and value is None)}
    if "mac_address" in out:
        out["mac_address"] = out["mac_address"].upper()
    if "trunks" in out:
        out["trunks"] = sorted(out["trunks"])
    for key in ("ip", "ip6"):
        if key in out:
            out[key] = _canonical_ip_config(out[key])
    for key in ("gateway", "gateway6"):
        if key in out:
            out[key] = _canonical_ip(out[key])
    return out


def _canonical_ip_config(value: str) -> str:
    if value in _IP_KEYWORDS:
        return value
    try:
        return str(ipaddress.ip_interface(value))
    except ValueError:
        return value


def _canonical_ip(value: str) -> str:
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return value


def canonical_cidr(value: str) -> str:
    """An IP address or network as ``address/prefix`` (host bits cleaned); aliases unchanged."""
    if _ALIAS_NAME.fullmatch(value):
        return value
    try:
        return str(ipaddress.ip_network(value, strict=False))
    except ValueError:
        return value


def canonical_address_spec(spec: str) -> str:
    """Normalise a rule's ``source``/``dest``: IP sets and aliases stay, addresses are compressed."""
    if spec.startswith("+") or _ALIAS_NAME.fullmatch(spec):
        return spec
    parts = []
    for element in spec.split(","):
        if "-" in element:
            parts.append("-".join(_canonical_ip(end) for end in element.split("-")))
        elif "/" in element:
            parts.append(canonical_cidr(element))
        else:
            parts.append(_canonical_ip(element))
    return ",".join(parts)


def canonical_rule(rule: Mapping[str, Any]) -> dict[str, Any]:
    """A firewall rule without what Proxmox derives or defaults (position, digest, ipversion)."""
    out: dict[str, Any] = {}
    for raw_key, value in rule.items():
        key = raw_key.replace("-", "_")
        if key in ("pos", "digest", "ipversion"):
            continue
        if key == "enable":
            if not _to_bool(value):
                out["enable"] = False
            continue
        if key == "log" and value == "nolog":
            continue
        if key == "comment" and not value:
            continue
        if key in ("dport", "sport", "proto"):
            value = str(value)
        elif key == "macro":
            value = _MACROS_BY_LOWERCASE.get(str(value).lower(), value)
        elif key in ("source", "dest"):
            value = canonical_address_spec(value)
        out[key] = value
    return out


def _canonical_firewall(block: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    options = {key: block[key] for key in FIREWALL_OPTION_KEYS if key in block}
    if options:
        out["options"] = options
    if "rule" in block:
        out["rules"] = [canonical_rule(rule) for rule in block["rule"]]
    if "alias" in block:
        out["aliases"] = {
            name.lower(): _canonical_alias(name, body)
            for item in block["alias"]
            for name, body in item.items()
        }
    if "ipset" in block:
        out["ipsets"] = {
            name.lower(): _canonical_ipset(name, body.get("comment"), body.get("entry", []))
            for item in block["ipset"]
            for name, body in item.items()
        }
    return out


def _canonical_alias(name: str, body: Mapping[str, Any]) -> dict[str, Any]:
    out = {"name": name, "cidr": canonical_cidr(body["cidr"])}
    if body.get("comment"):
        out["comment"] = body["comment"]
    return out


def _canonical_ipset(name: str, comment: str | None, entries: list[Mapping[str, Any]]) -> dict:
    out: dict[str, Any] = {"name": name, "entries": []}
    if comment:
        out["comment"] = comment
    for entry in entries:
        item = {"cidr": canonical_cidr(entry["cidr"])}
        if entry.get("nomatch"):
            item["nomatch"] = True
        if entry.get("comment"):
            item["comment"] = entry["comment"]
        out["entries"].append(item)
    out["entries"].sort(key=lambda item: item["cidr"])
    return out


# --- the live CT (current state) -------------------------------------------------------


@dataclass(slots=True)
class Slots:
    """Which ``mpN`` and ``devN`` entries of the live CT hold which path."""

    mount_points: dict[str, str] = field(default_factory=dict)
    devices: dict[str, str] = field(default_factory=dict)


def _to_bool(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _split_list(text: str) -> list[str]:
    return [item for item in re.split(r"[;,\s]+", text) if item]


def parse_property_string(text: str, default_key: str | None = None) -> dict[str, str]:
    """Parse ``key=value,key=value`` (a bare first value is stored under ``default_key``)."""
    result: dict[str, str] = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        key, equals, value = part.partition("=")
        if equals:
            result[key] = value
        elif default_key is not None and default_key not in result:
            result[default_key] = key
        else:
            raise ValueError(f"unexpected value {key!r} in {text!r}")
    return result


def _number(text: Any) -> int | float:
    value = float(text)
    return int(value) if value == int(value) else value


def _volume_from_api(props: Mapping[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    volume = props["volume"]
    out["volume"] = volume
    storage, colon, _ = volume.partition(":")
    if colon and not volume.startswith("/"):
        out["storage"] = storage
    if "size" in props:
        out["size"] = format_size(parse_size(props["size"]))
    for api_key, key in (("ro", "read_only"), *((k, k) for k in _VOLUME_FLAGS if k != "read_only")):
        if api_key in props:
            out[key] = _to_bool(props[api_key])
    if "idmap" in props:
        out["idmap"] = props["idmap"]
    if "mountoptions" in props:
        out["mount_options"] = sorted(_split_list(props["mountoptions"]))
    return out


def _network_from_api(text: str) -> dict[str, Any]:
    props = parse_property_string(text)
    out: dict[str, Any] = {}
    for api_key, key in (("name", "name"), ("type", "type"), ("bridge", "bridge")):
        if api_key in props:
            out[key] = props[api_key]
    for api_key in ("firewall", "link_down", "host-managed"):
        if api_key in props:
            out[api_key.replace("-", "_")] = _to_bool(props[api_key])
    if "hwaddr" in props:
        out["mac_address"] = props["hwaddr"].upper()
    for api_key, key in (("mtu", "mtu"), ("tag", "vlan_tag")):
        if api_key in props:
            out[key] = int(props[api_key])
    if "rate" in props:
        out["rate_limit"] = _number(props["rate"])
    if "trunks" in props:
        out["trunks"] = sorted(int(vlan) for vlan in _split_list(props["trunks"]))
    for api_key, key in (("ip", "ip"), ("gw", "gateway"), ("ip6", "ip6"), ("gw6", "gateway6")):
        if api_key in props:
            out[key] = props[api_key]
    return canonical_network(out)


def _device_from_api(text: str) -> tuple[str, dict[str, Any]]:
    props = parse_property_string(text, "path")
    body: dict[str, Any] = {}
    if "deny-write" in props:
        body["deny_write"] = _to_bool(props["deny-write"])
    for key in ("gid", "uid"):
        if key in props:
            body[key] = int(props[key])
    if "mode" in props:
        body["mode"] = props["mode"]
    return props["path"], body


def _features_from_api(text: str) -> dict[str, Any]:
    props = parse_property_string(text)
    out: dict[str, Any] = {
        key: _to_bool(value) for key, value in props.items() if key not in ("mount",)
    }
    if "mount" in props:
        out["mount"] = sorted(_split_list(props["mount"]))
    return out


def config_from_api(api: Mapping[str, Any]) -> tuple[dict[str, Any], Slots]:
    """Convert a CT's config as returned by ``GET /nodes/{node}/lxc/{vmid}/config``."""
    out: dict[str, Any] = {}
    slots = Slots()

    for key in ("hostname", "ostype", "entrypoint", "hookscript", "timezone"):
        if key in api:
            out[key] = api[key]
    for api_key, key in (("arch", "architecture"), ("cmode", "console_mode")):
        if api_key in api:
            out[key] = api[api_key]
    for api_key, key in (
        ("onboot", "start_on_boot"),
        ("unprivileged", "unprivileged"),
        ("protection", "protection"),
        ("template", "template"),
        ("debug", "debug"),
        ("console", "console"),
    ):
        if api_key in api:
            out[key] = _to_bool(api[api_key])
    if "tty" in api:
        out["tty"] = int(api["tty"])
    if "description" in api:
        out["description"] = str(api["description"]).rstrip()
    if "tags" in api:
        out["tags"] = sorted(_split_list(str(api["tags"])))
    if "env" in api:
        out["environment"] = dict(item.split("=", 1) for item in str(api["env"]).split("\0") if item)
    if "features" in api:
        out["features"] = _features_from_api(api["features"])

    cpu = {key: _number(api[api_key]) for key, api_key in (("cores", "cores"), ("limit", "cpulimit"), ("units", "cpuunits")) if api_key in api}
    if cpu:
        out["cpu"] = cpu
    memory = {key: int(api[key]) for key in ("memory", "swap") if key in api}
    if memory:
        out["memory"] = {("dedicated" if key == "memory" else key): value for key, value in memory.items()}
    if "startup" in api:
        out["startup"] = {
            key: int(value) for key, value in parse_property_string(api["startup"], "order").items()
        }

    dns: dict[str, Any] = {}
    if "searchdomain" in api:
        dns["domain"] = canonical_domains(_split_list(api["searchdomain"]))
    if "nameserver" in api:
        dns["servers"] = _split_list(api["nameserver"])
    if dns:
        out["dns"] = dns

    if "rootfs" in api:
        out["rootfs"] = _volume_from_api(parse_property_string(api["rootfs"], "volume"))
    for key, value in api.items():
        if re.fullmatch(r"mp[0-9]+", key):
            props = parse_property_string(value, "volume")
            path = props.pop("mp")
            out.setdefault("mount_points", {})[path] = _volume_from_api(props)
            slots.mount_points[path] = key
        elif re.fullmatch(r"dev[0-9]+", key):
            path, body = _device_from_api(value)
            out.setdefault("devices", {})[path] = body
            slots.devices[path] = key
        elif re.fullmatch(r"net[0-9]+", key):
            out.setdefault("networks", {})[key] = _network_from_api(value)
    return out, slots


def firewall_from_api(
    options: Mapping[str, Any],
    rules: list[Mapping[str, Any]],
    aliases: list[Mapping[str, Any]],
    ipsets: Mapping[str, tuple[Mapping[str, Any], list[Mapping[str, Any]]]],
) -> dict[str, Any]:
    """Convert a CT's firewall as returned by the API to canonical form.

    ``ipsets`` maps an IP set's name to its API entry and the list of its entries.
    """
    out_options: dict[str, Any] = {}
    for key in FIREWALL_OPTION_KEYS:
        if key in options:
            flag = key in ("enable", "radv", "dhcp", "ipfilter", "macfilter", "ndp")
            out_options[key] = _to_bool(options[key]) if flag else options[key]
    return {
        "options": out_options,
        "rules": [canonical_rule(rule) for rule in rules],
        "aliases": {
            alias["name"].lower(): _canonical_alias(alias["name"], alias) for alias in aliases
        },
        "ipsets": {
            name.lower(): _canonical_ipset(name, entry.get("comment"), entries)
            for name, (entry, entries) in ipsets.items()
        },
    }


# --- the diff --------------------------------------------------------------------------


def _same(desired: Any, current: Any) -> bool:
    return isinstance(desired, bool) == isinstance(current, bool) and desired == current


def _compare(changes: list[Change], path: str, desired: Any, current: Any, note: str = "") -> None:
    if desired is None:  # explicitly unset
        if current is not MISSING and current is not None:
            changes.append(Change(path, OP_REMOVE, current, None))
    elif current is MISSING:
        changes.append(Change(path, OP_ADD, None, desired))
    elif not _same(desired, current):
        changes.append(Change(path, OP_CHANGE, current, desired, note))


def _compare_mapping(
    changes: list[Change],
    prefix: str,
    desired: Mapping[str, Any],
    current: Mapping[str, Any],
    defaults: Mapping[str, Any],
) -> None:
    for key, value in desired.items():
        path = f"{prefix}.{key}"
        note = ""
        if key == "size" and key in current:
            note = "grow" if parse_size(value) > parse_size(current[key]) else "shrink"
        _compare(changes, path, value, current.get(key, defaults.get(key, MISSING)), note)


def _compare_collection(
    changes: list[Change],
    name: str,
    desired: Mapping[str, Mapping[str, Any]],
    current: Mapping[str, Mapping[str, Any]],
    defaults: Mapping[str, Any],
) -> None:
    for label, item in desired.items():
        if label not in current:
            changes.append(Change(f"{name}[{label}]", OP_ADD, None, dict(item)))
        else:
            _compare_mapping(changes, f"{name}[{label}]", item, current[label], defaults)
    for label, item in current.items():
        if label not in desired:
            changes.append(Change(f"{name}[{label}]", OP_REMOVE, dict(item), None))


def _reset(wanted: dict[str, Any], live: Mapping[str, Any], resets: Mapping[str, Any]) -> None:
    """Add to ``wanted`` the options it leaves out but the live CT has set to something else."""
    for key, default in resets.items():
        if key in wanted or key not in live:
            continue
        value = live[key]
        if value is None or (default is not None and _same(default, value)):
            continue
        wanted[key] = copy.deepcopy(default)


def complete_with_defaults(desired: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    """The configuration of an existing CT with everything it leaves out made explicit.

    The configuration is the whole truth about the CT: what it does not set is reset to the
    default, or removed, if the live CT has it set to something else (see ``_RESET_*`` for what
    cannot be reset). That holds for options, for the options of a block or item that is there,
    and for what is left out altogether: a block, or every network, mount point, device, firewall
    rule, alias, IP set and raw LXC rule. A removed mount point is detached by Proxmox, not
    destroyed. Only what ``current`` contains can be reset, so it must have been read.
    """
    out = copy.deepcopy(dict(desired))
    _reset(out, current, _RESET_SCALARS)
    for block, resets in _RESET_BLOCKS.items():
        wanted = out.get(block, {})
        _reset(wanted, current.get(block, {}), resets)
        if wanted:
            out[block] = wanted
    rootfs = out.get("rootfs", {})
    _reset(rootfs, current.get("rootfs", {}), _RESET_VOLUME)
    if rootfs:
        out["rootfs"] = rootfs

    for key, resets in (
        ("mount_points", _RESET_MOUNT_POINT),
        ("networks", _RESET_NETWORK),
        ("devices", _RESET_DEVICE),
    ):
        if key not in out and current.get(key):
            out[key] = {}  # none are wanted: all are removed
        for label, body in out.get(key, {}).items():
            _reset(body, current.get(key, {}).get(label, {}), resets)

    live_firewall = current.get("firewall")
    if live_firewall is not None:
        firewall = out.get("firewall", {})
        options = firewall.get("options", {})
        _reset(options, live_firewall.get("options", {}), _RESET_FIREWALL)
        if options:
            firewall["options"] = options
        for key, empty in (("rules", []), ("aliases", {}), ("ipsets", {})):
            if key not in firewall and live_firewall.get(key):
                firewall[key] = empty
        if firewall:
            out["firewall"] = firewall

    for controller, live in current.get("lxc", {}).items():
        if live:
            body = out.setdefault("lxc", {}).setdefault(controller, {})
            _reset(body, live, {name: [] for name in live})
    return out


def diff_config(
    desired: Mapping[str, Any], current: Mapping[str, Any], *, existing: bool
) -> list[Change]:
    """The changes that bring ``current`` to ``desired`` (everything is an addition if new)."""
    changes: list[Change] = []
    cur: Mapping[str, Any] = current if existing else {}
    use_defaults = existing

    keys = SCALAR_KEYS if existing else (*CREATE_ONLY_KEYS, *SCALAR_KEYS)
    for key in keys:
        if key in desired:
            default = _SCALAR_DEFAULTS.get(key, MISSING) if use_defaults else MISSING
            _compare(changes, key, desired[key], cur.get(key, default))

    for block in BLOCK_KEYS:
        if block in desired:
            defaults = _BLOCK_DEFAULTS.get(block, {}) if use_defaults else {}
            _compare_mapping(changes, block, desired[block], cur.get(block, {}), defaults)

    for name, key, item_kind in (
        ("mount_point", "mount_points", "mount_point"),
        ("device", "devices", "device"),
        ("network", "networks", "network"),
    ):
        if key in desired:
            defaults = _ITEM_DEFAULTS[item_kind] if use_defaults else {}
            _compare_collection(changes, name, desired[key], cur.get(key, {}), defaults)

    if "firewall" in desired:
        _diff_firewall(changes, desired["firewall"], cur.get("firewall", {}), use_defaults)
    if "lxc" in desired:
        _diff_lxc(changes, desired["lxc"], cur.get("lxc", {}))
    return changes


def _diff_lxc(
    changes: list[Change], desired: Mapping[str, Mapping[str, list[str]]], current: Mapping[str, Any]
) -> None:
    """Raw options are lists of rules; no rules at all in the file is the same as unset."""
    for controller, body in desired.items():
        for name, rules in body.items():
            old = current.get(controller, {}).get(name, [])
            path = f"lxc.{controller}.{name}"
            if rules == old:
                continue
            if not old:
                changes.append(Change(path, OP_ADD, None, list(rules)))
            elif not rules:
                changes.append(Change(path, OP_REMOVE, list(old), None))
            else:
                changes.append(Change(path, OP_CHANGE, list(old), list(rules)))


def _diff_firewall(
    changes: list[Change], desired: Mapping[str, Any], current: Mapping[str, Any], use_defaults: bool
) -> None:
    if "options" in desired:
        defaults = _FIREWALL_DEFAULTS if use_defaults else {}
        _compare_mapping(changes, "firewall", desired["options"], current.get("options", {}), defaults)

    if "rules" in desired:
        current_rules = current.get("rules", [])
        for index in range(max(len(desired["rules"]), len(current_rules))):
            new = desired["rules"][index] if index < len(desired["rules"]) else MISSING
            old = current_rules[index] if index < len(current_rules) else MISSING
            path = f"firewall.rule[{index}]"
            if old is MISSING:
                changes.append(Change(path, OP_ADD, None, new))
            elif new is MISSING:
                changes.append(Change(path, OP_REMOVE, old, None))
            elif new != old:
                changes.append(Change(path, OP_CHANGE, old, new))

    if "aliases" in desired:
        _diff_aliases(changes, desired["aliases"], current.get("aliases", {}))
    if "ipsets" in desired:
        _diff_ipsets(changes, desired["ipsets"], current.get("ipsets", {}))


def _diff_aliases(
    changes: list[Change], desired: Mapping[str, Mapping[str, Any]], current: Mapping[str, Any]
) -> None:
    for key, alias in desired.items():
        old = current.get(key)
        path = f"firewall.alias[{alias['name']}]"
        if old is None:
            changes.append(Change(path, OP_ADD, None, dict(alias)))
        else:
            for field_name in ("cidr", "comment"):
                _compare(changes, f"{path}.{field_name}", alias.get(field_name, ""), old.get(field_name, ""))
    for key, old in current.items():
        if key not in desired:
            changes.append(Change(f"firewall.alias[{old['name']}]", OP_REMOVE, dict(old), None))


def _diff_ipsets(
    changes: list[Change], desired: Mapping[str, Mapping[str, Any]], current: Mapping[str, Any]
) -> None:
    for key, ipset in desired.items():
        old = current.get(key)
        path = f"firewall.ipset[{ipset['name']}]"
        if old is None:
            changes.append(Change(path, OP_ADD, None, copy.deepcopy(ipset)))
            continue
        _compare(changes, f"{path}.comment", ipset.get("comment", ""), old.get("comment", ""))
        new_entries = {entry["cidr"]: entry for entry in ipset["entries"]}
        old_entries = {entry["cidr"]: entry for entry in old["entries"]}
        for cidr, entry in new_entries.items():
            entry_path = f"{path}.entry[{cidr}]"
            if cidr not in old_entries:
                changes.append(Change(entry_path, OP_ADD, None, dict(entry)))
            elif entry != old_entries[cidr]:
                changes.append(Change(entry_path, OP_CHANGE, old_entries[cidr], dict(entry)))
        for cidr, entry in old_entries.items():
            if cidr not in new_entries:
                changes.append(Change(f"{path}.entry[{cidr}]", OP_REMOVE, dict(entry), None))
    for key, old in current.items():
        if key not in desired:
            changes.append(Change(f"firewall.ipset[{old['name']}]", OP_REMOVE, copy.deepcopy(old), None))


def touched_options(changes: list[Change]) -> set[str]:
    """The top-level options (``rootfs``, ``network``, ...) that the changes touch."""
    return {re.split(r"[.\[]", change.path, maxsplit=1)[0] for change in changes}


def reboot_note(path: str) -> str | None:
    """What applying a change to ``path`` needs of a running CT, or None if it applies live."""
    option = re.split(r"[.\[]", path, maxsplit=1)[0]
    if option == "unprivileged":
        return RECREATE_NOTE
    if option in _VOLUME_OPTIONS and path.endswith(".size"):
        return None
    return REBOOT_NOTE if option in _REBOOT_OPTIONS else None
