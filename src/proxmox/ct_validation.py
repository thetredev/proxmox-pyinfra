"""Sanity checks for a parsed CT definition (the dict returned by ``load_ct_config``).

The schema covers the container options that Proxmox VE lets you set in the web UI and with
``pct`` (create and set), plus the container's firewall options, rules, aliases and IP sets.
Option names follow Proxmox with a few readability changes (``start_on_boot`` for ``onboot``,
``architecture`` for ``arch``, ``read_only`` for ``ro``, ...). The value rules come from the
Proxmox VE API schema and the ``pve-container``, ``pve-common`` and ``pve-firewall`` sources.

Values that are present are checked; options are optional unless stated otherwise. Unknown
options are rejected so that typos do not pass silently. Internal state that Proxmox manages
itself (``lock``, ``unused[n]``, snapshots, ``digest``, ``pos``) is not part of the schema.
"""

import ipaddress
import re
from collections.abc import Mapping
from typing import Any

from proxmox import schema
from proxmox.config import ConfigError
from proxmox.ct_raw import is_device_entry
from proxmox.pve_firewall_data import (
    ICMP_TYPE_NAMES,
    ICMPV6_TYPE_NAMES,
    MACRO_NAMES,
    PROTOCOL_NAMES,
    PROTOCOL_NUMBERS,
    SERVICE_NAMES,
)
from proxmox.scalars import OPERATOR, PLAIN, apply_operator
from proxmox.schema import Kind

OSTYPES = frozenset(
    {
        "alpine",
        "archlinux",
        "centos",
        "debian",
        "devuan",
        "fedora",
        "gentoo",
        "nixos",
        "opensuse",
        "ubuntu",
        "unmanaged",
    }
)
ARCHITECTURES = frozenset({"amd64", "arm64", "armhf", "i386", "riscv32", "riscv64"})
CONSOLE_MODES = frozenset({"shell", "console", "tty"})
MOUNT_OPTIONS = frozenset({"discard", "lazytime", "noatime", "nodev", "noexec", "nosuid"})
NETWORK_TYPES = frozenset({"veth"})
LOG_LEVELS = frozenset({"emerg", "alert", "crit", "err", "warning", "notice", "info", "debug", "nolog"})
POLICIES = frozenset({"ACCEPT", "REJECT", "DROP"})
RULE_TYPES = ("in", "out", "group")
RULE_ACTIONS = ("ACCEPT", "DROP", "REJECT")
# Protocols for which the Proxmox firewall accepts ports (names and numbers): udp, udplite, tcp,
# dccp and sctp.
PROTOCOLS_WITH_PORTS = frozenset({"udp", "17", "udplite", "136", "tcp", "6", "dccp", "33", "sctp", "132"})
# Protocols that fix the IP version of a rule.
_IP_VERSION_BY_PROTO = {"icmp": 4, "icmpv6": 6, "ipv6-icmp": 6}
# ICMP type names accepted by ``icmp_type``, by protocol.
_ICMP_TYPES_BY_PROTO = {
    "icmp": ICMP_TYPE_NAMES,
    "icmpv6": ICMPV6_TYPE_NAMES,
    "ipv6-icmp": ICMPV6_TYPE_NAMES,
}
_MACROS_BY_LOWERCASE = {name.lower(): name for name in MACRO_NAMES}

# The keys each block allows come from the schema (proxmox.schema), in its order.
_TOP_LEVEL_KEYS = schema.names(schema.TOP_LEVEL)
_BOOLEAN_OPTIONS = schema.names(option for option in schema.TOP_LEVEL if option.kind is Kind.BOOL)
_FEATURE_FLAGS = schema.names(option for option in schema.FEATURES if option.kind is Kind.BOOL)
_FEATURES_KEYS = schema.names(schema.FEATURES)
_CPU_KEYS = schema.names(schema.CPU)
_MEMORY_KEYS = schema.names(schema.MEMORY)
_STARTUP_KEYS = schema.names(schema.STARTUP)
_VOLUME_KEYS = schema.names(schema.VOLUME)
_VOLUME_FLAGS = schema.names(option for option in schema.VOLUME if option.kind is Kind.BOOL)
_ROOTFS_KEYS = schema.names(schema.ROOTFS)
_MOUNT_POINT_KEYS = schema.names(schema.MOUNT_POINT)
_DEVICE_KEYS = schema.names(schema.DEVICE)
_DNS_KEYS = schema.names(schema.DNS)
_NETWORK_KEYS = schema.names(schema.NETWORK)
_NETWORK_FLAGS = schema.names(option for option in schema.NETWORK if option.kind is Kind.BOOL)
_FIREWALL_FLAGS = schema.names(option for option in schema.FIREWALL_OPTIONS if option.kind is Kind.BOOL)
_FIREWALL_KEYS = schema.names(schema.FIREWALL)
_ALIAS_KEYS = schema.ALIAS
_IPSET_KEYS = schema.IPSET
_IPSET_ENTRY_KEYS = schema.IPSET_ENTRY
_RULE_KEYS = schema.RULE
_GROUP_RULE_KEYS = schema.GROUP_RULE
_BOOTSTRAP_SCRIPT_KEYS = schema.BOOTSTRAP_SCRIPTS
_BOOTSTRAP_KEYS = schema.BOOTSTRAP
_INTERNET_KEYS = schema.INTERNET
_MAX_INTERNET_TIMEOUT = 86400  # seconds
MAX_SCRIPT_TIMEOUT = 86400  # seconds a bootstrap script may be given
VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# `{{ NAME }}` in a bootstrap script; `\{{ NAME }}` (group 1) is the literal text `{{ NAME }}`. An operator
# after the name (group 3: | > ' ", with chomping and indentation indicators; group 4: the word plain) reads
# the value in one of YAML's multiline scalar styles, see `scalars`
PLACEHOLDER = re.compile(
    r"(\\)?\{\{\s*([A-Za-z_][A-Za-z0-9_]*)(?:\s*(" + OPERATOR + r")|\s+(" + PLAIN + r")\b)?\s*\}\}"
)
_LXC_KEYS = schema.LXC
_CGROUP2_KEYS = schema.CGROUP2

_MAX_DESCRIPTION_LENGTH = 8192
_MIN_VMID, _MAX_VMID = 100, 999999999
MIN_VMID, MAX_VMID = _MIN_VMID, _MAX_VMID  # the IDs Proxmox allows (also for --id)
_MIN_PASSWORD_LENGTH = 5
# One way to give the root password: in the file, or where to read it when the plan is applied.
PASSWORD_KEYS = ("password", "password_env", "password_file")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MAX_OSTEMPLATE_LENGTH = 255
_MAX_TTY = 6
_MIN_CORES, _MAX_CORES = 1, 8192
_MAX_CPU_LIMIT = 8192
_MAX_CPU_UNITS = 500000
_MIN_MEMORY = 16  # MiB
_MAX_DEVICES = 256
_MAX_NETWORKS = 32  # net0 .. net31
_MIN_MTU, _MAX_MTU = 64, 65535
_MIN_VLAN, _MAX_VLAN = 1, 4094
_MAX_PORT = 65535
_MAX_PORT_NUMBERS = 15  # in a dport list; a range counts as two
_MAX_DOMAIN_LENGTH = 253
_MAX_DEST_LENGTH = 512
_MAX_ALIAS_LENGTH = 64

