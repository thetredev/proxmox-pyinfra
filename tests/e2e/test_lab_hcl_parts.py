"""``ct apply --hcl``: applying only parts of a diff file to a real container (``pytest --end-to-end``; developers
only). One CT (9113) is changed in three steps, each time only the picked parts, and the node is looked at between
them. Nothing is booted, so this is cheap with KVM and without it (``--software``).
"""

from pathlib import Path

import pytest

from proxmox import cli

pytestmark = pytest.mark.filterwarnings("ignore::urllib3.exceptions.InsecureRequestWarning")

VMID = 9113
MISSING_VMID = 9114  # never created
LAYERS_VMID = 9115
START = "\nmemory {\n  dedicated = 256\n  swap      = 0\n}\n"
WANTED = '\nmemory {\n  dedicated = 384\n  swap      = 128\n}\ntags = ["e2e", "lab"]\n'


@pytest.fixture
def snapshots(software):
    """The --snapshots option of the commands that change a CT: off without KVM (two tasks less per change)."""
    return ("--snapshots", "off") if software else ()


def _err(capsys) -> str:
    return capsys.readouterr().err


def test_only_the_picked_parts_of_a_diff_file_are_applied(cts, lab_api, capsys, snapshots):
    status, _ = cts.create(VMID, START, *snapshots)
    assert status == 0

    # a diff file that changes memory.dedicated, memory.swap, tags and rootfs.size at once
    wanted = cts.file(VMID, WANTED, size="2G")
    diff = cts.directory / "parts.bin"
    assert cli.main(["ct", "plan", str(wanted), "--yes", "--output", str(diff)]) == 0
    capsys.readouterr()

    # 1. a stored diff file: only memory.dedicated; the rest is listed, not applied
    assert cli.main(["ct", "apply", str(diff), "--yes", "--hcl", "memory.dedicated", *snapshots]) == 0
    err = _err(capsys)
    assert "The selected parts (memory.dedicated) of CT 9113 now match." in err
    assert "Not applied (not selected by --hcl memory.dedicated)" in err
    config = lab_api.config(VMID)
    assert (config["memory"], config["swap"]) == (384, 0)
    assert "tags" not in config and "size=1G" in config["rootfs"]

    # 2. the node changed, so the stored diff file is refused; a selector that picks nothing in it is refused first
    assert cli.main(["ct", "apply", str(diff), "--yes", "--hcl", "tags", *snapshots]) == 1
    capsys.readouterr()

    # 3. plan and apply in one go: the root disk grows, nothing else changes
    assert cli.main(["ct", "apply", str(wanted), "--plan", "--yes", "--hcl", "rootfs.size", *snapshots]) == 0
    assert "Not applied (not selected by --hcl rootfs.size)" in _err(capsys)
    config = lab_api.config(VMID)
    assert "size=2G" in config["rootfs"] and (config["swap"], "tags" in config) == (0, False)

    # 4. several selectors in one option: what is left is applied
    assert cli.main(["ct", "apply", str(wanted), "--plan", "--yes", "--hcl", "memory.swap,tags", *snapshots]) == 0
    err = _err(capsys)
    assert "Not applied" not in err
    config = lab_api.config(VMID)
    assert (config["memory"], config["swap"]) == (384, 128) and set(config["tags"].split(";")) == {"e2e", "lab"}

    # the CT now matches the file completely
    assert cli.main(["ct", "plan", str(wanted), "--yes"]) == 0
    assert "no changes needed" in capsys.readouterr().out


def test_a_new_container_can_only_be_created_fully(cts, lab_api, capsys, snapshots):
    config: Path = cts.file(MISSING_VMID, START)

    assert cli.main(["ct", "apply", str(config), "--plan", "--yes", "--hcl", "memory", *snapshots]) == 1

    assert "can only be created fully" in _err(capsys)
    assert not any(r.get("vmid") == MISSING_VMID for r in lab_api.client("cluster/resources").get(type="vm") or [])


