"""Snapshots of a CT: ``proxmox ct snapshot`` / ``ct rollback``, and the safety net of every change.

Every command that changes a CT (apply, bootstrap, boot, configure, the power commands) takes a
snapshot first, through the same routine ``ct snapshot`` uses (``Snapshots.create``). Each change
("thing") is wrapped in ``Snapshots.around``:

- default: snapshot, do the thing, remove the snapshot, snapshot, do the next thing, ... At most
  one snapshot of this tool exists at a time, so they are never nested.
- ``nested`` (only ever by the user's explicit ``--snapshots nested``): snapshot, thing, snapshot, thing, ...
  and all of them are removed together once everything succeeded.

If a thing fails, its snapshot (and, nested, the earlier ones) is kept and named, so the user can go
back with ``proxmox ct rollback``. Only snapshots this run made are ever removed, never one that was
there before. Proxmox always chains snapshots, so a CT that already has snapshots of its own gets
ours on top of them; "nested" only describes the snapshots of this tool.
"""

import argparse
import re
import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from typing import Any

from proxmox.ct_state import KIND_CT, GuestKind, guest_path
from proxmox.pve import Api
from proxmox.report import Progress, sanitize
from proxmox.tasks import DEFAULT_TIMING, ApplyError, Timing, api_errors, run_task

SNAPSHOT_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,39}")  # what Proxmox accepts
NAME_PREFIX = "proxmox"
CURRENT = "current"  # the pseudo entry of the snapshot list that is the CT's present state