_DOMAIN_LABEL = re.compile(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
DOMAIN_LABEL = _DOMAIN_LABEL  # a node name (and one label of a host name)
_STORAGE_ID = re.compile(r"[A-Za-z][A-Za-z0-9._-]*[A-Za-z0-9]")
_VOLUME_ID = re.compile(r"[A-Za-z][A-Za-z0-9._-]*[A-Za-z0-9]:[^\s,]+")
# Container templates on a storage: <storage>:vztmpl/<file>; Proxmox accepts .tar and
# .tar.{gz,xz,zst,bz2} there. Template paths are unpacked by file name suffix, which also knows lzo.
_TEMPLATE_VOLUME = re.compile(r"[A-Za-z][A-Za-z0-9._-]*[A-Za-z0-9]:vztmpl/[^/\s,]+(?:\.tar|\.tar\.(?:gz|xz|zst|bz2))")
_TEMPLATE_PATH = re.compile(r"/[^\n]*\.tar(?:\.(?:gz|bz2|xz|lzo|zst))?")
_BACKUP_VOLUME = re.compile(r"[A-Za-z][A-Za-z0-9._-]*[A-Za-z0-9]:backup/.+")
_BAD_PATH_SEQUENCE = re.compile(r"/\.\.?/|/\.\.?$|^\.\./")  # Proxmox: no /./, /../ or trailing /..
_SIZE = re.compile(r"([0-9]+(?:\.[0-9]+)?)[KMGT]?")
_INTERFACE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,15}")
_PVE_IFACE = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,20}(?:[:.][0-9]+)?")
_MAC_ADDRESS = re.compile(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}")
_PATH_CHARS = re.compile(r"[^\s,\x00]+")
_ENTRYPOINT = re.compile(r"[^\x00-\x08\x0a-\x1f\x7f]+")
# A host name or address to ping: never something that looks like an option (``-f``).
PING_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,252}")
_ENV_NAME = re.compile(r"[A-Za-z0-9_]+")
_ENV_VALUE = re.compile(r"[^\x00-\x08\x0a-\x1f\x7f]*")
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_+.-]*")
_TIMEZONE = re.compile(r"[A-Za-z]+(?:/[A-Za-z0-9_+-]+)+")
_POOL_ID = re.compile(r"[A-Za-z0-9._-]+")
_SSH_PUBLIC_KEY = re.compile(
    r"(?:ssh-rsa|ssh-dss|ssh-ed25519|ecdsa-sha2-nistp(?:256|384|521)"
    r"|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)"
    r" [A-Za-z0-9+/]+={0,3}(?: [^\r\n]*)?"
)
_IDMAP = re.compile(r"passthrough|[ug]:[0-9]+:[0-9]+:[1-9][0-9]*(?:;[ug]:[0-9]+:[0-9]+:[1-9][0-9]*)*")
_DEVICE_MODE = re.compile(r"0[0-7]{3}")
_FILESYSTEM_TYPE = re.compile(r"[A-Za-z0-9_]+")
# Proxmox API schema for security groups: pattern [A-Za-z][A-Za-z0-9\-\_]+, 2-18 characters.
_GROUP_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,17}")
# Firewall alias and IP set names: [A-Za-z][A-Za-z0-9\-\_]+, 2-64 characters.
_FIREWALL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,63}")
_NETWORK_LABEL = re.compile(r"net(0|[1-9][0-9]*)")
# Firewall aliases and IP sets as referenced from rules, optionally scoped.
# A reference to a firewall alias: [dc/|guest/]name. IP addresses never match (digits or ':' first).
ALIAS_REFERENCE = re.compile(r"(?:(?P<scope>dc|guest)/)?(?P<name>[A-Za-z][A-Za-z0-9_-]+)")
_ALIAS = ALIAS_REFERENCE
_IPSET = re.compile(r"\+(?:guest/|dc/|sdn/)?[A-Za-z][A-Za-z0-9_-]+")
_PORT_NUMBER = re.compile(r"[0-9]+")
_PORT_RANGE = re.compile(r"([0-9]+):([0-9]+)")
_PREFIX_LENGTH = re.compile(r"[0-9]{1,3}")
# A device cgroup rule as LXC takes it: "a" (all devices) or "<c|b> <major>:<minor> <rwm>".
_CGROUP_DEVICE_RULE = re.compile(r"a|[cb] (?:\*|[0-9]+):(?:\*|[0-9]+) [rwm]{1,3}")


def validate_ct_config(data: Mapping[str, Any]) -> None:
    """Validate a parsed CT definition.

    Raises:
        ConfigError: describing the first problem found.
    """
    _check_keys("config", data, _TOP_LEVEL_KEYS)
    _validate_scalars(data)
    _validate_creation_options(data)
    _validate_features(data)
    _validate_cpu(data)
    _validate_memory(data)
    _validate_startup(data)
    _validate_rootfs(data)
    _validate_mount_points(data)
    _validate_devices(data)
    _validate_dns(data)
    networks = _validate_networks(data)
    _validate_firewall(data, networks)
    _validate_lxc(data)
    _validate_bootstrap(data)


# --- generic helpers -------------------------------------------------------------------


def _check_keys(where: str, mapping: Mapping[str, Any], allowed: tuple[str, ...]) -> None:
    unknown = sorted(set(mapping) - set(allowed))
    if unknown:
        raise ConfigError(f"{where}: unknown option(s): {', '.join(unknown)} (allowed: {', '.join(allowed)})")


def _single_block(data: Mapping[str, Any], name: str, allowed: tuple[str, ...]) -> dict[str, Any] | None:
    """Return the body of the optional, unlabelled block ``name`` (at most one)."""
    if name not in data:
        return None
    blocks = data[name]
    if not isinstance(blocks, list) or not all(isinstance(block, dict) for block in blocks):
        raise ConfigError(f"{name} must be a block: {name} {{ ... }}")
    if len(blocks) > 1:
        raise ConfigError(f"only one {name} block is allowed")
    (block,) = blocks
    _check_keys(name, block, allowed)
    return block


def _repeated_blocks(data: Mapping[str, Any], name: str) -> list[dict[str, Any]]:
    """Return the bodies of all unlabelled ``name { ... }`` blocks, in order."""
    blocks = data.get(name, [])
    if not isinstance(blocks, list) or not all(isinstance(block, dict) for block in blocks):
        raise ConfigError(f"{name} must be a block: {name} {{ ... }}")
    return blocks


