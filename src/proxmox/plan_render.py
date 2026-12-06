"""The human-readable form of a plan."""

from typing import Any

from proxmox.ct_model import reboot_note
from proxmox.plan_model import (
    ACTION_CREATE,
    ACTION_NONE,
    CHECK_FAILED,
    CHECK_OK,
    CHECK_UNCHECKED,
    OP_ADD,
    OP_CHANGE,
    OP_REMOVE,
    Change,
    Check,
    Plan,
)

_SENSITIVE = ("password",)
_MARKERS = {OP_ADD: "+", OP_CHANGE: "~", OP_REMOVE: "-"}
_COLORS = {OP_ADD: "\033[32m", OP_CHANGE: "\033[33m", OP_REMOVE: "\033[31m"}  # green, yellow, red
_CHECK_COLORS = {CHECK_OK: "\033[32m", CHECK_FAILED: "\033[31m", CHECK_UNCHECKED: "\033[33m"}
_ATTENTION = "\033[38;5;208m"  # orange: not an error (red) and not a change (yellow)
_RESET = "\033[0m"
_CHECK_LABELS = {CHECK_OK: "ok", CHECK_FAILED: "FAILED", CHECK_UNCHECKED: "unchecked"}


def format_value(value: Any) -> str:
    """A value in HCL-like notation on one line."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
    if isinstance(value, list):
        return "[" + ", ".join(format_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key} = {format_value(item)}" for key, item in value.items()) + "}"
    return str(value)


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
            key: _number_or_text(item) if key in ("proto", "sport", "dport") else item
            for key, item in value.items()
        }
    if path.startswith("firewall.alias[") and "." not in path.partition("]")[2]:
        return {key: item for key, item in value.items() if key != "name"}
    if path.startswith("firewall.ipset[") and "." not in path.partition("]")[2]:
        body = {key: item for key, item in value.items() if key not in ("name", "entries")}
        return {**body, "entry": value.get("entries", [])}
    return value


def shown(path: str, value: Any) -> str:
    """A value of the option at ``path`` for display; secrets are hidden."""
    if path in _SENSITIVE:
        return "(sensitive)"
    return format_value(_display_form(path, value))


def describe_change(change: Change) -> str:
    marker = _MARKERS[change.op]
    if change.op == OP_ADD:
        return f"{marker} {change.path} = {shown(change.path, change.after)}"
    if change.op == OP_REMOVE:
        return f"{marker} {change.path}  (was {shown(change.path, change.before)})"
    note = f"  ({change.note})" if change.note else ""
    before, after = shown(change.path, change.before), shown(change.path, change.after)
    return f"{marker} {change.path}: {before} -> {after}{note}"


def headline(plan: Plan) -> str:
    if plan.action == ACTION_CREATE:
        where = f"on node {plan.node}"
        ident = f"ID {plan.vmid}" if plan.vmid is not None else "ID chosen when applied"
        return f'CT "{plan.hostname}" does not exist yet. It will be created {where} ({ident}).'
    if plan.action == ACTION_NONE:
        return f"CT {plan.vmid} - {plan.hostname} on node {plan.node} matches the configuration."
    return f"CT {plan.vmid} - {plan.hostname} on node {plan.node} will be updated in place."


def summary(plan: Plan) -> str:
    if not plan.ok:
        failed = sum(1 for check in plan.checks if check.status == CHECK_FAILED)
        return f"Plan: cannot be applied, {failed} check(s) failed."
    if plan.action == ACTION_CREATE:
        return f"Plan: 1 CT to create, {len(plan.changes)} option(s) to set."
    if plan.action == ACTION_NONE:
        return "Plan: no changes needed."
    return f"Plan: {len(plan.changes)} change(s) to apply."


def _change_lines(plan: Plan, change: Change, color: bool) -> list[str]:
    """A change; one that a running CT only picks up after a reboot says so on the next line.

    A CT that is created has nothing running, so it never needs a reboot.
    """
    text = describe_change(change)
    lines = [f"  {_COLORS[change.op]}{text}{_RESET}" if color else f"  {text}"]
    note = None if plan.action == ACTION_CREATE else reboot_note(change.path)
    if note:
        tag = f"[{note}]"
        lines.append(f"    {_ATTENTION}{tag}{_RESET}" if color else f"    {tag}")
    return lines


def _check_line(check: Check, color: bool) -> str:
    text = f"[{_CHECK_LABELS[check.status]}] {check.subject}: {check.detail}"
    return f"  {_CHECK_COLORS[check.status]}{text}{_RESET}" if color else f"  {text}"


def render_plan(plan: Plan, *, color: bool = False) -> str:
    """The plan as text: what exists, what changes, what was checked and what is suspicious.

    With ``color``, an added value is green, a changed one yellow and a removed one red. A change
    that a running CT only picks up after a reboot is followed by a line ``[requires reboot]``
    (orange). In the checks, ok is green, FAILED red and unchecked yellow.
    """
    lines = [f"Configuration: {plan.config_file}", "", headline(plan)]
    if plan.changes:
        lines += ["", "Changes:"]
        for change in plan.changes:
            lines += _change_lines(plan, change, color)
    if plan.checks:
        lines += ["", "Checks:"]
        lines += [_check_line(check, color) for check in plan.checks]
    if plan.warnings:
        lines += ["", "Warnings:"]
        lines += [f"  ! {warning}" for warning in plan.warnings]
    lines += ["", summary(plan)]
    return "\n".join(lines)
