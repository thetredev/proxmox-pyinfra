"""A container's canonical form as an HCL2 definition: the reverse of ``ct.load_ct_config`` + ``canonicalize``.

Used by ``proxmox ct show`` and ``proxmox ct import`` to write the live state of a CT as a file that
``ct plan`` then finds nothing to change in. What the node generated is written too: a network's MAC
address, and the volume that a rootfs or mount point uses (``volume`` and ``size``). ``unique`` leaves
that out, like the "unique" option of Proxmox's restore: no MAC addresses, and ``storage`` and ``size``
(a new volume) instead of the volume that exists. Values equal to the Proxmox default are left out (the
file is the whole truth, so a missing option means the default), unless ``with_defaults`` writes them too.

Strings are written quoted, with ``\\``, ``"`` and control characters escaped. A string of several lines
is written as a ``<<-EOT`` heredoc where that reads back unchanged (see ``heredoc_lines``); otherwise
it is quoted with ``\\n``. A string with ``%{`` cannot be written at all (the parser
takes it for a template directive), so such a value is left out and reported in ``Rendered.skipped``.
"""

import copy
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from proxmox import schema
from proxmox.schema import MISSING, Kind, Option

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_DIRECTIVE = "%{"

_BLANK = "\0"  # a blank line of a heredoc: not a separator, so ``tidy`` keeps it
SCALARS = (Kind.TEXT, Kind.BOOL, Kind.INT, Kind.NUMBER, Kind.LIST, Kind.MAP)


@dataclass(slots=True)
class Rendered:
    """The text of the definition and what could not be written (``skipped``: ``path: reason``)."""

    text: str
    skipped: list[str] = field(default_factory=list)


class Writer:
    """Collects the lines of a rendered HCL2 definition; knows what to leave out and how to write a value."""

    def __init__(self, *, keep_defaults: bool = False) -> None:
        """Start with no lines; ``keep_defaults`` also writes the options at their default."""
        self.lines: list[str] = []
        self.skipped: list[str] = []
        self.keep_defaults = keep_defaults  # write the options that have their default value too

    def omit(self, option: Option, value: Any) -> bool:
        """Whether ``option`` at ``value`` is left out (it is the default)."""
        return not self.keep_defaults and _is_default(option, value)

    # --- values -------------------------------------------------------------------------

    def value(self, path: str, value: Any) -> str | None:
        """``value`` as HCL2 text, or None (and a note) if it cannot be written."""
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, int | float):
            return repr(value)
        if isinstance(value, str):
            if _DIRECTIVE in value:
                self.skipped.append(f"{path}: the text contains {_DIRECTIVE!r}, which HCL2 cannot write literally")
                return None
            return json.dumps(value, ensure_ascii=False).replace("\u007f", "\\u007f")
        if isinstance(value, list):
            items = [self.value(path, item) for item in value]
            return None if None in items else f"[{', '.join(item for item in items if item is not None)}]"
        raise TypeError(f"cannot write {value!r} ({path}) as HCL2")  # pragma: no cover - the canonical form has no more

    def attribute(self, indent: str, key: str, path: str, value: Any, width: int = 0) -> None:
        """Write ``key = value`` (a multi-line text as a heredoc where that reads back unchanged)."""
        lines = heredoc_lines(value) if isinstance(value, str) else None
        if lines is not None:
            delimiter = _delimiter(lines)
            body = [f"{indent}  {line}" if line else _BLANK for line in lines]
            self.lines += [f"{indent}{key.ljust(width)} = <<-{delimiter}", *body, f"{indent}{delimiter}"]
            return
        text = self.value(path, value)
        if text is not None:
            self.lines.append(f"{indent}{key.ljust(width)} = {text}")

    def mapping(self, indent: str, key: str, path: str, value: Mapping[str, Any]) -> None:
        """Write an attribute whose value is a map, its keys aligned."""
        rows = [(name, self.value(f"{path}.{name}", item)) for name, item in value.items()]
        rows = [(name, text) for name, text in rows if text is not None]
        if not rows:
            return
        self.lines.append(f"{indent}{key} = {{")
        width = max(len(_key(name)) for name, _ in rows)
        self.lines += [f"{indent}  {_key(name).ljust(width)} = {text}" for name, text in rows]
        self.lines.append(f"{indent}}}")

    # --- blocks -------------------------------------------------------------------------

    def attributes(self, indent: str, path: str, body: Mapping[str, Any], options: Sequence[Option]) -> int:
        """``key = value`` lines of ``body`` in the order of ``options``, defaults left out; how many."""
        known = {option.name for option in options}
        self.skipped += [f"{path}.{name}: not an option of this tool" for name in body if name not in known]
        keys = [option.name for option in options if option.name in body and not self.omit(option, body[option.name])]
        width = max((len(key) for key in keys), default=0)
        for key in keys:
            self.attribute(indent, key, f"{path}.{key}", body[key], width)
        return len(keys)

    def block(self, indent: str, header: str, path: str, body: Mapping[str, Any], options: Sequence[Option]) -> None:
        """``header { key = value ... }``; a block that would be empty is left out (it is the default)."""
        inner = Writer(keep_defaults=self.keep_defaults)
        if inner.attributes(f"{indent}  ", path, body, options):
            self.lines += [f"{indent}{header} {{", *inner.lines, f"{indent}}}"]
        self.skipped += inner.skipped