def _labeled_blocks(data: Mapping[str, Any], name: str) -> dict[str, dict[str, Any]]:
    """Return the bodies of all ``name "label" { ... }`` blocks, keyed by label."""
    hint = f'{name} must be a labelled block: {name} "label" {{ ... }}'
    blocks = data.get(name, [])
    if not isinstance(blocks, list):
        raise ConfigError(hint)

    result: dict[str, dict[str, Any]] = {}
    for block in blocks:
        if not isinstance(block, dict) or len(block) != 1:
            raise ConfigError(hint)
        ((label, body),) = block.items()
        if not isinstance(body, dict):
            raise ConfigError(hint)
        if label in result:
            raise ConfigError(f'duplicate {name} "{label}"')
        result[label] = body
    return result


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_bool(where: str, key: str, value: Any) -> None:
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: {key} must be true or false, got {value!r}")


def _check_flags(where: str, block: Mapping[str, Any], keys: tuple[str, ...]) -> None:
    for key in keys:
        if key in block:
            _check_bool(where, key, block[key])


def _check_int(where: str, key: str, value: Any, *, minimum: int, maximum: int | None = None) -> None:
    if not _is_int(value) or value < minimum or (maximum is not None and value > maximum):
        bounds = f"at least {minimum}" if maximum is None else f"between {minimum} and {maximum}"
        raise ConfigError(f"{where}: {key} must be an integer {bounds}, got {value!r}")


def _check_number(where: str, key: str, value: Any, *, minimum: float, maximum: float) -> None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not minimum <= value <= maximum:
        raise ConfigError(f"{where}: {key} must be a number between {minimum:g} and {maximum:g}, got {value!r}")


def _check_str(where: str, key: str, value: Any) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{where}: {key} must be a string, got {value!r}")
    return value


def _check_pattern(where: str, key: str, value: Any, pattern: re.Pattern[str], hint: str) -> str:
    text = _check_str(where, key, value)
    if not pattern.fullmatch(text):
        raise ConfigError(f"{where}: {key} must be {hint}, got {text!r}")
    return text


def _check_choice(where: str, key: str, value: Any, choices: Any) -> None:
    if not isinstance(value, str) or value not in choices:
        allowed = ", ".join(sorted(choices))
        raise ConfigError(f"{where}: {key} must be one of {allowed}, got {value!r}")


def _check_str_list(where: str, key: str, value: Any, *, unique: bool = True) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{where}: {key} must be a list of strings, got {value!r}")
    if unique and len(set(value)) != len(value):
        raise ConfigError(f"{where}: {key} must not contain duplicates, got {value!r}")
    return value


def _check_comment(where: str, value: Any) -> None:
    comment = _check_str(where, "comment", value)
    if "\n" in comment or "\r" in comment:
        raise ConfigError(f"{where}: comment must not contain a line break, got {comment!r}")


def _require(where: str, block: Mapping[str, Any], *keys: str) -> None:
    for key in keys:
        if key not in block:
            raise ConfigError(f"{where}: {key} is required")


def _is_clean_absolute_path(path: str) -> bool:
    """True if ``path`` is absolute, without empty, ``.`` or ``..`` parts or spaces/commas."""
    if not path.startswith("/") or path.endswith("/") or not _PATH_CHARS.fullmatch(path):
        return False
    return all(part not in ("", ".", "..") for part in path[1:].split("/"))


# --- top-level options -----------------------------------------------------------------


def _validate_scalars(data: Mapping[str, Any]) -> None:
    if "hostname" in data:
        validate_hostname(data["hostname"])
    if "ostype" in data:
        _check_choice("config", "ostype", data["ostype"], OSTYPES)
    if "architecture" in data:
        _check_choice("config", "architecture", data["architecture"], ARCHITECTURES)
    _check_flags("config", data, _BOOLEAN_OPTIONS)
    if "description" in data:
        description = _check_str("config", "description", data["description"])
        if len(description) > _MAX_DESCRIPTION_LENGTH:
            raise ConfigError(
                f"config: description must be at most {_MAX_DESCRIPTION_LENGTH} characters, got {len(description)}"
            )
    if "console_mode" in data:
        _check_choice("config", "console_mode", data["console_mode"], CONSOLE_MODES)
    if "tty" in data:
        _check_int("config", "tty", data["tty"], minimum=0, maximum=_MAX_TTY)
    if "entrypoint" in data:
        _check_pattern(
            "config",
            "entrypoint",
            data["entrypoint"],
            _ENTRYPOINT,
            "a non-empty command without control characters",
        )
    if "environment" in data:
        _validate_environment(data["environment"])
    if "hookscript" in data:
        _check_volume_id("config", "hookscript", data["hookscript"])
    if "timezone" in data:
        _validate_timezone(data["timezone"])
    if "tags" in data:
        for tag in _check_str_list("config", "tags", data["tags"]):
            _check_pattern("config", "tags entry", tag, _TAG, "letters, digits, '_', '+', '.' or '-'")


def validate_hostname(value: Any) -> None:
    hostname = _check_str("config", "hostname", value)
    labels = hostname.split(".")
    if len(hostname) > _MAX_DOMAIN_LENGTH or not all(_DOMAIN_LABEL.fullmatch(x) for x in labels):
        raise ConfigError(
            f"config: hostname must consist of letters, digits and hyphens "
            f"(dot-separated labels of at most 63 characters), got {value!r}"
        )


def _validate_environment(value: Any) -> None:
    if not isinstance(value, dict):
        raise ConfigError(
            f'config: environment must be a map of variable names to values, like {{ LANG = "C" }}, got {value!r}'
        )
    for name, item in value.items():
        if not isinstance(name, str) or not _ENV_NAME.fullmatch(name):
            raise ConfigError(f"environment: variable names must be letters, digits or '_', got {name!r}")
        if not isinstance(item, str) or not _ENV_VALUE.fullmatch(item):
            raise ConfigError(f"environment: value of {name} must be a string without control characters, got {item!r}")


def _validate_timezone(value: Any) -> None:
    timezone = _check_str("config", "timezone", value)
    # Proxmox accepts "host", "UTC" or a zone listed in /usr/share/zoneinfo/zone.tab; the zone
    # list is not available here, so only the form (Area/Location) is checked.
    if timezone not in ("host", "UTC") and not _TIMEZONE.fullmatch(timezone):
        raise ConfigError(f"config: timezone must be host, UTC or a zone like Europe/Berlin, got {timezone!r}")


def _check_volume_id(where: str, key: str, value: Any) -> str:
    return _check_pattern(where, key, value, _VOLUME_ID, "a volume ID like local:snippets/hook.pl")