NET0 = 'network "net0" {{\n  name   = "eth0"\n  bridge = "vmbr0"\n  ip     = "{ip}"\n}}\n'
NET1 = 'network "net1" {\n  name   = "eth1"\n  bridge = "vmbr0"\n}\n'
MOUNT = 'mount_point "/srv" {{\n  storage = "{storage}"\n  size    = "{size}"\n}}\n'
FIREWALL = (
    "firewall {{\n  enable = {enable}\n\n"
    '  alias "lan" {{\n    cidr    = "192.0.2.0/24"\n    comment = "{comment}"\n  }}\n'
    '  ipset "trusted" {{\n    comment = "{ipset_comment}"\n'
    '    entry {{\n      cidr = "192.0.2.1"\n    }}\n{entry}  }}\n'
    "{rule}}}\n"
)
ENTRY = '    entry {\n      cidr = "192.0.2.2"\n    }\n'
DNS = 'dns {{\n  domain = ["{domain}"]\n}}\n'
DESCRIPTION = 'description = "{text}"\n\n'

RULE = (
    '\n  rule {\n    type    = "in"\n    action  = "ACCEPT"\n    proto   = "tcp"\n'
    '    dport   = "80"\n    comment = "web"\n  }\n'
)


def test_every_layer_of_a_ct_can_be_picked(cts, lab_api, capsys, snapshots):
    """Blocks, items (by label or name), options of items, and the pieces of the firewall, one after the other."""
    storage = cts.storage
    start = (
        DESCRIPTION.format(text="before")
        + DNS.format(domain="before.example")
        + NET0.format(ip="192.0.2.10/24")
        + MOUNT.format(storage=storage, size="1G")
        + FIREWALL.format(enable="false", comment="LAN", ipset_comment="old", entry="", rule="")
    )
    wanted = (
        DESCRIPTION.format(text="after")
        + DNS.format(domain="after.example")
        + NET0.format(ip="192.0.2.11/24")
        + NET1
        + MOUNT.format(storage=storage, size="2G")
        + FIREWALL.format(enable="true", comment="the LAN", ipset_comment="new", entry=ENTRY, rule=RULE)
    )
    status, _ = cts.create(LAYERS_VMID, start, *snapshots)
    assert status == 0
    target = cts.file(LAYERS_VMID, wanted)

    def apply(selectors: str) -> str:
        capsys.readouterr()
        assert cli.main(["ct", "apply", str(target), "--plan", "--yes", "--hcl", selectors, *snapshots]) == 0
        return _err(capsys)

    def config() -> dict:
        return lab_api.config(LAYERS_VMID)

    apply("description,dns")  # a plain option and a block
    assert config()["description"].strip() == "after" and config()["searchdomain"] == "after.example"
    assert "net1" not in config() and "size=1G" in config()["mp0"]

    apply("network.eth0.ip")  # an option of an item, by the NIC's name
    assert "ip=192.0.2.11/24" in config()["net0"] and "net1" not in config()

    apply("network.net1")  # a whole item, by its label
    assert "net1" in config() and "ip=192.0.2.11/24" in config()["net0"]

    apply("mount_point./srv.size")  # an option of an item whose label has no dots
    assert "size=2G" in config()["mp0"]

    firewall = f"nodes/{lab_api.node}/lxc/{LAYERS_VMID}/firewall"
    apply("firewall.alias.lan.comment")  # an option of a nested item
    assert [a["comment"] for a in lab_api.client(f"{firewall}/aliases").get()] == ["the LAN"]
    assert not lab_api.client(f"{firewall}/rules").get()
    assert not lab_api.client(f"{firewall}/options").get().get("enable")

    apply("firewall.ipset.trusted.comment")  # the comment of an ip set, not its entries
    sets = {i["name"]: i for i in lab_api.client(f"{firewall}/ipset").get()}
    assert sets["trusted"]["comment"] == "new"
    assert len(lab_api.client(f"{firewall}/ipset/trusted").get()) == 1

    apply("firewall.ipset.trusted.entry[192.0.2.2]")  # one entry of an ip set
    assert len(lab_api.client(f"{firewall}/ipset/trusted").get()) == 2

    apply("firewall.rule[0]")  # a rule is picked by its position
    assert len(lab_api.client(f"{firewall}/rules").get()) == 1

    err = apply("firewall")  # the rest of the block
    assert "Not applied" not in err
    assert lab_api.client(f"{firewall}/options").get().get("enable") == 1

    capsys.readouterr()
    assert cli.main(["ct", "plan", str(target), "--yes"]) == 0
    assert "no changes needed" in capsys.readouterr().out
