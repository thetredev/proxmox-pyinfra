"""configs/vm.hcl documents every VM option; keep it correct and complete (same convention as ct.hcl)."""

from pathlib import Path

import pytest

from proxmox.vm import load_vm_config
from test_ct_reference import enable_all_examples
from vm_helpers import assert_uses_every_vm_option

REFERENCE = Path(__file__).resolve().parents[1] / "configs" / "vm.hcl"


@pytest.fixture
def everything_enabled(isolated_cwd: Path) -> Path:
    path = isolated_cwd / "all.hcl"
    path.write_text(enable_all_examples(REFERENCE.read_text(encoding="utf-8")), encoding="utf-8")
    return path


def test_reference_is_a_valid_minimal_vm():
    data = load_vm_config(REFERENCE)

    assert set(data) == {"name", "ostype", "cpu", "memory", "disk", "network"}
    assert data["name"] == "app"
    assert data["ostype"] == "l26"
    assert data["disk"] == [{"scsi0": {"storage": "local-lvm", "size": "8G"}}]


def test_reference_with_every_example_enabled_is_valid(everything_enabled):
    load_vm_config(everything_enabled)


def test_reference_documents_every_schema_option(everything_enabled):
    assert_uses_every_vm_option(load_vm_config(everything_enabled))


def test_reference_examples_are_all_disabled_by_default():
    active = [
        line
        for line in REFERENCE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    assert not any(line.lstrip().startswith(("firewall", "agent", "efi_disk", "tpm")) for line in active)


def test_reference_comment_lines_use_one_of_the_two_styles():
    for number, line in enumerate(REFERENCE.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("#") and stripped != "#":
            assert stripped.startswith(("##", "# ")), f"vm.hcl:{number}: {line!r}"