def heredoc_lines(text: str) -> list[str] | None:
    """The lines of ``text`` for a ``<<-EOT`` heredoc, or None if it would not read back as ``text``.

    A heredoc is only used for text of several lines, and only where the loader returns it unchanged:
    ``<<-`` removes the indentation that all lines share (so one line must start at column 0), one
    trailing newline is dropped, and the HCL2 parser escapes ``"`` and ``\\`` in a heredoc (it does not in a
    quoted string). Control characters other than tabs, whitespace-only lines and ``%{`` are left to quoting.
    """
    lines = text.split("\n")
    if len(lines) < 2 or text.endswith("\n") or _DIRECTIVE in text:
        return None
    if any(char in text for char in '"\\') or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", text):
        return None
    if any(line and not line.strip() for line in lines) or all(line[:1] in (" ", "\t") for line in lines if line):
        return None
    return lines


def _delimiter(lines: Sequence[str]) -> str:
    delimiter = "EOT"
    while any(line.strip() == delimiter for line in lines):
        delimiter += "_"
    return delimiter


def _key(name: str) -> str:
    return name if _IDENTIFIER.fullmatch(name) else json.dumps(name)


def quoted_label(text: str) -> str:
    """A block label as HCL2 text: always a quoted string."""
    return json.dumps(text, ensure_ascii=False)


def _is_default(option: Option, value: Any) -> bool:
    default = option.default
    return default is not MISSING and type(default) is type(value) and default == value


def volume_body(body: Mapping[str, Any], unique: bool) -> dict[str, Any]:
    """A rootfs or mount point as a file says it.

    The volume that exists (``volume`` and ``size``; a file cannot combine ``volume`` with ``storage``), or
    with ``unique`` a new one (``storage`` and ``size``) when the storage is known.
    """
    out = dict(body)
    if "volume" in out and "storage" in out:
        out.pop("storage" if not unique else "volume")
    return out


def network_body(body: Mapping[str, Any], unique: bool) -> dict[str, Any]:
    """The body of a network block, without its MAC address if ``unique``."""
    return {key: value for key, value in body.items() if not (unique and key == "mac_address")}


def render_ct(
    canonical: Mapping[str, Any],
    *,
    vmid: int | None = None,
    header: Sequence[str] = (),
    unique: bool = False,
    with_defaults: bool = False,
) -> Rendered:
    """The HCL2 text of a CT's canonical form (``ct_state.CurrentCt.canonical``), with ``vmid`` if given.

    ``header`` are comment lines for the top of the file. ``unique`` leaves out what makes the CT unique
    (MAC addresses, the existing volumes); ``with_defaults`` also writes every option at its Proxmox
    default. Raises nothing for a value it cannot write: it is left out and named in
    ``Rendered.skipped`` (and in a comment at the end of the header).
    """
    writer = Writer(keep_defaults=with_defaults)
    if with_defaults:
        canonical = _with_defaults(canonical)
    _top_level(writer, canonical, vmid)
    _blocks(writer, canonical, unique)
    write_firewall(writer, canonical.get("firewall") or {})
    _lxc(writer, canonical.get("lxc") or {})
    body = "\n".join(tidy(writer.lines))
    top = [f"# {line}" if line else "#" for line in header]
    if writer.skipped:
        top += ["#", "# Left out (set it by hand if you need it):", *[f"#   {item}" for item in writer.skipped]]
    prefix = "\n".join(top) + "\n\n" if top else ""
    return Rendered(f"{prefix}{body}\n", writer.skipped)


def option_defaults(options: Sequence[Option]) -> dict[str, Any]:
    """The default value of every option that has one, by option name."""
    return {option.name: copy.deepcopy(option.default) for option in options if option.default is not MISSING}


def _with_defaults(canonical: Mapping[str, Any]) -> dict[str, Any]:
    """``canonical`` with every option that Proxmox has a default for (what the live CT leaves unset)."""
    out = copy.deepcopy(dict(canonical))
    scalars = (o for o in schema.TOP_LEVEL if o.kind in SCALARS and not o.tool and not o.create_only)
    for name, value in option_defaults(tuple(scalars)).items():
        out.setdefault(name, value)
    for name in ("features", "cpu", "memory"):
        out[name] = {**option_defaults(schema.BLOCKS[name]), **out.get(name, {})}
    if "rootfs" in out:
        out["rootfs"] = {**option_defaults(schema.ROOTFS), **out["rootfs"]}
    items = (("mount_points", schema.MOUNT_POINT), ("devices", schema.DEVICE), ("networks", schema.NETWORK))
    for key, options in items:
        if key in out:
            out[key] = {label: {**option_defaults(options), **body} for label, body in out[key].items()}
    if "firewall" in out:
        out["firewall"]["options"] = {**option_defaults(schema.FIREWALL_OPTIONS), **out["firewall"].get("options", {})}
    return out


