"""The human-readable form of a plan."""

from typing import Any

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
    Plan,
)

_SENSITIVE = ("password",)
_MARKERS = {OP_ADD: "+", OP_CHANGE: "~", OP_REMOVE: "-"}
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


def _shown(change: Change, value: Any) -> str:
    if change.path in _SENSITIVE:
        return "(sensitive)"
    return format_value(value)


def _describe(change: Change) -> str:
    marker = _MARKERS[change.op]
    if change.op == OP_ADD:
        return f"{marker} {change.path} = {_shown(change, change.after)}"
    if change.op == OP_REMOVE:
        return f"{marker} {change.path}  (was {_shown(change, change.before)})"
    note = f"  ({change.note})" if change.note else ""
    return f"{marker} {change.path}: {_shown(change, change.before)} -> {_shown(change, change.after)}{note}"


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


def render_plan(plan: Plan) -> str:
    """The plan as text: what exists, what changes, what was checked and what is suspicious."""
    lines = [f"Configuration: {plan.config_file}", "", headline(plan)]
    if plan.changes:
        lines += ["", "Changes:"]
        lines += [f"  {_describe(change)}" for change in plan.changes]
    if plan.checks:
        lines += ["", "Checks:"]
        lines += [
            f"  [{_CHECK_LABELS[check.status]}] {check.subject}: {check.detail}"
            for check in plan.checks
        ]
    if plan.warnings:
        lines += ["", "Warnings:"]
        lines += [f"  ! {warning}" for warning in plan.warnings]
    lines += ["", summary(plan)]
    return "\n".join(lines)
