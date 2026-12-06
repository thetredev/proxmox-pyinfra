"""The ``bootstrap`` block of a CT definition: shell scripts that run once, when a CT is created.

``initial`` runs on the PVE host in the CT's root file system with ``systemd-nspawn`` while the
CT is stopped and NOT booted (the volumes are mounted with ``pct mount``). Then the CT is started
and ``booted`` runs inside it with ``pct exec``. Everything runs on the node over the SSH login
of ``NodeShell`` (root); the package ``systemd-container`` has to be installed there for
``initial``. The CT is never checked for an address or for internet access: ``pct exec`` is
simply tried until it gets in.
"""

import re
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from proxmoxer import ResourceException

from proxmox.apply import DEFAULT_POLL_INTERVAL, ApplyError, Progress, start_ct
from proxmox.config import ConfigError
from proxmox.ct_state import Guest, PveReader
from proxmox.destroy import stop_ct
from proxmox.ssh import NodeShell

ENTER_TIMEOUT = 120.0  # seconds that `pct exec` is retried before the CT counts as unreachable
UNPRIVILEGED_BASE = 100000  # the first host ID of an unprivileged CT's ID range, as on every PVE
UNPRIVILEGED_RANGE = 65536
_MOUNT_PATH = re.compile(r"'([^']+)'")


def nspawn_command(root: str, script: str, *, unprivileged: bool) -> list[str]:
    """``systemd-nspawn`` running ``script`` in ``root``, not booted, without a console.

    An unprivileged CT's files belong to the user IDs of its range, so the user namespace is
    given the same range and nothing is changed in the file system (``--private-users-ownership=off``).
    """
    command = ["systemd-nspawn", "--quiet", "--register=no", "--pipe", "-D", root]
    if unprivileged:
        command += [
            f"--private-users={UNPRIVILEGED_BASE}:{UNPRIVILEGED_RANGE}",
            "--private-users-ownership=off",
        ]
    return [*command, "/bin/sh", "-e", "-c", script]


def pct_exec_command(vmid: int, script: str) -> list[str]:
    return ["pct", "exec", str(vmid), "--", "/bin/sh", "-e", "-c", script]


def mounted_root(output: str, vmid: int) -> str:
    """The directory ``pct mount`` printed (``mounted CT 100 in '/var/lib/lxc/100/rootfs'``)."""
    match = _MOUNT_PATH.search(output)
    return match.group(1) if match else f"/var/lib/lxc/{vmid}/rootfs"


def bootstrap_ct(
    api: Any,
    shell: NodeShell | None,
    guest: Guest,
    block: Mapping[str, Sequence[str]],
    *,
    progress: Progress,
    enter_timeout: float = ENTER_TIMEOUT,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> None:
    """Run the ``initial`` then the ``booted`` scripts of ``block``; the CT runs afterwards.

    Raises ApplyError if a script fails (the CT is left as it is) or ``pct exec`` never gets in,
    ConfigError if there is no SSH login to the node.
    """
    if shell is None:
        raise ConfigError(
            "bootstrap runs commands on the PVE node: set PROXMOX_SSH_PUBKEY (the SSH login to the "
            "node, as root)"
        )
    initial = list(block.get("initial", []))
    booted = list(block.get("booted", []))
    label = f"CT {guest.vmid} - {guest.name}"

    if initial:
        current = _current(api, guest)
        if current.status == "running":
            progress(f"{label} is running; stopping it for the bootstrap (initial) scripts.")
            stop_ct(api, current, force=False, progress=progress)
        _run_initial(api, shell, guest, initial, progress)

    start_ct(api, guest.node, guest.vmid, progress=progress)

    if booted:
        _enter(shell, guest, enter_timeout, sleep, monotonic)
        progress(f"Bootstrapping {label} ...")
        for position, script in enumerate(booted, start=1):
            progress(f"Running booted script {position}/{len(booted)} ...")
            _run(shell, pct_exec_command(guest.vmid, script), f"booted script {position}")


def _current(api: Any, guest: Guest) -> Guest:
    current = next((g for g in PveReader(api).guests() if g.vmid == guest.vmid), None)
    if current is None:
        raise ApplyError(f"CT {guest.vmid} no longer exists")
    return current


def _run_initial(api: Any, shell: NodeShell, guest: Guest, scripts: list[str], progress: Progress) -> None:
    try:
        unprivileged = bool(int((api(f"nodes/{guest.node}/lxc/{guest.vmid}/config").get() or {}).get("unprivileged", 0)))
    except (ResourceException, ValueError) as exc:
        raise ApplyError(f"cannot read the config of CT {guest.vmid}: {exc}") from exc

    stdout, stderr, status = shell.run(["pct", "mount", str(guest.vmid)])
    if status != 0:
        raise ApplyError(f"pct mount {guest.vmid} failed: {_last_line(stderr or stdout, status)}")
    root = mounted_root(stdout + stderr, guest.vmid)
    try:
        for position, script in enumerate(scripts, start=1):
            progress(f"Running initial script {position}/{len(scripts)} in {root} (systemd-nspawn, not booted) ...")
            _run(shell, nspawn_command(root, script, unprivileged=unprivileged), f"initial script {position}")
    finally:
        # also after a failed script: a mounted CT cannot be started
        _, unmount_error, unmount_status = shell.run(["pct", "unmount", str(guest.vmid)])
        if unmount_status != 0:
            progress(f"warning: pct unmount {guest.vmid} failed: {_last_line(unmount_error, unmount_status)}")


def _enter(
    shell: NodeShell, guest: Guest, timeout: float, sleep: Callable[[float], None], monotonic: Callable[[], float]
) -> None:
    """Try ``pct exec`` until it gets in: no check of the CT's state, address or internet."""
    deadline = monotonic() + timeout
    while True:
        _, stderr, status = shell.run(pct_exec_command(guest.vmid, "true"))
        if status == 0:
            return
        if monotonic() >= deadline:
            raise ApplyError(
                f"pct exec cannot get into CT {guest.vmid} after {timeout:g} seconds: "
                f"{_last_line(stderr, status)}"
            )
        sleep(DEFAULT_POLL_INTERVAL / 2)


def _run(shell: NodeShell, command: list[str], what: str) -> None:
    stdout, stderr, status = shell.run(command)
    for line in (stdout + stderr).splitlines():
        print(f"  | {line}")
    if status != 0:
        raise ApplyError(f"bootstrap {what} failed with exit status {status}")


def _last_line(text: str, status: int) -> str:
    lines = text.strip().splitlines()
    return lines[-1] if lines else f"exit status {status}"
