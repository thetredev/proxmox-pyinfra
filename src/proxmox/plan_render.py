"""The human-readable form of a plan."""

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any

from proxmox.ct_state import GuestKind
from proxmox.guest_types import guest_type
from proxmox.plan_model import (
    ACTION_CREATE,
    ACTION_NONE,
    CHECK_FAILED,
    CHECK_HINT,
    CHECK_OK,
    CHECK_UNCHECKED,
    OP_ADD,
    OP_CHANGE,
    OP_REMOVE,
    Change,
    Check,
    Plan,
)
from proxmox.report import HIDDEN, hide_secrets, path_is_sensitive, sanitize

_MARKERS: dict[str, str] = {OP_ADD: "+", OP_CHANGE: "~", OP_REMOVE: "-"}
_COLORS: dict[str, str] = {OP_ADD: "\033[32m", OP_CHANGE: "\033[33m", OP_REMOVE: "\033[31m"}  # green, yellow, red
_CHECK_COLORS: dict[str, str] = {
    CHECK_OK: "\033[32m",
    CHECK_FAILED: "\033[31m",
    CHECK_UNCHECKED: "\033[33m",
    CHECK_HINT: "\033[94m",  # light blue: a remark, neither an error nor a change
}
_ATTENTION = "\033[38;5;208m"  # orange: not an error (red) and not a change (yellow)
_RESET = "\033[0m"
_CHECK_LABELS: dict[str, str] = {
    CHECK_OK: "ok",
    CHECK_FAILED: "FAILED",
    CHECK_UNCHECKED: "unchecked",
    CHECK_HINT: "hint",
}


