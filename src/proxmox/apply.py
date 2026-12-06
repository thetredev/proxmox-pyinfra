"""Applying a stored plan, with the safety of a version control push.

A plan is only applied if the node still looks like it did when the plan was made. If it does
not, nothing happens (like ``git push`` to a remote that moved on) unless ``force`` is given;
then the stored configuration is planned again against the node as it is now and that plan is
applied (like ``git push --force``: the configuration wins). Replaying the stored steps against
a different state could delete or overwrite the wrong things, so they are never replayed then.

The steps are plain Proxmox API calls. Calls that start a Proxmox task (creating a CT, resizing a
disk) are waited for; the first failing step stops everything, and nothing is rolled back.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import requests
from proxmoxer import ResourceException

from proxmox.ct_model import diff_config
from proxmox.ct_raw import DEVICES_KEY, RAW_KEYS, is_device_entry, is_own_volume, replace_devices, replace_raw_options
from proxmox.ct_validation import is_cgroup_device_rule
from proxmox.ct_state import Guest, PveReader
from proxmox.plan import Confirm, plan_desired
from proxmox.plan_model import (
    ACTION_CREATE,
    CHECK_FAILED,
    METHOD_DESTROY,
    METHOD_SSH,
    OP_ADD,
    OP_REMOVE,
    VMID_PLACEHOLDER,
    Change,
    Plan,
    Step,
    state_digest,
)
from proxmox.plan_render import render_plan, shown
from proxmox.ssh import NodeShell, ShellError

Progress = Callable[[str], None]

_METHODS = ("POST", "PUT", "DELETE", METHOD_SSH, METHOD_DESTROY)
_CT_SUBPATH = re.compile(r"(config|resize|firewall(/.+)?)")
DEFAULT_TASK_TIMEOUT = 1800.0  # seconds; creating a CT from a large template can take a while
DEFAULT_POLL_INTERVAL = 2.0


class ApplyError(Exception):
    """The plan was not (completely) applied."""


class StateChangedError(ApplyError):
    """The node changed since the plan was made, so nothing was applied."""

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines
        details = "\n".join(f"  {line}" for line in lines)
        super().__init__(
            "the node changed since the plan was made; nothing was applied "
            f"(--force plans the configuration again and applies that):\n{details}"
        )


@dataclass(slots=True)
class ApplyResult:
    vmid: int | None
    executed: int  # how many steps ran
    remaining: list[Change]  # what still differs afterwards (empty: the CT matches the config)
    replanned: bool  # True if --force planned the configuration again


@dataclass(slots=True)
class Drift:
    """How the node differs from the state the plan was made from."""

    lines: list[str]  # what changed (empty: nothing)
    blocked: str | None  # a reason that --force cannot override
    api_digest: str | None  # Proxmox's current digest of the CT config


def apply_plan(
    plan: Plan,
    api: Any,
    *,
    force: bool,
    confirm: Confirm,
    progress: Progress,
    color: bool = False,
    shell: NodeShell | None = None,
    task_timeout: float = DEFAULT_TASK_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> ApplyResult:
    """Apply ``plan`` through ``api`` (a proxmoxer API), reporting what happens to ``progress``.

    ``shell`` is the SSH login to the node, which the raw LXC options need.
    """
    if any(check.status == CHECK_FAILED for check in plan.checks):
        raise ApplyError("the plan has failed checks and cannot be applied")
    if not plan.steps:
        progress("Nothing to apply: the plan has no steps.")
        return ApplyResult(plan.vmid, 0, [], False)

    reader = PveReader(api, shell)
    final, replanned = _verified_plan(plan, reader, force=force, confirm=confirm, progress=progress)
    if not final.steps:
        progress("Nothing to apply: the node already matches the configuration.")
        return ApplyResult(final.vmid, 0, [], replanned)

    progress(render_plan(final, color=color))
    vmid = final.vmid if final.vmid is not None else _next_vmid(api)
    steps = [_substitute(step, vmid) for step in final.steps]
    _validate_steps(steps, final.node, vmid)

    progress(f"\nApplying {len(steps)} step(s) to CT {vmid} on node {final.node}:")
    for index, step in enumerate(steps, start=1):
        progress(f"[{index}/{len(steps)}] {step.description}")
        try:
            result = _run(api, step, shell, final.node, vmid)
            if isinstance(result, str) and result.startswith("UPID:"):
                wait_for_task(api, result, task_timeout, poll_interval, sleep, monotonic)
        except ApplyError as exc:
            raise ApplyError(
                f"step {index}/{len(steps)} ({step.description}) failed: {exc}; "
                f"{index - 1} earlier step(s) were applied and are not rolled back"
            ) from exc

    remaining = _remaining_changes(final, vmid, reader)
    return ApplyResult(vmid, len(steps), remaining, replanned)


def start_ct(
    api: Any,
    node: str | None,
    vmid: int,
    *,
    progress: Progress,
    task_timeout: float = DEFAULT_TASK_TIMEOUT,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> bool:
    """Boot the CT unless it already runs (``boot = true``); True if it was started.

    Nothing else is touched: a CT that runs is left running, and ``boot = false`` never stops one.
    """
    guest = next((g for g in PveReader(api).guests() if g.vmid == vmid), None)
    if guest is None or guest.kind != "lxc":
        raise ApplyError(f"cannot boot CT {vmid}: it does not exist")
    if guest.status == "running":
        progress(f"CT {vmid} - {guest.name} is already running.")
        return False
    progress(f"Booting CT {vmid} - {guest.name} ...")
    try:
        result = api(f"nodes/{guest.node}/lxc/{vmid}/status/start").post()
    except (ResourceException, requests.RequestException) as exc:
        raise ApplyError(f"booting CT {vmid} failed: {exc}") from exc
    if isinstance(result, str) and result.startswith("UPID:"):
        wait_for_task(api, result, task_timeout, poll_interval, sleep, monotonic)
    progress(f"CT {vmid} - {guest.name} is running.")
    return True


# --- is the node still as planned? -----------------------------------------------------


def _verified_plan(
    plan: Plan, reader: PveReader, *, force: bool, confirm: Confirm, progress: Progress
) -> tuple[Plan, bool]:
    """The plan to apply: the stored one if the node is unchanged, else (with force) a new one."""
    drift = _find_drift(plan, reader)
    if drift.blocked:
        raise ApplyError(drift.blocked)
    if not drift.lines:
        return _with_current_digest(plan, drift.api_digest), False
    if not force:
        raise StateChangedError(drift.lines)

    progress("The node changed since the plan was made (--force):")
    progress("\n".join(f"  {line}" for line in drift.lines))
    progress("Planning the stored configuration again against the node as it is now.\n")
    desired = dict(plan.desired)
    if plan.vmid is not None:
        desired["vmid"] = plan.vmid
    fresh = plan_desired(
        desired,
        reader,
        config_path=plan.config_file,
        config_sha256=plan.config_sha256,
        confirm=confirm,
        destroy_volumes=any(step.method == METHOD_DESTROY for step in plan.steps),
    )
    if any(check.status == CHECK_FAILED for check in fresh.checks):
        failed = "; ".join(c.detail for c in fresh.checks if c.status == CHECK_FAILED)
        raise ApplyError(f"the configuration cannot be applied to the node as it is now: {failed}")
    return fresh, True


def _find_drift(plan: Plan, reader: PveReader) -> Drift:
    guests = reader.guests()
    if plan.action == ACTION_CREATE:
        return _creation_drift(plan, guests)

    guest = next((g for g in guests if g.vmid == plan.vmid), None)
    if guest is None:
        return Drift([f"CT {plan.vmid} no longer exists"], None, None)
    if guest.kind != "lxc":
        return Drift([], f"ID {plan.vmid} now belongs to a virtual machine ({guest.name})", None)
    if guest.node != plan.node:
        return Drift([f"CT {plan.vmid} moved from node {plan.node} to {guest.node}"], None, None)

    prior = plan.prior or {}  # what the plan compared is what is read again
    current = reader.read_ct(guest, with_firewall="firewall" in prior, with_lxc="lxc" in prior)
    if state_digest(current.canonical) == plan.prior_digest:
        return Drift([], None, current.api_digest)
    lines = _drift_lines(plan.prior or {}, current.canonical)
    return Drift(lines or ["the state of the CT changed"], None, current.api_digest)


def _creation_drift(plan: Plan, guests: list[Guest]) -> Drift:
    """A CT to create: its ID must still be free (or, without one, its hostname unused)."""
    if plan.vmid is not None:
        used = next((g for g in guests if g.vmid == plan.vmid), None)
        if used is not None:
            reason = f"ID {plan.vmid} is now used by {used.kind} {used.name!r}; cannot create a CT over it"
            return Drift([], reason, None)
        return Drift([], None, None)
    lines = [
        f"CT {g.vmid} - {g.name} now exists (the plan assumed no CT is named {plan.hostname!r})"
        for g in guests
        if g.kind == "lxc" and g.name == plan.hostname
    ]
    return Drift(lines, None, None)


def _drift_lines(prior: dict[str, Any], current: dict[str, Any]) -> list[str]:
    lines = []
    for change in diff_config(prior, current, existing=True):
        was = "(unset)" if change.op == OP_REMOVE else shown(change.path, change.after)
        now = "(unset)" if change.op == OP_ADD else shown(change.path, change.before)
        lines.append(f"{change.path}: was {was} when planned, now {now}")
    return lines


def _with_current_digest(plan: Plan, api_digest: str | None) -> Plan:
    """Use Proxmox's current config digest for the optimistic lock in the config update."""
    if api_digest is None:
        return plan
    steps = [
        Step(step.method, step.path, {**step.params, "digest": api_digest}, step.description)
        if step.path.endswith("/config") and "digest" in step.params
        else step
        for step in plan.steps
    ]
    return replace(plan, steps=steps)


