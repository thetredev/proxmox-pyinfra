"""A VM's canonical form as an HCL2 definition: the reverse of ``vm.load_vm_config`` + ``vm_model.canonicalize``.

Used by ``proxmox vm show`` and ``proxmox vm import``; the counterpart of ``ct_hcl`` and written the same way
(``ct_hcl.Writer`` does the quoting, heredocs and defaults). What the node generated is written too: a network
card's MAC address and the volumes of the disks (``volume`` and ``size``); ``unique`` leaves them out (no MAC
addresses, ``storage`` and ``size`` for a new volume). Options at the Proxmox default are left out, unless
``with_defaults`` writes them. Planning the written file against the same VM finds nothing to change.
"""

import copy
from collections.abc import Mapping, Sequence
from typing import Any

from proxmox import vm_schema as schema
from proxmox.ct_hcl import (
    SCALARS,
    Rendered,
    Writer,
    network_body,
    option_defaults,
    quoted_label,
    tidy,
    volume_body,
    write_firewall,
)
from proxmox.schema import FIREWALL_OPTIONS

_SINGLE_BLOCKS = ("cpu", "memory", "startup", "agent")
_SPECIAL_DISKS = (("efi_disk", schema.EFI_DISK), ("tpm", schema.TPM))


def render_vm(
    canonical: Mapping[str, Any],
    *,
    vmid: int | None = None,
    header: Sequence[str] = (),
    unique: bool = False,
    with_defaults: bool = False,
) -> Rendered:
    """The HCL2 text of a VM's canonical form (``CurrentCt.canonical``), with ``vmid`` if given.

    ``header`` are comment lines for the top of the file. A value HCL2 cannot write is left out and named in
    ``Rendered.skipped`` (and in a comment at the end of the header).
    """
    writer = Writer(keep_defaults=with_defaults)
    if with_defaults:
        canonical = _with_defaults(canonical)
    _top_level(writer, canonical, vmid)
    _blocks(writer, canonical, unique)
    write_firewall(writer, canonical.get("firewall") or {})
    body = "\n".join(tidy(writer.lines))
    top = [f"# {line}" if line else "#" for line in header]
    if writer.skipped:
        top += ["#", "# Left out (set it by hand if you need it):", *[f"#   {item}" for item in writer.skipped]]
    prefix = "\n".join(top) + "\n\n" if top else ""
    return Rendered(f"{prefix}{body}\n", writer.skipped)


def _with_defaults(canonical: Mapping[str, Any]) -> dict[str, Any]:
    """``canonical`` with every option Proxmox has a default for (what the live VM leaves unset)."""
    out = copy.deepcopy(dict(canonical))
    scalars = (o for o in schema.TOP_LEVEL if o.kind in SCALARS and not o.tool and not o.create_only)
    for name, value in option_defaults(tuple(scalars)).items():
        out.setdefault(name, value)
    for name in ("cpu", "memory", "agent"):
        out[name] = {**option_defaults(schema.BLOCKS[name]), **out.get(name, {})}
    for key, options in (("disks", schema.DISK), ("networks", schema.NETWORK)):
        if key in out:
            out[key] = {label: {**option_defaults(options), **body} for label, body in out[key].items()}
    if "firewall" in out:
        out["firewall"]["options"] = {**option_defaults(FIREWALL_OPTIONS), **out["firewall"].get("options", {})}
    return out


def _top_level(writer: Writer, canonical: Mapping[str, Any], vmid: int | None) -> None:
    scalars = [
        option
        for option in schema.TOP_LEVEL
        if option.kind in SCALARS and not option.tool and (not option.create_only or option.name == "vmid")
    ]
    values: dict[str, Any] = {**canonical, **({"vmid": vmid} if vmid is not None else {})}
    present = [option for option in scalars if option.name in values and not writer.omit(option, values[option.name])]
    width = max((len(option.name) for option in present), default=0)
    for option in present:
        writer.attribute("", option.name, option.name, values[option.name], width)
    writer.lines.append("")


def _blocks(writer: Writer, canonical: Mapping[str, Any], unique: bool) -> None:
    for name in _SINGLE_BLOCKS:
        if name in canonical:
            writer.block("", name, name, canonical[name], schema.BLOCKS[name])
            writer.lines.append("")
    for name, options in _SPECIAL_DISKS:
        if name in canonical:
            writer.block("", name, name, volume_body(canonical[name], unique), options)
            writer.lines.append("")
    for slot, body in canonical.get("disks", {}).items():
        writer.block("", f"disk {quoted_label(slot)}", f"disk[{slot}]", volume_body(body, unique), schema.DISK)
        writer.lines.append("")
    for slot, body in canonical.get("networks", {}).items():
        writer.block(
            "", f"network {quoted_label(slot)}", f"network[{slot}]", network_body(body, unique), schema.NETWORK
        )
        writer.lines.append("")
