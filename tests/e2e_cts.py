"""Helpers of the end-to-end tests that create containers on the lab VM (each test uses its own CT ID)."""

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from proxmox import cli
from proxmox.snapshot import oldest_first

CT_FILE = Path(__file__).resolve().parent / "ct" / "e2e.hcl"  # nesting is always enabled in it
TEMPLATE = "local:vztmpl/CHANGE-template.tar.xz"  # the placeholders of that file
STORAGE = "local-lvm"
DEFAULT_VMID = 9100
SNAPSHOT_LINE = "--> snapshot: "  # how every snapshot is announced


def ct_definition(
    path: Path, template: str, storage: str, *, vmid: int = DEFAULT_VMID, extra: str = "", size: str = "1G"
) -> Path:
    """tests/ct/e2e.hcl with the lab's template and storage, this CT ID, and ``extra`` HCL appended."""
    text = CT_FILE.read_text(encoding="utf-8")
    text = text.replace(TEMPLATE, template).replace(STORAGE, storage)
    text = text.replace(f"vmid       = {DEFAULT_VMID}", f"vmid       = {vmid}")
    text = text.replace('size    = "1G"', f'size    = "{size}"')
    text = text.replace('"e2e-ct"', f'"e2e-ct-{vmid}"')
    path.write_text(text + extra, encoding="utf-8")
    return path


def run(capsys: Any, *arguments: str) -> tuple[int, str]:
    """``proxmox ARGUMENTS``: the exit status and what it said on standard error."""
    capsys.readouterr()
    status = cli.main(list(arguments))
    return status, capsys.readouterr().err


def snapshot_lines(err: str) -> list[str]:
    """The snapshots a command announced (``--> snapshot: NAME, DESCRIPTION``)."""
    return [line for line in err.splitlines() if line.startswith(SNAPSHOT_LINE)]


@dataclass
class LabApi:
    client: Any
    node: str

    def snapshots(self, vmid: int) -> list[str]:
        """The snapshots of a CT on the node, oldest first, without the ``current`` pseudo entry."""
        entries = self.client(f"nodes/{self.node}/lxc/{vmid}/snapshot").get() or []
        return [e["name"] for e in oldest_first([e for e in entries if e["name"] != "current"])]

    def wait_until_listed_as(self, name: str, timeout: float = 90.0) -> None:
        """Wait until the cluster list shows a CT under its host name (it first shows the default ``CT<ID>``)."""
        deadline = time.monotonic() + timeout
        while name not in [r.get("name") for r in self.client("cluster/resources").get(type="vm") or []]:
            assert time.monotonic() < deadline, f"the cluster list does not show {name} after {timeout:g} s"
            time.sleep(2)

    def config(self, vmid: int) -> dict[str, Any]:
        return self.client(f"nodes/{self.node}/lxc/{vmid}/config").get()

    def set_config(self, vmid: int, **options: Any) -> None:
        self.client(f"nodes/{self.node}/lxc/{vmid}/config").put(**options)


@dataclass
class Cts:
    """Creates containers from tests/ct/e2e.hcl and destroys them again when the test is over."""

    template: str
    storage: str
    directory: Path
    created: list[int] = field(default_factory=list)

    def file(self, vmid: int, extra: str = "", size: str = "1G") -> Path:
        path = self.directory / f"ct{vmid}-{size}-{abs(hash(extra))}.hcl"
        return ct_definition(path, self.template, self.storage, vmid=vmid, extra=extra, size=size)

    def create(self, vmid: int, extra: str = "", *options: str) -> tuple[int, Path]:
        """Plan and apply a new CT; the apply's exit status. The CT is destroyed at the end of the test."""
        config = self.file(vmid, extra)
        self.created.append(vmid)
        diff = self.directory / f"ct{vmid}.bin"
        status = cli.main(["ct", "plan", str(config), "--yes", "--output", str(diff)])
        if status != 0:
            return status, config
        return cli.main(["ct", "apply", str(diff), "--yes", *options]), config

    def destroy_all(self) -> None:
        for vmid in self.created:
            cli.main(["ct", "destroy", "--id", str(vmid), "--force"])
