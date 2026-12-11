"""``proxmox vm ...`` against a real VM on the lab (``pytest --end-to-end``; developers only).

The VMs have a blank disk and are never started, so these tests cost the same with KVM and without it
(``--software``). They need ``PROXMOX_E2E_STORAGE`` (a storage that holds VM images); no template is used.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from proxmoxer import ResourceException

from e2e_cts import LabApi
from proxmox import cli
from proxmox.lab import ENV_STORAGE

pytestmark = pytest.mark.filterwarnings("ignore::urllib3.exceptions.InsecureRequestWarning")

VMID = 9120
SHRINK_VMID = 9121
BASE = 'name = "e2e-vm-{vmid}"\nvmid = {vmid}\nostype = "l26"\n\nmemory {{\n  dedicated = {memory}\n}}\n'
DISK = '\ndisk "{slot}" {{\n  storage = "{storage}"\n  size    = "{size}"\n}}\n'


@dataclass
class Vms:
    storage: str
    directory: Path
    created: list[int] = field(default_factory=list)

    def file(self, vmid: int, *, memory: int = 128, disks: dict[str, str] | None = None, extra: str = "") -> Path:
        """A VM definition with a blank disk (``scsi0`` of 1G by default) on the lab's storage."""
        text = BASE.format(vmid=vmid, memory=memory)
        for slot, size in (disks or {"scsi0": "1G"}).items():
            text += DISK.format(slot=slot, storage=self.storage, size=size)
        path = self.directory / f"vm{vmid}-{memory}-{abs(hash((text, extra)))}.hcl"
        path.write_text(text + extra, encoding="utf-8")
        return path

    def create(self, vmid: int, path: Path, *options: str) -> int:
        """Plan and apply a new VM; the apply's exit status. The VM is destroyed at the end of the test."""
        self.created.append(vmid)
        diff = self.directory / f"vm{vmid}.bin"
        status = cli.main(["vm", "plan", str(path), "--yes", "--output", str(diff)])
        return status if status != 0 else cli.main(["vm", "apply", str(diff), "--yes", *options])


@pytest.fixture
def vms(lab_api: LabApi, e2e_env, tmp_path: Path) -> Iterator[Vms]:
    storage = e2e_env.get(ENV_STORAGE)
    if not storage:
        pytest.skip(f"set {ENV_STORAGE} to run tests that create virtual machines")
    made = Vms(storage, tmp_path)
    try:
        yield made
    finally:
        for vmid in made.created:
            cli.main(["vm", "destroy", "--id", str(vmid), "--force", "--prune"])


def config_of(lab_api: LabApi, vmid: int) -> dict:
    return lab_api.client(f"nodes/{lab_api.node}/qemu/{vmid}/config").get()


def main(capsys, *arguments: str) -> tuple[int, str, str]:
    """``proxmox ARGUMENTS``: the exit status, standard output and standard error."""
    capsys.readouterr()
    status = cli.main(list(arguments))
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def test_a_vm_is_created_changed_and_destroyed(vms, lab_api, capsys):
    off = ("--snapshots", "off")
    assert vms.create(VMID, vms.file(VMID), *off) == 0
    config = config_of(lab_api, VMID)
    assert (config["name"], int(config["memory"])) == (f"e2e-vm-{VMID}", 128)
    assert "size=1G" in config["scsi0"]

    # nothing left to change
    status, out, _ = main(capsys, "vm", "plan", str(vms.file(VMID)), "--yes")
    assert status == 0
    assert "matches the configuration" in out

    # more memory, a bigger disk, a second disk and tags, all in one apply
    extra = 'tags = ["e2e"]\n'
    wanted = vms.file(VMID, memory=256, disks={"scsi0": "2G", "scsi1": "1G"}, extra=extra)
    status, _, err = main(capsys, "vm", "apply", str(wanted), "--plan", "--yes", *off)
    assert status == 0, err
    config = config_of(lab_api, VMID)
    assert (int(config["memory"]), config["tags"]) == (256, "e2e")
    assert "size=2G" in config["scsi0"] and "size=1G" in config["scsi1"]

    # a removed disk is detached, not destroyed
    detached = vms.file(VMID, memory=256, disks={"scsi0": "2G"}, extra=extra)
    status, out, _ = main(capsys, "vm", "plan", str(detached), "--yes")
    assert status == 0
    assert "stays as an unused disk of the VM" in out
    status, _, err = main(capsys, "vm", "apply", str(detached), "--plan", "--yes", *off)
    assert status == 0, err
    config = config_of(lab_api, VMID)
    assert "scsi1" not in config and "unused0" in config

    # the container commands do not touch a VM
    assert cli.main(["ct", "destroy", "--id", str(VMID), "--force"]) == 1
    assert config_of(lab_api, VMID)["name"] == f"e2e-vm-{VMID}"

    lab_api.wait_until_listed_as(f"e2e-vm-{VMID}")  # the cluster list lags: a destroy by name needs the name in it
    status, _, err = main(capsys, "vm", "destroy", "--hostname", f"e2e-vm-{VMID}", "--force", "--prune")
    assert status == 0, err
    assert "is destroyed" in err
    with pytest.raises(ResourceException):  # the node no longer knows the VM
        config_of(lab_api, VMID)


def test_a_disk_cannot_shrink_and_a_missing_bridge_fails_its_check(vms, capsys):
    off = ("--snapshots", "off")
    assert vms.create(SHRINK_VMID, vms.file(SHRINK_VMID, disks={"scsi0": "2G"}), *off) == 0

    status, out, _ = main(capsys, "vm", "plan", str(vms.file(SHRINK_VMID, disks={"scsi0": "1G"})), "--yes")
    assert status == 1
    assert "cannot shrink" in out

    bridge = '\nnetwork "net0" {\n  bridge = "vmbr99"\n}\n'
    status, out, err = main(
        capsys, "vm", "plan", str(vms.file(SHRINK_VMID, disks={"scsi0": "2G"}, extra=bridge)), "--yes"
    )
    assert status == 1
    assert "[FAILED]" in out, err