def _validate_creation_options(data: Mapping[str, Any]) -> None:
    """Options used when the container is created (and for placement)."""
    if "vmid" in data:
        _check_int("config", "vmid", data["vmid"], minimum=_MIN_VMID, maximum=_MAX_VMID)
    if "node" in data:
        _check_pattern("config", "node", data["node"], _DOMAIN_LABEL, "a node name (letters, digits, '-')")
    if "pool" in data:
        _check_pattern("config", "pool", data["pool"], _POOL_ID, "a pool ID (letters, digits, '.', '_', '-')")
    if "ostemplate" in data:
        _validate_ostemplate(data["ostemplate"])
    given = [key for key in PASSWORD_KEYS if key in data]
    if len(given) > 1:
        raise ConfigError(f"config: set only one of {', '.join(given)} (they are three ways to give the same password)")
    if "password" in data:
        password = _check_str("config", "password", data["password"])
        if len(password) < _MIN_PASSWORD_LENGTH:
            raise ConfigError(f"config: password must be at least {_MIN_PASSWORD_LENGTH} characters long")
    if "password_env" in data:
        _check_pattern("config", "password_env", data["password_env"], ENV_NAME, "an environment variable name")
    if "password_file" in data:
        path = _check_str("config", "password_file", data["password_file"])
        if not (path.startswith("/") or path.startswith("~/")) or "\n" in path:
            raise ConfigError(f"config: password_file must be an absolute path (or start with ~/), got {path!r}")
    if "ssh_public_keys" in data:
        for key in _check_str_list("config", "ssh_public_keys", data["ssh_public_keys"]):
            if not _SSH_PUBLIC_KEY.fullmatch(key):
                raise ConfigError(
                    f"config: ssh_public_keys entries must be single-line OpenSSH public keys "
                    f"like 'ssh-ed25519 AAAA... comment', got {key!r}"
                )


def _validate_ostemplate(value: Any) -> None:
    """Check ``ostemplate``, the second argument of ``pct create``.

    Proxmox accepts a template volume (``storage:vztmpl/<file>``) or, for root, an absolute path
    to a template archive. Backups (``storage:backup/...``) and ``-`` (stdin) are only for
    restoring, which this schema does not cover.
    """
    template = _check_str("config", "ostemplate", value)
    expected = (
        f"config: ostemplate must be a template volume like "
        f"local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst, or an absolute path to a template "
        f"archive (.tar, .tar.gz, .tar.xz, .tar.zst or .tar.bz2; at most "
        f"{_MAX_OSTEMPLATE_LENGTH} characters)"
    )
    if len(template) > _MAX_OSTEMPLATE_LENGTH:
        raise ConfigError(f"{expected}, got {len(template)} characters")

    if template.startswith("/"):
        # Compression is derived from the file name; lzo is only known for plain paths.
        is_archive = _TEMPLATE_PATH.fullmatch(template) is not None
        if not is_archive or "\x00" in template:
            raise ConfigError(f"{expected}, got {template!r}")
        return

    if template == "-":
        raise ConfigError(f"{expected}; '-' (read from stdin) is only for restoring, got '-'")
    if _BACKUP_VOLUME.fullmatch(template):
        raise ConfigError(f"{expected}; {template!r} is a backup, and restoring from a backup is not supported")
    if not _TEMPLATE_VOLUME.fullmatch(template):
        raise ConfigError(f"{expected}, got {template!r}")


# --- blocks ----------------------------------------------------------------------------


def _validate_features(data: Mapping[str, Any]) -> None:
    block = _single_block(data, "features", _FEATURES_KEYS)
    if not block:
        return
    _check_flags("features", block, _FEATURE_FLAGS)
    if "mount" in block:
        for fstype in _check_str_list("features", "mount", block["mount"]):
            _check_pattern("features", "mount entry", fstype, _FILESYSTEM_TYPE, "a file system type like nfs")


def _validate_cpu(data: Mapping[str, Any]) -> None:
    block = _single_block(data, "cpu", _CPU_KEYS)
    if not block:
        return
    if "cores" in block:
        _check_int("cpu", "cores", block["cores"], minimum=_MIN_CORES, maximum=_MAX_CORES)
    if "limit" in block:
        _check_number("cpu", "limit", block["limit"], minimum=0, maximum=_MAX_CPU_LIMIT)
    if "units" in block:
        _check_int("cpu", "units", block["units"], minimum=0, maximum=_MAX_CPU_UNITS)


def _validate_memory(data: Mapping[str, Any]) -> None:
    block = _single_block(data, "memory", _MEMORY_KEYS)
    if not block:
        return
    if "dedicated" in block:
        _check_int("memory", "dedicated", block["dedicated"], minimum=_MIN_MEMORY)
    if "swap" in block:
        _check_int("memory", "swap", block["swap"], minimum=0)


def _validate_startup(data: Mapping[str, Any]) -> None:
    block = _single_block(data, "startup", _STARTUP_KEYS)
    for key in _STARTUP_KEYS:
        if block and key in block:
            _check_int("startup", key, block[key], minimum=0)


def _validate_rootfs(data: Mapping[str, Any]) -> None:
    block = _single_block(data, "rootfs", _ROOTFS_KEYS)
    if block is not None:
        _validate_volume("rootfs", block)


def _validate_mount_points(data: Mapping[str, Any]) -> None:
    for path, block in _labeled_blocks(data, "mount_point").items():
        where = f'mount_point "{path}"'
        if path == "/" or not _is_clean_absolute_path(path):
            raise ConfigError(
                f"mount_point: label must be an absolute path such as /srv "
                f"(no '..', empty parts, trailing '/', spaces or commas), got {path!r}"
            )
        _check_keys(where, block, _MOUNT_POINT_KEYS)
        _validate_volume(where, block)
        _check_flags(where, block, ("backup", "keepattrs"))


def _validate_volume(where: str, volume: Mapping[str, Any]) -> None:
    """Check a rootfs or mount point.

    ``storage`` and ``size`` (allocate a new volume) or ``volume`` (use an existing volume or
    bind-mount a host directory). That one of them is given is only needed when a volume is
    created, so it is checked when planning, not here.
    """
    if "volume" in volume:
        if "storage" in volume:
            raise ConfigError(
                f"{where}: volume cannot be combined with storage; use storage and size to "
                f"create a new volume, or volume to use an existing one"
            )
        _validate_volume_reference(where, volume["volume"])
    elif "storage" in volume:
        storage = _check_str(where, "storage", volume["storage"])
        if not _STORAGE_ID.fullmatch(storage):
            raise ConfigError(f"{where}: storage must be a storage ID like local-lvm, got {storage!r}")

    if "size" in volume:
        size = _check_str(where, "size", volume["size"])
        match = _SIZE.fullmatch(size)
        if not match or float(match.group(1)) <= 0:
            raise ConfigError(f"{where}: size must be a positive size like 8G or 512M, got {size!r}")

    _check_flags(where, volume, _VOLUME_FLAGS)
    if "idmap" in volume:
        _check_pattern(
            where,
            "idmap",
            volume["idmap"],
            _IDMAP,
            "passthrough or type:container:disk:range-size entries separated by ';' (like u:1000:100000:1)",
        )
    if "mount_options" in volume:
        _validate_mount_options(where, volume["mount_options"])


