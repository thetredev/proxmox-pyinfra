"""``ct apply --hcl path=value`` on a real container (``pytest --end-to-end``; developers only).

Two CTs (9117, 9118) are created stopped and never booted, so this runs the same with and without KVM. The diff file
is never changed by an assignment: the tests check the node after each apply, and that a diff file stays byte for byte
the same. Only the lab's own bridge (``vmbr0``) is used; ``no-such-bridge`` is a bridge the node lacks.
"""

import pytest

from proxmox import cli

pytestmark = pytest.mark.filterwarnings("ignore::urllib3.exceptions.InsecureRequestWarning")

VMID = 9117
NETWORK_VMID = 9118
START = "\nmemory {\n  dedicated = 256\n  swap      = 0\n}\n"
WANTED = '\nmemory {\n  dedicated = 384\n  swap      = 128\n}\ntags = ["e2e", "lab"]\ndescription = "wanted"\n'
NET0 = 'network "net0" {\n  name   = "eth0"\n  bridge = "vmbr0"\n  ip     = "192.0.2.20/24"\n}\n'
NET1 = 'network "net1" {\n  name   = "eth1"\n  bridge = "vmbr0"\n}\n'
NETWORK_WANTED = NET0 + NET1 + "\nmemory {\n  dedicated = 384\n}\n"


@pytest.fixture
def snapshots(software):
    """The --snapshots option of the commands that change a CT: off without KVM (two tasks less per change)."""
    return ("--snapshots", "off") if software else ()


def _err(capsys) -> str:
    return capsys.readouterr().err


def test_an_assignment_sets_its_value_and_the_rest_of_the_diff_file_is_left_out(cts, lab_api, capsys, snapshots):
    status, _ = cts.create(VMID, START, *snapshots)
    assert status == 0
    wanted = cts.file(VMID, WANTED, size="2G")
    diff = cts.directory / "assign.bin"
    assert cli.main(["ct", "plan", str(wanted), "--yes", "--output", str(diff)]) == 0
    stored = diff.read_bytes()
    capsys.readouterr()

    # the file wants 384 MiB; the assignment says 512 for this apply: 512 is applied, the swap, tags, disk and
    # description the file also wants are listed as not applied
    assert cli.main(["ct", "apply", str(diff), "--yes", "--hcl", "memory.dedicated=512", *snapshots]) == 0
    err = _err(capsys)
    assert "Not applied (not selected by --hcl memory.dedicated=512)" in err
    config = lab_api.config(VMID)
    assert (config["memory"], config["swap"]) == (512, 0)
    assert "tags" not in config and "size=1G" in config["rootfs"]
    assert diff.read_bytes() == stored  # the diff file is what it was

    # the node changed by the apply above, so the stored diff file is refused (as it should be): the next steps
    # plan the wanted file again, against the node as it is now
    assert cli.main(["ct", "apply", str(diff), "--yes", "--hcl", "description='lab, e2e'", *snapshots]) == 1
    assert "node changed since the plan was made" in _err(capsys)
    assert cli.main(["ct", "apply", str(wanted), "--plan", "--yes", "--hcl", "description='lab, e2e'", *snapshots]) == 0
    assert "lab, e2e" in lab_api.config(VMID).get("description", "")
    assert lab_api.config(VMID)["memory"] == 512  # memory was not selected: the first apply's value stays

    # values that do not fit the option, and a path that is not an option: nothing changes
    for value in ("memory.dedicated=lots", "nope=1", "memory=5"):
        assert cli.main(["ct", "apply", str(wanted), "--plan", "--yes", "--hcl", value, *snapshots]) == 1
        capsys.readouterr()
    assert lab_api.config(VMID)["memory"] == 512


def test_an_assignment_on_networks_is_checked_against_the_node(cts, lab_api, capsys, snapshots):
    status, _ = cts.create(NETWORK_VMID, NET0, *snapshots)
    assert status == 0
    wanted = cts.file(NETWORK_VMID, NETWORK_WANTED, size="1G")
    capsys.readouterr()

    # a bridge the node does not have: its check fails, so nothing is written
    assert (
        cli.main(["ct", "apply", str(wanted), "--plan", "--yes", "--hcl", "network.net0.bridge='no-such-bridge'"]) == 1
    )
    assert "does not exist on the node" in _err(capsys)
    assert lab_api.config(NETWORK_VMID)["net0"].count("bridge=vmbr0") == 1

    # the value the node has already: the assignment picks no change, so nothing is applied (and that is not an error)
    assert cli.main(["ct", "apply", str(wanted), "--plan", "--yes", "--hcl", "network.net0.bridge=vmbr0"]) == 0
    assert "Nothing to apply" in capsys.readouterr().err

    # an assignment on a network the node lacks adds it, and only that: the memory change is left out
    assert (
        cli.main(["ct", "apply", str(wanted), "--plan", "--yes", "--hcl", "network.net1.bridge=vmbr0", *snapshots]) == 0
    )
    config = lab_api.config(NETWORK_VMID)
    assert "net1" in config and config["memory"] == 512