# --- running the steps -----------------------------------------------------------------


def _next_vmid(api: Any) -> int:
    try:
        return int(api("cluster/nextid").get())
    except (ResourceException, requests.RequestException) as exc:
        raise ApplyError(f"cannot get a free CT ID: {exc}") from exc


def _substitute(step: Step, vmid: int) -> Step:
    """Fill in the ID of a new CT; step parameters are flat (strings and numbers)."""
    params = {
        key: (
            vmid
            if value == VMID_PLACEHOLDER
            else value.replace(VMID_PLACEHOLDER, str(vmid))
            if isinstance(value, str)
            else value
        )
        for key, value in step.params.items()
    }
    return Step(step.method, step.path.replace(VMID_PLACEHOLDER, str(vmid)), params, step.description)


def _validate_steps(steps: list[Step], node: str | None, vmid: int) -> None:
    """A plan file is executable data: only calls on this CT (or its creation) are allowed."""
    base = f"nodes/{node}/lxc"
    for step in steps:
        if step.method not in _METHODS:
            raise ApplyError(f"unsupported method {step.method!r} in step {step.description!r}")
        if step.method == METHOD_SSH:
            _validate_raw_step(step, f"{base}/{vmid}/raw")
            continue
        if step.method == METHOD_DESTROY:
            _validate_destroy_step(step, f"{base}/{vmid}/config", vmid)
            continue
        if step.method == "POST" and step.path == base:
            if step.params.get("vmid") != vmid:
                raise ApplyError(f"step {step.description!r} would create a different CT ID")
            continue
        prefix = f"{base}/{vmid}/"
        suffix = step.path[len(prefix) :]
        if (
            not step.path.startswith(prefix)
            or not _CT_SUBPATH.fullmatch(suffix)
            or ".." in step.path.split("/")
        ):
            raise ApplyError(f"refusing step with an unexpected API path: {step.path!r}")