def _validate_volume_reference(where: str, value: Any) -> None:
    text = _check_str(where, "volume", value)
    is_volume = _VOLUME_ID.fullmatch(text)
    is_host_path = text.startswith("/") and _PATH_CHARS.fullmatch(text)
    if _BAD_PATH_SEQUENCE.search(text) or not (is_volume or is_host_path):
        raise ConfigError(
            f"{where}: volume must be a volume ID like local-lvm:subvol-100-disk-0 or an "
            f"absolute host path (no '..' parts), got {text!r}"
        )


def _validate_mount_options(where: str, value: Any) -> None:
    if not isinstance(value, list) or not all(isinstance(option, str) for option in value):
        raise ConfigError(f"{where}: mount_options must be a list of strings, got {value!r}")
    for option in value:
        _check_choice(where, "mount_options entry", option, MOUNT_OPTIONS)
    if len(set(value)) != len(value):
        raise ConfigError(f"{where}: mount_options must not contain duplicates, got {value!r}")


def _validate_devices(data: Mapping[str, Any]) -> None:
    """Check the ``devices`` list and the ``device "<path>" { ... }`` blocks."""
    paths: list[str] = []
    if "devices" in data:
        devices = data["devices"]
        if not isinstance(devices, list):
            raise ConfigError(f"devices must be a list of /dev/... paths, got {devices!r}")
        for device in devices:
            if not _is_device_path(device):
                raise ConfigError(f"devices: expected a path like /dev/net/tun, got {device!r}")
        if len(set(devices)) != len(devices):
            raise ConfigError(f"devices must not contain duplicates, got {devices!r}")
        paths.extend(devices)

    for path, block in _labeled_blocks(data, "device").items():
        where = f'device "{path}"'
        if not _is_device_path(path):
            raise ConfigError(f"device: label must be a path like /dev/net/tun, got {path!r}")
        if path in paths:
            raise ConfigError(f"{where}: already listed in devices")
        _check_keys(where, block, _DEVICE_KEYS)
        _check_flags(where, block, ("deny_write",))
        for key in ("gid", "uid"):
            if key in block:
                _check_int(where, key, block[key], minimum=0)
        if "mode" in block:
            _check_pattern(where, "mode", block["mode"], _DEVICE_MODE, "an octal mode like 0660")
        paths.append(path)

    if len(paths) > _MAX_DEVICES:
        raise ConfigError(f"at most {_MAX_DEVICES} devices can be passed through, got {len(paths)}")


def _is_device_path(value: Any) -> bool:
    # devices are written into the CT's config file over SSH, so the path must be one it accepts
    return (
        isinstance(value, str)
        and value.startswith("/dev/")
        and _is_clean_absolute_path(value)
        and is_device_entry(value)
    )


# --- lxc -------------------------------------------------------------------------------


def _validate_lxc(data: Mapping[str, Any]) -> None:
    """Raw LXC options, i.e. the ``lxc.*`` lines of the container's config file on the node."""
    block = _single_block(data, "lxc", _LXC_KEYS)
    if block is None:
        return
    cgroup2 = _single_block(block, "cgroup2", _CGROUP2_KEYS)
    if cgroup2 is None:
        return
    for key in _CGROUP2_KEYS:
        if key in cgroup2:
            for rule in _check_str_list("lxc.cgroup2", key, cgroup2[key]):
                _check_cgroup_device_rule(f"lxc.cgroup2: {key}", rule)


def variable_text(value: Any) -> str:
    """A bootstrap variable's value as the text that replaces its placeholder (true / false for booleans)."""
    return ("true" if value else "false") if isinstance(value, bool) else str(value)


def check_variables(value: Any) -> dict[str, str]:
    """The ``bootstrap { variables }`` map (names to strings, numbers or booleans) as names to text."""
    if not isinstance(value, dict):
        raise ConfigError(f'bootstrap: variables must be a map like {{ NAME = "value" }}, got {value!r}')
    variables = {}
    for name, item in value.items():
        if not isinstance(name, str) or not VARIABLE_NAME.fullmatch(name):
            raise ConfigError(
                f"bootstrap: variable name must be letters, digits and _ (not starting with a digit), got {name!r}"
            )
        if not isinstance(item, str | int | bool) or (isinstance(item, str) and "\0" in item):
            raise ConfigError(f"bootstrap: variable {name} must be a string, number or boolean, got {item!r}")
        variables[name] = variable_text(item)
    return variables


def render_script(script: str, variables: Mapping[str, str], what: str) -> str:
    """``script`` with every ``{{ NAME }}`` replaced by the variable's value (``\\{{ NAME }}`` stays literal).

    An operator after the name reads the value in a YAML multiline style first: ``{{ NAME > }}``, ``{{ NAME |- }}``,
    ``{{ NAME plain }}``, ... (see ``scalars``). Otherwise the values are inserted as they are: quote them in the
    script where the shell needs it. Raises ConfigError for a placeholder without a variable or a bad operator.
    """

    def replace(match: re.Match[str]) -> str:
        if match.group(1):
            return match.group(0)[1:]
        name = match.group(2)
        if name not in variables:
            known = ", ".join(sorted(variables)) or "none"
            raise ConfigError(f"bootstrap: {what} uses {{{{ {name} }}}}, which is not in variables (defined: {known})")
        operator = match.group(3) or match.group(4)
        if operator is None:
            return variables[name]
        return apply_operator(variables[name], operator, f"bootstrap: {what}, {{{{ {name} {operator} }}}}")

    return PLACEHOLDER.sub(replace, script)


def _validate_bootstrap(data: Mapping[str, Any]) -> None:
    """Shell scripts that run once when the CT is created (see ``proxmox.bootstrap``)."""
    block = _single_block(data, "bootstrap", _BOOTSTRAP_KEYS)
    if block is None:
        return
    for key in _BOOTSTRAP_SCRIPT_KEYS:
        if key in block:
            for position, script in enumerate(_check_str_list("bootstrap", key, block[key], unique=False), start=1):
                if not script.strip():
                    raise ConfigError(f"bootstrap: {key} #{position} is empty")
    variables = check_variables(block["variables"]) if "variables" in block else {}
    for key in _BOOTSTRAP_SCRIPT_KEYS:
        for position, script in enumerate(block.get(key, []), start=1):
            render_script(script, variables, f"{key} #{position}")
    if "timeout" in block:
        _check_int("bootstrap", "timeout", block["timeout"], minimum=1, maximum=MAX_SCRIPT_TIMEOUT)
    internet = _single_block(block, "internet", _INTERNET_KEYS)
    if internet is None:
        return
    where = "bootstrap.internet"
    if "check" in internet:
        _check_bool(where, "check", internet["check"])
    if "host" in internet:
        _check_pattern(where, "host", internet["host"], PING_HOST, "a host name or address")
    if "timeout" in internet:
        _check_int(where, "timeout", internet["timeout"], minimum=0, maximum=_MAX_INTERNET_TIMEOUT)


def is_cgroup_device_rule(rule: Any) -> bool:
    """True for a device cgroup rule LXC accepts, e.g. ``a`` or ``c 10:200 rwm``."""
    if not isinstance(rule, str) or not _CGROUP_DEVICE_RULE.fullmatch(rule):
        return False
    access = rule.rpartition(" ")[2]
    return rule == "a" or len(set(access)) == len(access)


