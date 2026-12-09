"""The CT options, in one place: their HCL names, API names, kinds, defaults and reset values.

Every option of the configuration is an ``Option``, in the order the documentation
(``configs/ct.hcl``) and the error messages list them. Read from here:

- ``ct_validation``: which keys a block allows (the value rules stay there);
- ``ct_model``: what Proxmox assumes for a missing option, what an option the configuration
  leaves out is reset to, which options only matter at creation, which need a reboot, and how
  ``config_from_api`` reads an option back;
- ``ct_params``: the API name of each option, and the API parameters a step may contain.

This module imports nothing from the rest of the package.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

MISSING: Any = object()  # no default: Proxmox assumes nothing for a missing option
SAME: Any = object()  # reset to the default
NEVER: Any = object()  # never reset: cannot change after creation, or says which CT is meant


class Kind(StrEnum):
    TEXT = "text"
    BOOL = "bool"
    INT = "int"
    NUMBER = "number"  # int or float
    LIST = "list"
    MAP = "map"
    BLOCK = "block"  # a single block, compared option by option
    ITEMS = "items"  # labelled or repeated blocks, compared item by item
    SECTION = "section"  # a block with rules of its own (firewall, lxc, bootstrap)


@dataclass(frozen=True, slots=True)
class Option:
    name: str  # in the configuration (HCL) and in canonical form
    kind: Kind
    api: str | None = None  # the name in the API's config (None: not an API option of its own)
    default: Any = MISSING  # what Proxmox assumes when the option is not set
    reset: Any = SAME  # what an existing CT's option is set back to when the file leaves it out; None: removed
    create_only: bool = False  # only used when the CT is created
    reboot: bool = False  # a running CT only picks up a change after a reboot
    tool: bool = False  # an option of this tool, not of the CT: never compared with the node

    @property
    def resettable(self) -> bool:
        return self.reset is not NEVER

    @property
    def reset_value(self) -> Any:
        return self.default if self.reset is SAME else self.reset


def _flag(name: str, default: Any = False, *, api: str | None = None) -> Option:
    return Option(name, Kind.BOOL, api or name, default)


def _removed(name: str, kind: Kind, api: str | None = None) -> Option:
    """An option without a default; when the file leaves it out, it is removed."""
    return Option(name, kind, api or name, reset=None)


def _create(name: str, kind: Kind, api: str | None) -> Option:
    return Option(name, kind, api, reset=NEVER, create_only=True)


def _items(name: str, *, reboot: bool = False) -> Option:
    return Option(name, Kind.ITEMS, reset=NEVER, reboot=reboot)


def _block(name: str, *, api: str | None = None, reboot: bool = False) -> Option:
    return Option(name, Kind.BLOCK, api, reset=NEVER, reboot=reboot)


def _kept(name: str, kind: Kind, api: str | None = None) -> Option:
    """An option that is never reset (and has no default)."""
    return Option(name, kind, api, reset=NEVER)


def names(options: Iterable[Option]) -> tuple[str, ...]:
    return tuple(option.name for option in options)


def by_name(options: Iterable[Option]) -> dict[str, Option]:
    return {option.name: option for option in options}


# --- the top level ------------------------------------------------------------------------

TOP_LEVEL: tuple[Option, ...] = (
    # identity and placement
    Option("hostname", Kind.TEXT, "hostname", reset=NEVER, reboot=True),
    _create("vmid", Kind.INT, "vmid"),
    _create("node", Kind.TEXT, None),
    _create("pool", Kind.TEXT, "pool"),
    Option("description", Kind.TEXT, "description", ""),
    Option("tags", Kind.LIST, "tags", []),
    # creation
    _create("ostemplate", Kind.TEXT, "ostemplate"),
    _create("password", Kind.TEXT, "password"),
    _create("password_env", Kind.TEXT, "password"),  # the name of a variable: read when applying
    _create("password_file", Kind.TEXT, "password"),  # a file: read when applying
    _create("ssh_public_keys", Kind.LIST, "ssh-public-keys"),
    _create("start", Kind.BOOL, "start"),
    _create("ha_managed", Kind.BOOL, "ha-managed"),
    # after applying
    Option("boot", Kind.BOOL, reset=NEVER, tool=True),
    # general behaviour
    Option("ostype", Kind.TEXT, "ostype", reset=NEVER, reboot=True),
    Option("architecture", Kind.TEXT, "arch", "amd64", NEVER, reboot=True),
    Option("unprivileged", Kind.BOOL, "unprivileged", False, NEVER),
    _flag("start_on_boot", api="onboot"),
    _flag("protection"),
    Option("template", Kind.BOOL, "template", False, NEVER),
    _flag("debug"),
    _flag("console", True),
    Option("console_mode", Kind.TEXT, "cmode", "tty", reboot=True),
    Option("tty", Kind.INT, "tty", 2, reboot=True),
    Option("entrypoint", Kind.TEXT, "entrypoint", "/sbin/init", None, reboot=True),
    Option("environment", Kind.MAP, "env", {}, reboot=True),
    _removed("hookscript", Kind.TEXT),
    Option("timezone", Kind.TEXT, "timezone", reset=None, reboot=True),
    # blocks
    _block("features", api="features", reboot=True),
    _block("cpu"),
    _block("memory"),
    _block("startup", api="startup"),
    _block("rootfs", api="rootfs", reboot=True),
    _items("mount_point", reboot=True),
    _items("devices"),  # shorthand of `device`: paths without options
    _items("device", reboot=True),
    _block("dns", reboot=True),
    _items("network"),
    Option("firewall", Kind.SECTION, reset=NEVER),
    Option("lxc", Kind.SECTION, reset=NEVER, reboot=True),
    Option("bootstrap", Kind.SECTION, reset=NEVER, tool=True),
)

# --- the blocks ---------------------------------------------------------------------------

FEATURES: tuple[Option, ...] = (
    *(_flag(name) for name in ("force_rw_sys", "fuse", "keyctl", "mknod", "nesting")),
    Option("mount", Kind.LIST, "mount", []),
)
CPU: tuple[Option, ...] = (
    _removed("cores", Kind.NUMBER),
    Option("limit", Kind.NUMBER, "cpulimit", 0),
    _removed("units", Kind.NUMBER, "cpuunits"),
)
MEMORY: tuple[Option, ...] = (
    Option("dedicated", Kind.INT, "memory", 512),
    Option("swap", Kind.INT, "swap", 512),
)
STARTUP: tuple[Option, ...] = tuple(_removed(name, Kind.INT) for name in ("order", "up", "down"))
DNS: tuple[Option, ...] = (
    _removed("domain", Kind.LIST, "searchdomain"),  # one name is written as a string
    _removed("servers", Kind.LIST, "nameserver"),
)
VOLUME: tuple[Option, ...] = (
    _kept("volume", Kind.TEXT),  # where the disk is: never reset
    _kept("storage", Kind.TEXT),
    _kept("size", Kind.TEXT),
    _removed("acl", Kind.BOOL),
    _removed("idmap", Kind.TEXT),
    _removed("mount_options", Kind.LIST, "mountoptions"),
    _flag("quota"),
    _flag("replicate", True),
    _flag("read_only", api="ro"),
    _flag("shared"),
)
ROOTFS = VOLUME
MOUNT_POINT: tuple[Option, ...] = (*VOLUME, _flag("backup"), _flag("keepattrs"))
DEVICE: tuple[Option, ...] = (
    _flag("deny_write", api="deny-write"),
    _removed("gid", Kind.INT),
    _removed("mode", Kind.TEXT),
    _removed("uid", Kind.INT),
)
NETWORK: tuple[Option, ...] = (
    _kept("name", Kind.TEXT, "name"),  # which interface it is: never reset
    Option("type", Kind.TEXT, "type", "veth", NEVER),
    _kept("bridge", Kind.TEXT, "bridge"),
    _flag("firewall"),
    _kept("mac_address", Kind.TEXT, "hwaddr"),
    _removed("mtu", Kind.INT),
    _removed("ip", Kind.TEXT),
    _removed("gateway", Kind.TEXT, "gw"),
    _removed("ip6", Kind.TEXT),
    _removed("gateway6", Kind.TEXT, "gw6"),
    _removed("vlan_tag", Kind.INT, "tag"),
    _removed("trunks", Kind.LIST),
    _removed("rate_limit", Kind.NUMBER, "rate"),
    _flag("link_down"),
    _flag("host_managed", api="host-managed"),
)
FIREWALL_OPTIONS: tuple[Option, ...] = (
    *(_flag(name) for name in ("enable", "radv", "dhcp", "ipfilter")),
    _flag("macfilter", True),
    _flag("ndp", True),
    Option("log_level_in", Kind.TEXT, "log_level_in", "nolog"),
    Option("log_level_out", Kind.TEXT, "log_level_out", "nolog"),
    _removed("policy_in", Kind.TEXT),
    _removed("policy_out", Kind.TEXT),
)
FIREWALL: tuple[Option, ...] = (*FIREWALL_OPTIONS, *(_items(name) for name in ("rule", "alias", "ipset")))

# Blocks of their own rules: only their keys are kept here.
RULE = (
    "type",
    "action",
    "iface",
    "enable",
    "comment",
    "log",
    "ipversion",
    "proto",
    "macro",
    "source",
    "sport",
    "dest",
    "dport",
    "icmp_type",
)
GROUP_RULE = ("type", "action", "iface", "enable", "comment")
ALIAS = ("cidr", "comment")
IPSET = ("comment", "entry")
IPSET_ENTRY = ("cidr", "nomatch", "comment")
LXC = ("cgroup2",)
CGROUP2 = ("devices_allow", "devices_deny")
BOOTSTRAP_SCRIPTS = ("chroot", "boot")
BOOTSTRAP = (*BOOTSTRAP_SCRIPTS, "variables", "timeout", "internet")
INTERNET = ("check", "host", "timeout")

# The options of each block, by the block's name.
BLOCKS: dict[str, tuple[Option, ...]] = {
    "features": FEATURES,
    "cpu": CPU,
    "memory": MEMORY,
    "startup": STARTUP,
    "dns": DNS,
    "rootfs": ROOTFS,
    "mount_point": MOUNT_POINT,
    "device": DEVICE,
    "network": NETWORK,
    "firewall": FIREWALL,
}