def _validate_destroy_step(step: Step, path: str, vmid: int) -> None:
    """Only a disk that Proxmox allocated for this very CT may be destroyed."""
    volume = step.params.get("volume")
    if step.path != path or set(step.params) != {"volume"} or not is_own_volume(str(volume), vmid):
        raise ApplyError(f"refusing to destroy {volume!r}: not a disk of CT {vmid}")


def _run_destroy(api: Any, step: Step, node: str | None, vmid: int) -> Any:
    """Destroy the disk of a removed mount point, once it is an unused disk of the CT.

    The disk is named, not numbered: Proxmox picks the ``unusedN`` slot when the mount point is
    removed. It is only destroyed if exactly one unused entry holds this volume and nothing else
    (rootfs, a mount point) still uses it. Deleting an unused entry destroys its volume.
    """
    volume = step.params["volume"]
    path = f"nodes/{node}/lxc/{vmid}/config"
    try:
        config = api(path).get()
        holders = [
            key
            for key, value in config.items()
            if re.fullmatch(r"rootfs|mp[0-9]+|unused[0-9]+", key) and str(value).split(",")[0] == volume
        ]
        unused = [key for key in holders if key.startswith("unused")]
        if len(unused) != 1 or len(unused) != len(holders):
            raise ApplyError(
                f"{volume} is not exactly one unused disk of CT {vmid} (held by: "
                f"{', '.join(holders) or 'nothing'}); nothing was destroyed"
            )
        params = {"delete": unused[0]}
        if config.get("digest"):
            params["digest"] = config["digest"]
        return api(path).put(**params)
    except (ResourceException, requests.RequestException) as exc:
        raise ApplyError(str(exc)) from exc