def format_value(value: Any) -> str:
    """A value in HCL-like notation on one line; control characters are shown, not sent."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, str):
        return '"' + sanitize(value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")) + '"'
    if isinstance(value, list):
        return "[" + ", ".join(format_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{sanitize(str(key))} = {format_value(item)}" for key, item in value.items()) + "}"
    return sanitize(str(value))


def _number_or_text(value: Any) -> Any:
    return int(value) if isinstance(value, str) and value.isdecimal() else value


def _display_form(path: str, value: Any) -> Any:
    """A value the way the configuration (see configs/ct.hcl) writes it.

    The canonical form compares ports and protocols as text and keeps an alias or IP set's name
    inside its body; the configuration writes ports and protocol numbers as numbers and takes
    the name from the block label (shown in the path) and the entries from ``entry`` blocks.
    """
    if not isinstance(value, dict):
        return value
    if path.startswith("firewall.rule["):
        return {
            key: _number_or_text(item) if key in ("proto", "sport", "dport") else item for key, item in value.items()
        }
    if path.startswith("firewall.alias[") and "." not in path.partition("]")[2]:
        return {key: item for key, item in value.items() if key != "name"}
    if path.startswith("firewall.ipset[") and "." not in path.partition("]")[2]:
        body = {key: item for key, item in value.items() if key not in ("name", "entries")}
        return {**body, "entry": value.get("entries", [])}
    return value


def shown(path: str, value: Any) -> str:
    """A value of the option at ``path`` for display; secrets are hidden, also nested ones."""
    if path_is_sensitive(path):
        return HIDDEN
    return format_value(_display_form(path, hide_secrets(value)))


def describe_change(change: Change) -> str:
    """One line describing a change."""
    marker = _MARKERS[change.op]
    path = sanitize(change.path)
    if change.op == OP_ADD:
        return f"{marker} {path} = {shown(change.path, change.after)}"
    if change.op == OP_REMOVE:
        return f"{marker} {path}  (was {shown(change.path, change.before)})"
    note = f"  ({sanitize(change.note)})" if change.note else ""
    before, after = shown(change.path, change.before), shown(change.path, change.after)
    return f"{marker} {path}: {before} -> {after}{note}"


def headline(plan: Plan) -> str:
    """The first line of a rendered plan."""
    return sanitize(_headline(plan))


def _headline(plan: Plan) -> str:
    noun = GuestKind(plan.kind).noun
    if plan.action == ACTION_CREATE:
        where = f"on node {plan.node}"
        ident = f"ID {plan.vmid}" if plan.vmid is not None else "ID chosen when applied"
        return f'{noun} "{plan.hostname}" does not exist yet. It will be created {where} ({ident}).'
    if plan.action == ACTION_NONE:
        return f"{noun} {plan.vmid} - {plan.hostname} on node {plan.node} matches the configuration."
    return f"{noun} {plan.vmid} - {plan.hostname} on node {plan.node} will be updated in place."


def summary(plan: Plan) -> str:
    """The summary line of a rendered plan."""
    if not plan.ok:
        failed = sum(1 for check in plan.checks if check.status == CHECK_FAILED)
        return f"Plan: cannot be applied, {failed} check(s) failed."
    if plan.action == ACTION_CREATE:
        return f"Plan: 1 {GuestKind(plan.kind).noun} to create, {len(plan.changes)} option(s) to set."
    if plan.action == ACTION_NONE:
        return "Plan: no changes needed."
    return f"Plan: {len(plan.changes)} change(s) to apply."


def _change_lines(plan: Plan, change: Change, color: bool) -> list[str]:
    """A change; one that a running guest only picks up after a reboot says so on the next line.

    A guest that is created has nothing running, so it never needs a reboot.
    """
    text = describe_change(change)
    lines = [f"  {_COLORS[change.op]}{text}{_RESET}" if color else f"  {text}"]
    note = None if plan.action == ACTION_CREATE else guest_type(plan.kind).reboot_note(change.path)
    if note:
        tag = f"[{note}]"
        lines.append(f"    {_ATTENTION}{tag}{_RESET}" if color else f"    {tag}")
    return lines


def _check_line(check: Check, color: bool) -> str:
    text = sanitize(f"[{_CHECK_LABELS[check.status]}] {check.subject}: {check.detail}")
    return f"  {_CHECK_COLORS[check.status]}{text}{_RESET}" if color else f"  {text}"


def render_checks(checks: Sequence[Check], *, color: bool = False) -> str:
    """Checks as lines (``[ok]``, ``[FAILED]``, ``[unchecked]``), as the plan shows them."""
    return "\n".join(_check_line(check, color) for check in checks)


def bootstrap_lines(block: Mapping[str, Any]) -> list[str]:
    """What a ``bootstrap`` block runs as root on the node: per script its first line, its size
    and its SHA-256 (``sha256sum`` of the script prints the same)."""
    lines = []
    if block.get("variables"):
        lines.append(
            sanitize(f"  variables: {', '.join(block['variables'])} (filled in as {{{{ NAME }}}} before a script runs)")
        )
    for kind in ("chroot", "boot"):
        scripts = block.get(kind, [])
        for position, script in enumerate(scripts, start=1):
            first = next((line.strip() for line in script.splitlines() if line.strip()), "")
            count = len(script.splitlines())
            more = " ..." if count > 1 else ""
            digest = hashlib.sha256(script.encode("utf-8")).hexdigest()
            lines.append(
                sanitize(f"  {kind} {position}/{len(scripts)}: {first}{more}  ({count} line(s), sha256 {digest})")
            )
    return lines


def render_plan(plan: Plan, *, color: bool = False) -> str:
    """The plan as text: what exists, what changes, what was checked and what is suspicious.

    With ``color``, an added value is green, a changed one yellow and a removed one red. A change
    that a running CT only picks up after a reboot is followed by a line ``[requires reboot]``
    (orange). In the checks, ok is green, FAILED red and unchecked yellow.
    """
    lines = [f"Configuration: {sanitize(plan.config_file)}", "", headline(plan)]
    if plan.changes:
        lines += ["", "Changes:"]
        for change in plan.changes:
            lines += _change_lines(plan, change, color)
    if plan.checks:
        lines += ["", "Checks:"]
        lines += [_check_line(check, color) for check in plan.checks]
    bootstrap = plan.desired.get("bootstrap")
    if bootstrap is not None:
        when = "after the CT is created" if plan.action == ACTION_CREATE else "only with `ct apply --bootstrap`"
        lines += ["", f"Bootstrap scripts (run as root on the node, {when}):"]
        lines += bootstrap_lines(bootstrap) or ["  (none)"]
    if plan.warnings:
        lines += ["", "Warnings:"]
        lines += [f"  ! {sanitize(warning)}" for warning in plan.warnings]
    lines += ["", summary(plan)]
    return "\n".join(lines)
