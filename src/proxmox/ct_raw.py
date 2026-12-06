"""The raw ``lxc.*`` lines of a container's config file (``/etc/pve/nodes/<node>/lxc/<vmid>.conf``).

The Proxmox API cannot read or write these lines, so they are handled as text. Only the options
in ``RAW_KEYS`` are managed; every other line of the file stays exactly as it is. Like the other
collections, a managed option is replaced as a whole: all of its lines in the file become the
rules of the configuration.

Only the main section of the file is looked at. A ``[snapshot]`` or ``[pve:pending]`` section
starts at a line in square brackets and ends the main section.
"""

import re
from collections.abc import Mapping
from typing import Any

# canonical option (``lxc.<controller>.<name>``) -> the key in the config file
RAW_KEYS: dict[str, str] = {
    "cgroup2.devices_allow": "lxc.cgroup2.devices.allow",
    "cgroup2.devices_deny": "lxc.cgroup2.devices.deny",
}
_OPTION_BY_RAW_KEY = {raw: option for option, raw in RAW_KEYS.items()}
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
    lines = text.splitlines()
    found: dict[str, list[str]] = {}
    for line in lines[: _main_section(lines)]:
        match = _LINE.fullmatch(line)
        if match and match[1] in _OPTION_BY_RAW_KEY:
            found.setdefault(match[1], []).append(match[2])
    return found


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


def replace_raw_options(text: str, options: Mapping[str, list[str]]) -> str:
    """The file with the lines of each key in ``options`` replaced by the given values.

    The new lines go at the end of the main section; the rest of the file is kept as it is.
    """
    unknown = sorted(set(options) - set(_OPTION_BY_RAW_KEY))
    if unknown:
        raise ValueError(f"not a managed raw LXC option: {', '.join(unknown)}")

    lines = text.splitlines()
    end = _main_section(lines)
    main, rest = lines[:end], lines[end:]

    def replaced(line: str) -> bool:
        match = _LINE.fullmatch(line)
        return bool(match) and match[1] in options

    main = [line for line in main if not replaced(line)]
    while main and not main[-1].strip():  # new lines go before the blank lines that end the section
        main.pop()
        rest.insert(0, "")
    added = [f"{key}: {value}" for key, values in options.items() for value in values]
    result = "\n".join([*main, *added, *rest])
    return result + "\n" if result else result