def _validate_raw_step(step: Step, path: str) -> None:
    """An edit over SSH only sets the managed lxc.* options, to rules LXC accepts."""
    if step.path != path:
        raise ApplyError(f"refusing step with an unexpected path: {step.path!r}")
    allowed = {*RAW_KEYS.values(), DEVICES_KEY}
    for key, rules in step.params.items():
        if key not in allowed:
            raise ApplyError(f"refusing to set the raw LXC option {key!r}")
        if key == DEVICES_KEY:
            if not isinstance(rules, list) or not all(is_device_entry(rule) for rule in rules):
                raise ApplyError(f"refusing step: devices must be a list of /dev/... entries, got {rules!r}")
        elif not isinstance(rules, list) or not all(is_cgroup_device_rule(rule) for rule in rules):
            raise ApplyError(f"refusing step: {key} must be a list of device rules, got {rules!r}")


def _run_raw(shell: NodeShell | None, step: Step, node: str | None, vmid: int) -> None:
    if shell is None:
        raise ApplyError("raw LXC options are written over SSH, but no SSH login is configured")
    try:
        before = shell.read_ct_config(str(node), vmid)
        text = before
        if DEVICES_KEY in step.params:
            text = replace_devices(text, step.params[DEVICES_KEY])
        options = {key: rules for key, rules in step.params.items() if key != DEVICES_KEY}
        if options:
            text = replace_raw_options(text, options)
        shell.write_ct_config(str(node), vmid, before, text)
    except ShellError as exc:
        raise ApplyError(str(exc)) from exc


def _run(api: Any, step: Step, shell: NodeShell | None, node: str | None, vmid: int) -> Any:
    if step.method == METHOD_DESTROY:
        return _run_destroy(api, step, node, vmid)
    if step.method == METHOD_SSH:
        _run_raw(shell, step, node, vmid)
        return None
    resource = api(step.path)
    try:
        if step.method == "POST":
            return resource.post(**step.params)
        if step.method == "PUT":
            return resource.put(**step.params)
        return resource.delete(**step.params)
    except (ResourceException, requests.RequestException) as exc:
        raise ApplyError(str(exc)) from exc


def wait_for_task(
    api: Any,
    upid: str,
    timeout: float,
    poll_interval: float,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> None:
    node = upid.split(":")[1]
    deadline = monotonic() + timeout
    while True:
        try:
            status = api(f"nodes/{node}/tasks/{upid}/status").get() or {}
        except (ResourceException, requests.RequestException) as exc:
            raise ApplyError(f"cannot read the state of task {upid}: {exc}") from exc
        if status.get("status") == "stopped":
            exitstatus = str(status.get("exitstatus", ""))
            if exitstatus == "OK" or exitstatus.startswith("WARNINGS"):
                return
            raise ApplyError(f"task failed ({exitstatus}){_task_log_tail(api, node, upid)}")
        if monotonic() >= deadline:
            raise ApplyError(f"task {upid} did not finish within {timeout:g} seconds")
        sleep(poll_interval)


def _task_log_tail(api: Any, node: str, upid: str) -> str:
    try:
        lines = api(f"nodes/{node}/tasks/{upid}/log").get(limit=20) or []
    except (ResourceException, requests.RequestException) as exc:
        return f" (the task log is not available: {exc})"
    text = "\n".join(f"    {line.get('t', '')}" for line in lines[-10:])
    return f"; last log lines:\n{text}" if text else ""


def _remaining_changes(plan: Plan, vmid: int, reader: PveReader) -> list[Change]:
    """Plan the configuration again: what is left to do after applying (should be nothing)."""
    check = plan_desired(
        {**plan.desired, "vmid": vmid},
        reader,
        config_path=plan.config_file,
        config_sha256=plan.config_sha256,
        confirm=lambda guest: True,
    )
    return check.changes
