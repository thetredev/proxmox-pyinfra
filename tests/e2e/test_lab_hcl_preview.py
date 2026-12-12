"""``ct diff --hcl``: the preview of ``ct apply --hcl`` against a real container (``pytest --end-to-end``; developers
only). CT 9119 is created stopped and never booted, so this runs the same with and without KVM. A preview reads the
node (for the stored plan's checks it does not: it reads nothing), so the node is checked before and after.
"""

import pytest

from proxmox import cli

pytestmark = pytest.mark.filterwarnings("ignore::urllib3.exceptions.InsecureRequestWarning")

VMID = 9119
START = "\nmemory {\n  dedicated = 256\n  swap      = 0\n}\n"
WANTED = '\nmemory {\n  dedicated = 384\n  swap      = 128\n}\ntags = ["e2e", "lab"]\n'


@pytest.fixture
def snapshots(software):
    """The --snapshots option of the commands that change a CT: off without KVM (two tasks less per change)."""
    return ("--snapshots", "off") if software else ()


def test_a_preview_shows_the_picked_changes_and_changes_nothing_on_the_node(cts, lab_api, capsys, snapshots):
    status, _ = cts.create(VMID, START, *snapshots)
    assert status == 0
    wanted = cts.file(VMID, WANTED, size="2G")
    diff = cts.directory / "preview.bin"
    assert cli.main(["ct", "plan", str(wanted), "--yes", "--output", str(diff)]) == 0
    stored = diff.read_bytes()
    capsys.readouterr()

    assert cli.main(["ct", "diff", str(diff), "--hcl", "memory.dedicated"]) == 0

    captured = capsys.readouterr()
    assert "preview of --hcl memory.dedicated: nothing is applied and the node is not read" in captured.err
    assert "Not applied (not selected by --hcl memory.dedicated): " in captured.err
    assert "tags" in captured.err  # left out: listed, not shown as a change
    changes = captured.out.split("Changes:")[1].split("Plan:")[0]
    assert "memory.dedicated" in changes and "tags" not in changes
    config = lab_api.config(VMID)
    assert (config["memory"], config["swap"]) == (256, 0) and "tags" not in config
    assert diff.read_bytes() == stored


def test_a_preview_with_an_assignment_shows_the_value_and_the_node_keeps_its_own(cts, lab_api, capsys, snapshots):
    status, _ = cts.create(VMID, START, *snapshots)
    assert status == 0
    wanted = cts.file(VMID, WANTED, size="2G")
    diff = cts.directory / "assigned.bin"
    assert cli.main(["ct", "plan", str(wanted), "--yes", "--output", str(diff)]) == 0
    capsys.readouterr()

    assert cli.main(["ct", "diff", str(diff), "--hcl", "memory.dedicated=1024"]) == 0

    assert "1024" in capsys.readouterr().out
    assert lab_api.config(VMID)["memory"] == 256  # the preview applied nothing

    # a selector that picks no change of the diff file is an error, as for apply (the hostname is the same)
    assert cli.main(["ct", "diff", str(diff), "--hcl", "hostname"]) == 1
    assert "--hcl hostname picks no change of the diff file" in capsys.readouterr().err