def oldest_first(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Snapshots (without ``current``) oldest first: by ``snaptime``, which has a resolution of one second, so two
    snapshots taken within the same second are told apart by the chain: a snapshot comes after its ``parent``."""
    by_name = {entry.get("name"): entry for entry in entries}

    def depth(entry: dict[str, Any]) -> int:
        seen: set[Any] = set()
        parent = entry.get("parent")
        while parent in by_name and parent not in seen:
            seen.add(parent)
            parent = by_name[parent].get("parent")
        return len(seen)

    return sorted(entries, key=lambda entry: (entry.get("snaptime", 0), depth(entry)))


def snapshot_name(text: str) -> str:
    """An argparse ``type``: a snapshot name Proxmox accepts."""
    if not SNAPSHOT_NAME.fullmatch(text) or text == CURRENT:
        raise argparse.ArgumentTypeError(
            f"not a snapshot name: {text!r} (a letter, then letters, digits, - and _; at most 40 characters)"
        )
    return text


@dataclass(frozen=True, slots=True)
class SnapshotOptions:
    """What the command line says about snapshots (``--snapshots off|atomic|nested``)."""

    enabled: bool = True
    nested: bool = False  # never implied: only the user's --snapshots nested turns it on


class Attempt:
    """One guarded change: ``failed()`` marks a change that did not raise but did not succeed (an exit status)."""

    def __init__(self, name: str | None) -> None:
        self.name = name  # the snapshot taken before the change (None: snapshots are off)
        self.ok = True

    def failed(self) -> None:
        self.ok = False


class Snapshots:
    """The snapshots of one CT (a guest of ``kind``), as far as this run is concerned."""

    def __init__(
        self,
        api: Api,
        *,
        options: SnapshotOptions = SnapshotOptions(),
        progress: Progress,
        timing: Timing = DEFAULT_TIMING,
        clock: Callable[[], float] = time.time,
        kind: str = KIND_CT,
    ) -> None:
        self.api = api
        self.kind = kind
        self.noun = GuestKind(kind).noun
        self.options = options
        self.progress = progress
        self.timing = timing
        self.clock = clock
        self.node: str | None = None
        self.vmid: int | None = None
        self.kept: list[str] = []  # snapshots this run made and has not removed (oldest first)
        self._stamp: str | None = None
        self._count = 0

    # --- the CT --------------------------------------------------------------------

    def bind(self, node: str | None, vmid: int) -> None:
        """Say which CT the snapshots are of (a new CT only has an ID once the apply has chosen it)."""
        self.node, self.vmid = node, vmid

    def _path(self, *more: str) -> str:
        if self.node is None or self.vmid is None:
            raise ValueError("snapshots need to know the CT first")
        return guest_path(self.node, self.kind, self.vmid, "snapshot", *more)

    # --- the routine -----------------------------------------------------------------

    def entries(self) -> list[dict[str, Any]]:
        """The snapshots of the CT, oldest first, without the ``current`` entry."""
        try:
            entries = self.api(self._path()).get() or []
        except api_errors() as exc:
            raise ApplyError(f"cannot list the snapshots of {self.noun} {self.vmid}: {exc}") from exc
        found = [entry for entry in entries if entry.get("name") != CURRENT]
        return oldest_first(found)

    def create(self, description: str, name: str | None = None) -> str:
        """Take a snapshot (the routine behind ``ct snapshot`` and every change); its name."""
        if name is None:
            name = self._next_name()
        run_task(
            self.api,
            "POST",
            self._path(),
            {"snapname": name, "description": description},
            failure=f"cannot take snapshot {name} of {self.noun} {self.vmid}",
            timing=self.timing,
        )
        self.progress(f"--> snapshot: {name}, {description}")
        return name

    def delete(self, name: str) -> None:
        run_task(
            self.api,
            "DELETE",
            self._path(name),
            failure=f"cannot remove snapshot {name} of {self.noun} {self.vmid}",
            timing=self.timing,
        )

    def rollback(self, name: str) -> None:
        """Put the CT back to the state of snapshot ``name``."""
        run_task(
            self.api,
            "POST",
            self._path(name, "rollback"),
            failure=f"cannot roll {self.noun} {self.vmid} back to snapshot {name}",
            timing=self.timing,
        )

    def _next_name(self) -> str:
        if self._stamp is None:
            self._stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
        self._count += 1
        return f"{NAME_PREFIX}-{self._stamp}-{self._count}"

    # --- around a change ---------------------------------------------------------------

    def around(self, what: str) -> AbstractContextManager[Attempt]:
        """Take a snapshot, then (on success, unless nested) remove it again. See the module text."""
        if not self.options.enabled:
            return nullcontext(Attempt(None))
        return self._around(what)

    @contextmanager
    def _around(self, what: str) -> Generator[Attempt]:
        name = self.create(f"proxmox-cli: before {what}")
        self.kept.append(name)
        attempt = Attempt(name)
        yield attempt  # an exception goes on to ``run``, which names the snapshots that were kept
        if attempt.ok and not self.options.nested:
            self.delete(name)
            self.kept.remove(name)
            self.progress(f"Removed snapshot {name}.")

    def run(self, action: Callable[[], int]) -> int:
        """Run ``action`` (it returns an exit status); afterwards remove what nested left, or say what was kept.

        The snapshots are removed when the status is 0; after a failure (a status, or an exception) they
        stay and are named.
        """
        try:
            status = action()
        except BaseException:
            self.report_kept()
            raise
        if status == 0:
            self.finish()
        else:
            self.report_kept()
        return status

    def finish(self) -> None:
        """Remove the snapshots that ``nested`` kept (everything went well)."""
        for name in list(self.kept):
            self.delete(name)
            self.kept.remove(name)
        if self.options.enabled and self.options.nested:
            self.progress("Removed the snapshots of this run.")

    def report_kept(self) -> None:
        """Name the snapshots that stay because a change failed, and how to go back."""
        if not self.kept:
            return
        names = ", ".join(self.kept)
        self.progress(
            f"Kept snapshot(s) of {self.noun} {self.vmid}: {names}. The last one is the state before the change that "
            f"failed: go back with `proxmox ct rollback {self.vmid} --snapshot {self.kept[-1]}`."
        )


def guarded(snapshots: Snapshots | None, what: str) -> AbstractContextManager[Attempt]:
    """``snapshots.around(what)``, or nothing without snapshots."""
    return snapshots.around(what) if snapshots is not None else nullcontext(Attempt(None))


def describe(entry: dict[str, Any]) -> str:
    """One line for a snapshot of the list (the name and its description, safe for the terminal)."""
    text = sanitize(str(entry.get("description", "")).strip())
    return f"{entry['name']}" + (f" ({text})" if text else "")