def _check_cgroup_device_rule(where: str, rule: str) -> None:
    if not is_cgroup_device_rule(rule):
        raise ConfigError(
            f'{where}: rule must be a device rule like "c 10:200 rwm" (type c or b, '
            f"major:minor or *, access from r, w, m), got {rule!r}"
        )


# --- dns -------------------------------------------------------------------------------


def _validate_dns(data: Mapping[str, Any]) -> None:
    block = _single_block(data, "dns", _DNS_KEYS)
    if block is None:
        return
    _validate_dns_domain(block.get("domain"))
    _validate_dns_servers(block.get("servers"))


def _validate_dns_domain(value: Any) -> None:
    """``domain`` is None, a domain name, or a list of domain names (several search domains)."""
    if value is None:
        return
    if isinstance(value, list):
        for domain in _check_str_list("dns", "domain", value):
            _check_dns_domain(domain)
        return
    if not isinstance(value, str):
        raise ConfigError(f"dns: domain must be a string, got {value!r}")
    _check_dns_domain(value)


def _check_dns_domain(value: str) -> None:
    labels = value.split(".")
    valid = (
        len(value) <= _MAX_DOMAIN_LENGTH
        and len(labels) >= 2
        and all(_DOMAIN_LABEL.fullmatch(label) for label in labels)
        and any(char.isalpha() for char in labels[-1])  # TLD, so not an IP-like string
    )
    if not valid:
        raise ConfigError(f"dns: domain must be a domain name like example.local, got {value!r}")


def _validate_dns_servers(value: Any) -> None:
    if value is None:
        return
    if not isinstance(value, list):
        raise ConfigError(f"dns: servers must be a list of IP addresses, got {value!r}")

    for server in value:
        if not isinstance(server, str):
            raise ConfigError(f"dns: server must be an IP address string, got {server!r}")
        if not _is_nameserver(server):
            raise ConfigError(f"dns: invalid IPv4 or IPv6 address {server!r}")


def _is_nameserver(server: str) -> bool:
    """An IPv4/IPv6 address; link-local IPv6 addresses (fe80:...) may carry a ``%interface``."""
    address, percent, interface = server.partition("%")
    if percent and not (address.lower().startswith("fe80:") and _PVE_IFACE.fullmatch(interface)):
        return False
    try:
        ipaddress.ip_address(address)
    except ValueError:
        return False
    return True


# --- network ---------------------------------------------------------------------------


def _validate_networks(data: Mapping[str, Any]) -> frozenset[str]:
    """Validate all network blocks and return their labels."""
    seen_names: dict[str, str] = {}
    seen_macs: dict[str, str] = {}
    networks = _labeled_blocks(data, "network")

    for label, block in networks.items():
        where = f'network "{label}"'
        match = _NETWORK_LABEL.fullmatch(label)
        if not match or int(match.group(1)) >= _MAX_NETWORKS:
            raise ConfigError(f"network: label must be net0 to net{_MAX_NETWORKS - 1}, got {label!r}")
        _check_keys(where, block, _NETWORK_KEYS)
        _require(where, block, "name", "bridge")

        name = _check_interface_name(where, "name", block["name"], "an interface name")
        if name in seen_names:
            raise ConfigError(f'{where}: name {name!r} is already used by network "{seen_names[name]}"')
        seen_names[name] = label

        _check_interface_name(where, "bridge", block["bridge"], "a bridge name like vmbr0")
        _check_flags(where, block, _NETWORK_FLAGS)
        if "type" in block:
            _check_choice(where, "type", block["type"], NETWORK_TYPES)
        if block.get("mac_address") is not None:
            mac = _validate_mac_address(where, block["mac_address"]).lower()
            if mac in seen_macs:
                raise ConfigError(
                    f'{where}: mac_address {block["mac_address"]!r} is already used by network "{seen_macs[mac]}"'
                )
            seen_macs[mac] = label
        _validate_network_addressing(where, block)
        _validate_network_limits(where, block)

    return frozenset(networks)


def _check_interface_name(where: str, key: str, value: Any, description: str) -> str:
    name = _check_str(where, key, value)
    if not _INTERFACE_NAME.fullmatch(name) or name in (".", ".."):
        raise ConfigError(f"{where}: {key} must be {description} (1-15 letters, digits, '_', '.' or '-'), got {name!r}")
    return name


def _validate_mac_address(where: str, value: Any) -> str:
    mac = _check_str(where, "mac_address", value)
    if not _MAC_ADDRESS.fullmatch(mac):
        raise ConfigError(f"{where}: mac_address must look like BC:24:11:BB:F1:46, got {mac!r}")
    if int(mac[:2], 16) & 1:
        raise ConfigError(f"{where}: mac_address must be a unicast address, got {mac!r}")
    return mac


def _validate_network_addressing(where: str, block: Mapping[str, Any]) -> None:
    """Static addressing: ``ip``/``gateway`` (IPv4) and ``ip6``/``gateway6`` (IPv6)."""
    if "ip" in block:
        _check_ip_config(where, "ip", block["ip"], version=4, keywords=("dhcp", "manual"))
    if "ip6" in block:
        _check_ip_config(where, "ip6", block["ip6"], version=6, keywords=("auto", "dhcp", "manual"))
    for key, version in (("gateway", 4), ("gateway6", 6)):
        if key in block:
            text = _check_str(where, key, block[key])
            try:  # zone IDs (fe80::1%eth0) are accepted by ipaddress but not by Proxmox
                valid = "%" not in text and ipaddress.ip_address(text).version == version
            except ValueError:
                valid = False
            if not valid:
                raise ConfigError(f"{where}: {key} must be an IPv{version} address, got {text!r}")


def _check_ip_config(where: str, key: str, value: Any, *, version: int, keywords: tuple[str, ...]) -> None:
    text = _check_str(where, key, value)
    if text in keywords:
        return
    address, slash, prefix = text.partition("/")
    try:
        # Proxmox requires an address with a prefix length of 8 to 32 (IPv4) or 8 to 128 (IPv6).
        valid = (
            bool(slash)
            and "%" not in address  # zone IDs are accepted by ipaddress but not by Proxmox
            and _PREFIX_LENGTH.fullmatch(prefix) is not None
            and 8 <= int(prefix) <= (32 if version == 4 else 128)
            and ipaddress.ip_address(address).version == version
        )
    except ValueError:
        valid = False
    if not valid:
        options = ", ".join(keywords)
        raise ConfigError(
            f"{where}: {key} must be an IPv{version} address with prefix length (like "
            f"{'192.0.2.10/24' if version == 4 else '2001:db8::10/64'}), or one of {options}, "
            f"got {text!r}"
        )