def tidy(lines: Sequence[str]) -> list[str]:
    """The lines without repeated or trailing separator lines; a blank line inside a heredoc stays."""
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    while out and not out[-1]:
        out.pop()
    return [line.replace(_BLANK, "") for line in out]


def _top_level(writer: Writer, canonical: Mapping[str, Any], vmid: int | None) -> None:
    scalars = [
        option
        for option in schema.TOP_LEVEL
        if option.kind in SCALARS and not option.tool and (not option.create_only or option.name == "vmid")
    ]
    values: dict[str, Any] = {**canonical, **({"vmid": vmid} if vmid is not None else {})}
    present = [option for option in scalars if option.name in values and not writer.omit(option, values[option.name])]
    width = max((len(option.name) for option in present if option.kind is not Kind.MAP), default=0)
    for option in present:
        if option.kind is not Kind.MAP:
            writer.attribute("", option.name, option.name, values[option.name], width)
    for option in present:
        if option.kind is Kind.MAP:
            writer.lines.append("")
            writer.mapping("", option.name, option.name, values[option.name])
    writer.lines.append("")


def _blocks(writer: Writer, canonical: Mapping[str, Any], unique: bool) -> None:
    for name in ("features", "cpu", "memory", "startup"):
        if name in canonical:
            writer.block("", name, name, canonical[name], schema.BLOCKS[name])
            writer.lines.append("")
    if "rootfs" in canonical:
        writer.block("", "rootfs", "rootfs", volume_body(canonical["rootfs"], unique), schema.ROOTFS)
        writer.lines.append("")
    for path, body in canonical.get("mount_points", {}).items():
        label, name = f"mount_point {quoted_label(path)}", f"mount_point[{path}]"
        writer.block("", label, name, volume_body(body, unique), schema.MOUNT_POINT)
        writer.lines.append("")
    plain = [path for path, body in canonical.get("devices", {}).items() if not body]
    if plain:
        writer.attribute("", "devices", "devices", plain)
        writer.lines.append("")
    for path, body in canonical.get("devices", {}).items():
        if body:
            writer.block("", f"device {quoted_label(path)}", f"device[{path}]", body, schema.DEVICE)
            writer.lines.append("")
    if "dns" in canonical:
        writer.block("", "dns", "dns", canonical["dns"], schema.DNS)
        writer.lines.append("")
    for label, body in canonical.get("networks", {}).items():
        writer.block(
            "", f"network {quoted_label(label)}", f"network[{label}]", network_body(body, unique), schema.NETWORK
        )
        writer.lines.append("")


def write_firewall(writer: Writer, firewall: Mapping[str, Any]) -> None:
    """Write the ``firewall`` block (options, aliases, IP sets, rules)."""
    body = Writer(keep_defaults=writer.keep_defaults)
    body.attributes("  ", "firewall", firewall.get("options", {}), schema.FIREWALL_OPTIONS)
    for rule in firewall.get("rules", []):
        body.block("  ", "rule", "firewall.rule", rule, _RULE_OPTIONS)
    for alias in firewall.get("aliases", {}).values():
        fields = {key: value for key, value in alias.items() if key != "name"}
        body.block(
            "  ", f"alias {quoted_label(alias['name'])}", f"firewall.alias[{alias['name']}]", fields, _ALIAS_OPTIONS
        )
    for ipset in firewall.get("ipsets", {}).values():
        _ipset(body, ipset)
    writer.skipped += body.skipped
    if body.lines:
        writer.lines += ["firewall {", *body.lines, "}", ""]


def _ipset(body: Writer, ipset: Mapping[str, Any]) -> None:
    name = ipset["name"]
    header = f"ipset {quoted_label(name)}"
    inner = Writer(keep_defaults=body.keep_defaults)
    if ipset.get("comment"):
        inner.attribute("    ", "comment", f"firewall.ipset[{name}].comment", ipset["comment"])
    for entry in ipset.get("entries", []):
        inner.block("    ", "entry", f"firewall.ipset[{name}].entry", entry, _ENTRY_OPTIONS)
    body.skipped += inner.skipped
    body.lines += [f"  {header} {{", *inner.lines, "  }"]


def _lxc(writer: Writer, lxc: Mapping[str, Any]) -> None:
    cgroup2 = {key: rules for key, rules in lxc.get("cgroup2", {}).items() if rules}
    if not cgroup2:
        return
    writer.lines += ["lxc {", "  cgroup2 {"]
    writer.attributes("    ", "lxc.cgroup2", cgroup2, _plain(schema.CGROUP2))
    writer.lines += ["  }", "}", ""]


def _plain(names: Sequence[str]) -> tuple[Option, ...]:
    return tuple(Option(name, Kind.TEXT) for name in names)


_RULE_OPTIONS = _plain(schema.RULE)
_ALIAS_OPTIONS = _plain(schema.ALIAS)
_ENTRY_OPTIONS = _plain(schema.IPSET_ENTRY)
