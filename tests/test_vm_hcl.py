import copy
from pathlib import Path

import pytest

from proxmox import vm_schema as schema
from proxmox.vm import load_vm_config
from proxmox.vm_hcl import render_vm
from proxmox.vm_model import canonicalize, diff_config
from vm_helpers import FULL_VM


def written(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "out.hcl"
    path.write_text(text, encoding="utf-8")
    return path


def file_state(tmp_path: Path) -> dict:
    """What a VM with every option looks like on the node: the full sample, without what is only a file's."""
    canonical = canonicalize(load_vm_config(written(tmp_path, FULL_VM)))
    for option in schema.TOP_LEVEL:
        if option.tool or option.create_only:
            canonical.pop(option.name, None)
    for disk in canonical["disks"].values():
        disk.pop("import_from", None)
    return canonical


@pytest.mark.parametrize("unique", [False, True])
@pytest.mark.parametrize("with_defaults", [False, True])
def test_every_option_survives_the_trip_to_hcl_and_back(tmp_path, unique, with_defaults):
    state = file_state(tmp_path)
    rendered = render_vm(state, vmid=205, unique=unique, with_defaults=with_defaults)
    assert rendered.skipped == []

    reloaded = canonicalize(load_vm_config(written(tmp_path, rendered.text)))

    assert reloaded.pop("vmid") == 205
    expected = copy.deepcopy(state)
    if unique:  # what makes the VM unique is not written
        for network in expected["networks"].values():
            network.pop("mac_address", None)
    # a file with the same options in both directions: what is in one is in the other
    for disk in (*reloaded["disks"].values(), *expected["disks"].values()):
        if unique:
            disk.pop("volume", None)
    assert diff_config(reloaded, expected, existing=True) == []
    assert diff_config(expected, reloaded, existing=True) == []


def test_the_text_is_the_same_every_time(tmp_path):
    state = file_state(tmp_path)
    assert render_vm(state).text == render_vm(copy.deepcopy(state)).text


def test_defaults_are_left_out_unless_asked_for():
    state = {
        "name": "a",
        "tablet": True,
        "ostype": "other",
        "tags": [],
        "memory": {"dedicated": 512},
        "disks": {"scsi0": {"volume": "s:vm-1-disk-0", "storage": "s", "size": "8G", "backup": True}},
    }

    text = render_vm(state).text

    assert 'name = "a"' in text and "tablet" not in text and "ostype" not in text and "memory" not in text
    assert "backup" not in text and 'volume = "s:vm-1-disk-0"' in text and "storage" not in text.split("disk")[1]
    wide = render_vm(state, with_defaults=True).text
    assert "tablet" in wide and "ostype" in wide and "backup" in wide and "dedicated" in wide


def test_a_text_hcl_cannot_write_is_left_out_and_named():
    rendered = render_vm({"name": "a", "description": "cost: %{x}"}, header=["the header"])

    assert "description" not in rendered.text.split("\n\n")[-1]
    assert rendered.skipped == ["description: the text contains '%{', which HCL2 cannot write literally"]
    assert rendered.text.startswith("# the header\n#\n# Left out")


def test_a_vm_without_blocks_or_firewall_is_just_its_attributes():
    assert render_vm({"name": "a"}).text == 'name = "a"\n'