def _validate_network_limits(where: str, block: Mapping[str, Any]) -> None:
    if "mtu" in block:
        _check_int(where, "mtu", block["mtu"], minimum=_MIN_MTU, maximum=_MAX_MTU)
    if "vlan_tag" in block:
        _check_int(where, "vlan_tag", block["vlan_tag"], minimum=_MIN_VLAN, maximum=_MAX_VLAN)
    if "trunks" in block:
        trunks = block["trunks"]
        if not isinstance(trunks, list):
            raise ConfigError(f"{where}: trunks must be a list of VLAN IDs, got {trunks!r}")
        for vlan in trunks:
            _check_int(where, "trunks entry", vlan, minimum=_MIN_VLAN, maximum=_MAX_VLAN)
        if len(set(trunks)) != len(trunks):
            raise ConfigError(f"{where}: trunks must not contain duplicates, got {trunks!r}")
    if "rate_limit" in block:
        _check_number(where, "rate_limit", block["rate_limit"], minimum=0, maximum=float("inf"))


# --- firewall --------------------------------------------------------------------------


def _validate_firewall(data: Mapping[str, Any], networks: frozenset[str]) -> None:
    block = _single_block(data, "firewall", _FIREWALL_KEYS)
    if block is None:
        return
    _check_flags("firewall", block, _FIREWALL_FLAGS)
    for key in ("log_level_in", "log_level_out"):
        if key in block:
            _check_choice("firewall", key, block[key], LOG_LEVELS)
    for key in ("policy_in", "policy_out"):
        if key in block:
            _check_choice("firewall", key, block[key], POLICIES)

    rules = block.get("rule", [])
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
        raise ConfigError("firewall: rule must be a block: rule { ... }")
    for position, rule in enumerate(rules, start=1):
        _validate_rule(f"firewall rule #{position}", rule, networks)

    _validate_aliases(block)
    _validate_ipsets(block)


def _validate_aliases(firewall: Mapping[str, Any]) -> None:
    seen: set[str] = set()
    for name, alias in _labeled_blocks(firewall, "alias").items():
        where = f'firewall alias "{name}"'
        _check_firewall_name("firewall alias", name)
        if name.lower() in seen:  # Proxmox treats alias names case-insensitively
            raise ConfigError(f"{where}: duplicate alias name (names are case-insensitive)")
        seen.add(name.lower())
        _check_keys(where, alias, _ALIAS_KEYS)
        _require(where, alias, "cidr")
        _check_ip_or_cidr(where, "cidr", alias["cidr"], allow_alias=False)
        if "comment" in alias:
            _check_comment(where, alias["comment"])


def _validate_ipsets(firewall: Mapping[str, Any]) -> None:
    for name, ipset in _labeled_blocks(firewall, "ipset").items():
        where = f'firewall ipset "{name}"'
        _check_firewall_name("firewall ipset", name)
        _check_keys(where, ipset, _IPSET_KEYS)
        if "comment" in ipset:
            _check_comment(where, ipset["comment"])
        for position, entry in enumerate(_repeated_blocks(ipset, "entry"), start=1):
            entry_where = f"{where} entry #{position}"
            _check_keys(entry_where, entry, _IPSET_ENTRY_KEYS)
            _require(entry_where, entry, "cidr")
            _check_ip_or_cidr(entry_where, "cidr", entry["cidr"], allow_alias=True)
            _check_flags(entry_where, entry, ("nomatch",))
            if "comment" in entry:
                _check_comment(entry_where, entry["comment"])


def _check_firewall_name(kind: str, name: str) -> None:
    if not _FIREWALL_NAME.fullmatch(name):
        raise ConfigError(
            f"{kind}: label must be a name of 2-64 letters, digits, '_' or '-' starting with a letter, got {name!r}"
        )


def _check_ip_or_cidr(where: str, key: str, value: Any, *, allow_alias: bool) -> None:
    """An IP address or CIDR network (host bits are cleaned by Proxmox), or optionally an alias."""
    text = _check_str(where, key, value)
    if allow_alias and _ALIAS.fullmatch(text) and len(text) <= _MAX_ALIAS_LENGTH:
        return
    try:
        _parse_ip_or_network(text, strict=False)
    except ValueError:
        what = "an IP address, CIDR network or alias" if allow_alias else "an IP address or CIDR"
        raise ConfigError(f"{where}: {key} must be {what}, got {text!r}") from None


def _validate_rule(where: str, rule: Mapping[str, Any], networks: frozenset[str]) -> None:
    _check_keys(where, rule, _RULE_KEYS)
    _require(where, rule, "type", "action")

    rule_type = rule["type"]
    _check_choice(where, "type", rule_type, RULE_TYPES)
    if rule_type == "group":
        _validate_group_rule(where, rule)
    else:
        _check_choice(where, "action", rule["action"], RULE_ACTIONS)
        if "log" in rule:
            _check_choice(where, "log", rule["log"], LOG_LEVELS)

    if "iface" in rule:
        iface = _check_str(where, "iface", rule["iface"])
        if iface not in networks:
            declared = ", ".join(sorted(networks)) or "none"
            raise ConfigError(f"{where}: iface {iface!r} is not a declared network (declared: {declared})")
    _check_flags(where, rule, ("enable",))
    if "comment" in rule:
        _check_comment(where, rule["comment"])
    if "ipversion" in rule and not (_is_int(rule["ipversion"]) and rule["ipversion"] in (4, 6)):
        raise ConfigError(f"{where}: ipversion must be 4 or 6, got {rule['ipversion']!r}")

    proto = _validate_rule_proto(where, rule["proto"]) if "proto" in rule else None
    if "macro" in rule:
        _validate_rule_macro(where, rule["macro"])
    source_version = _validate_rule_address(where, "source", rule) if "source" in rule else None
    dest_version = _validate_rule_address(where, "dest", rule) if "dest" in rule else None
    for key in ("sport", "dport"):
        if key in rule:
            _validate_rule_port(where, key, rule[key], proto)
    if "icmp_type" in rule:
        _validate_rule_icmp_type(where, rule["icmp_type"], proto)
    _check_ip_versions(where, rule, proto, {"source": source_version, "dest": dest_version})


def _validate_rule_proto(where: str, value: Any) -> str:
    """Check ``proto`` (a protocol name or number from /etc/protocols); return it as a string."""
    if _is_int(value):
        proto = str(value)
    elif isinstance(value, str):
        proto = value
    else:
        raise ConfigError(f"{where}: proto must be a protocol name or number, got {value!r}")
    if proto not in PROTOCOL_NAMES and proto not in PROTOCOL_NUMBERS:
        raise ConfigError(
            f"{where}: unknown proto {value!r}; use a protocol name such as tcp, udp or icmp, "
            f"or a protocol number (see /etc/protocols)"
        )
    return proto


def _validate_rule_macro(where: str, value: Any) -> None:
    macro = _check_str(where, "macro", value)
    if macro.lower() not in _MACROS_BY_LOWERCASE:  # Proxmox matches macro names case-insensitively
        raise ConfigError(f"{where}: unknown macro {macro!r}; use a firewall macro such as DNS")


