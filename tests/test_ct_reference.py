"""configs/ct.hcl documents every CT option; keep it correct and complete.

Convention in that file: lines starting with ``##`` are explanations, lines starting with a
single ``# `` are disabled example code.
"""

import re
from pathlib import Path

import pytest

from proxmox.ct import load_ct_config
from schema_helpers import assert_uses_every_schema_option

REFERENCE = Path(__file__).resolve().parents[1] / "configs" / "ct.hcl"


def enable_all_examples(text: str) -> str:
    """Remove the leading "# " of every disabled example line (``##`` lines stay comments)."""
    return re.sub(r"^(\s*)# (.*)$", r"\1\2", text, flags=re.MULTILINE)


@pytest.fixture
def everything_enabled(isolated_cwd: Path) -> Path:
    path = isolated_cwd / "all.hcl"
    path.write_text(enable_all_examples(REFERENCE.read_text(encoding="utf-8")), encoding="utf-8")
    return path


def test_reference_is_a_valid_minimal_app():
    data = load_ct_config(REFERENCE)

    assert set(data) == {"hostname", "ostemplate", "ostype", "cpu", "memory", "rootfs", "network"}
    assert data["hostname"] == "app"
    assert data["ostype"] == "centos"
    assert data["ostemplate"].startswith("local:vztmpl/almalinux-9-default_")
    assert data["rootfs"] == [{"storage": "local-lvm", "size": "8G"}]


def test_reference_with_every_example_enabled_is_valid(everything_enabled):
    load_ct_config(everything_enabled)


def test_reference_documents_every_schema_option(everything_enabled):
    assert_uses_every_schema_option(load_ct_config(everything_enabled))


def test_reference_examples_are_all_disabled_by_default():
    active = [
        line
        for line in REFERENCE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    # a minimal app: only the options of the first lines, nothing from the examples
    assert not any(line.lstrip().startswith(("firewall", "dns", "device")) for line in active)


def test_reference_comment_lines_use_one_of_the_two_styles():
    """Every comment line is either an explanation (##) or an example (# followed by a space)."""
    for number, line in enumerate(REFERENCE.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("#") and stripped != "#":
            assert stripped.startswith(("##", "# ")), f"ct.hcl:{number}: {line!r}"