def _validate_rule_port(where: str, key: str, value: Any, proto: str | None) -> None:
    if proto is None:
        raise ConfigError(f"{where}: {key} requires proto")
    if proto not in PROTOCOLS_WITH_PORTS:
        raise ConfigError(
            f"{where}: proto {proto!r} does not support ports; {key} needs tcp, udp, udplite, dccp or sctp"
        )
    problem = _port_spec_problem(value)
    if problem:
        raise ConfigError(f"{where}: invalid {key} {value!r}: {problem}")


def _port_spec_problem(value: Any) -> str | None:
    """Return why ``value`` is not a valid port specification, or None if it is valid.

    Valid is a port number (0-65535), or a string holding a comma-separated list of port
    numbers, ranges like ``80:85`` and service names such as ``http``. At most 15 port numbers
    may be listed, and a range counts as two.
    """
    if _is_int(value):
        return None if 0 <= value <= _MAX_PORT else f"ports go from 0 to {_MAX_PORT}"
    if not isinstance(value, str) or not value:
        return "expected a port number or a port specification such as '80:85' or 'http,https'"

    numbers = 0
    for item in value.split(","):
        if not item:
            return "extraneous comma in list"
        if range_match := _PORT_RANGE.fullmatch(item):
            low, high = int(range_match.group(1)), int(range_match.group(2))
            if max(low, high) > _MAX_PORT:
                return f"ports go from 0 to {_MAX_PORT} (in {item!r})"
            if low > high:
                return f"backwards range {item!r}, did you mean '{high}:{low}'?"
            numbers += 2
        elif _PORT_NUMBER.fullmatch(item):
            if int(item) > _MAX_PORT:
                return f"ports go from 0 to {_MAX_PORT} (in {item!r})"
            numbers += 1
        elif item not in SERVICE_NAMES:
            return f"{item!r} is neither a port, a port range nor a known service name"
    if numbers > _MAX_PORT_NUMBERS:
        return f"too many port numbers (more than {_MAX_PORT_NUMBERS}; a range counts as two)"
    return None


def _validate_rule_icmp_type(where: str, value: Any, proto: str | None) -> None:
    types = _ICMP_TYPES_BY_PROTO.get(proto or "")
    if types is None:
        raise ConfigError(f"{where}: icmp_type requires proto icmp, icmpv6 or ipv6-icmp")
    icmp_type = _check_str(where, "icmp_type", value)
    if icmp_type not in types:
        raise ConfigError(
            f"{where}: unknown icmp_type {icmp_type!r} for proto {proto!r}; use a type name such as echo-request"
        )


def _check_ip_versions(
    where: str,
    rule: Mapping[str, Any],
    proto: str | None,
    address_versions: Mapping[str, int | None],
) -> None:
    """Reject rules whose protocol, addresses and ipversion do not agree on IPv4/IPv6."""
    claims: list[tuple[str, int]] = []
    if proto in _IP_VERSION_BY_PROTO:
        claims.append((f"proto {proto!r}", _IP_VERSION_BY_PROTO[proto]))
    for key, version in address_versions.items():
        if version is not None:
            claims.append((f"{key} {rule[key]!r}", version))
    if "ipversion" in rule:
        claims.append(("ipversion", rule["ipversion"]))
    if len({version for _, version in claims}) > 1:
        detail = ", ".join(f"{what} is IPv{version}" for what, version in claims)
        raise ConfigError(f"{where}: conflicting IP versions: {detail}")


def _validate_group_rule(where: str, rule: Mapping[str, Any]) -> None:
    _check_keys(where, rule, _GROUP_RULE_KEYS)
    group = _check_str(where, "action", rule["action"])
    if not _GROUP_NAME.fullmatch(group):
        raise ConfigError(f"{where}: action must be a security group name, got {group!r}")


def _validate_rule_address(where: str, key: str, rule: Mapping[str, Any]) -> int | None:
    """Check ``source`` or ``dest``; return its IP version, or None for an alias or IP set."""
    spec = _check_str(where, key, rule[key])
    try:
        return _parse_address_spec(spec)
    except ValueError as exc:
        raise ConfigError(f"{where}: invalid {key} {spec!r}: {exc}") from None


def _parse_address_spec(spec: str) -> int | None:
    """Parse a Proxmox address spec; return its IP version, or None for an alias or IP set.

    A spec is an IP set (``+name``), an alias (``name``, ``dc/name`` or ``guest/name``), a single
    address range (``first-last``), or a comma-separated list of IP addresses and CIDR networks.
    IPv4 and IPv6 must not be mixed.
    """
    if len(spec) > _MAX_DEST_LENGTH:
        raise ValueError(f"longer than {_MAX_DEST_LENGTH} characters")
    if spec.startswith("+"):
        if not _IPSET.fullmatch(spec) or len(spec) > _MAX_ALIAS_LENGTH + 1:
            raise ValueError("not a valid IP set name")
        return None
    if _ALIAS.fullmatch(spec):
        if len(spec) > _MAX_ALIAS_LENGTH:
            raise ValueError("alias name is too long")
        return None

    elements = spec.split(",")
    versions: set[int] = set()
    for element in elements:
        if not element:
            raise ValueError("extraneous comma in list")
        ends = element.split("-")
        if len(ends) > 2:
            raise ValueError(f"{element!r} is not an IP address, CIDR network or range")
        if len(ends) == 2:
            if len(elements) > 1:
                raise ValueError("an address range cannot be combined with other entries")
            first, last = _parse_ip(ends[0]), _parse_ip(ends[1])
            if first.version != last.version:
                raise ValueError("a range must not mix IPv4 and IPv6 addresses")
            if first > last:
                raise ValueError(f"range {element!r} ends before it starts")
            versions.add(first.version)
        else:
            versions.add(_parse_ip_or_network(element))
    if len(versions) > 1:
        raise ValueError("must not mix IPv4 and IPv6 addresses")
    return versions.pop()


def _parse_ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    try:
        if "%" in text:  # IPv6 zone IDs are accepted by ipaddress but not by Proxmox
            raise ValueError(text)
        return ipaddress.ip_address(text)
    except ValueError:
        raise ValueError(f"{text!r} is not a valid IPv4 or IPv6 address") from None


def _parse_ip_or_network(text: str, *, strict: bool = True) -> int:
    """Return the IP version of an address or CIDR network.

    With ``strict`` the host bits of a network must be zero (as for rule addresses); Proxmox
    cleans them for aliases and IP sets, which pass ``strict=False``.
    """
    address, slash, prefix = text.partition("/")
    if not slash:
        return _parse_ip(text).version
    try:
        if "%" in address or not _PREFIX_LENGTH.fullmatch(prefix):
            raise ValueError(text)
        return ipaddress.ip_network(text, strict=strict).version
    except ValueError:
        detail = "; host bits must be zero" if strict else ""
        raise ValueError(f"{text!r} is not a valid CIDR network (like 192.0.2.0/24{detail})") from None
