import copy
from typing import Any

import pytest

from fake_pve import DEBIAN_CONFIG
from proxmox.plan_model import OP_ADD, OP_CHANGE, OP_REMOVE, Change
from proxmox.vm import load_vm_config
from proxmox.vm_model import (
    DISK_KEY,
    canonicalize,
    complete_with_defaults,
    config_from_api,
    diff_config,
    reboot_note,
)
from samples import DEBIAN_SAMPLE, FULL_VM
from vm_helpers import canon, parse

DEBIAN = canonicalize(load_vm_config(DEBIAN_SAMPLE))


def live(**changes: Any) -> dict[str, Any]:
    """The debian VM as the API shows it, with some keys changed (None: removed)."""
    config = copy.deepcopy(DEBIAN_CONFIG)
    for key, value in changes.items():
        if value is None:
            config.pop(key, None)
        else:
            config[key] = value
    return config


def current(**changes: Any) -> dict[str, Any]:
    return config_from_api(live(**changes))[0]


# --- the configuration -----------------------------------------------------------------


def test_the_canonical_form_of_a_vm():
    expected = {
        "name": "debian",
        "vmid": 200,
        "description": "Debian lab VM",
        "tags": ["debian", "lab"],
        "start_on_boot": True,
        "ostype": "l26",
        "machine": "q35",
        "bios": "ovmf",
        "scsi_controller": "virtio-scsi-single",
        "boot_order": ["scsi0", "net0"],
        "cpu": {"cores": 2, "type": "host"},
        "memory": {"dedicated": 2048},
        "agent": {"enabled": True},
        "efi_disk": {"storage": "vmdata", "type": "4m", "pre_enrolled_keys": True},
        "disks": {"scsi0": {"storage": "vmdata", "size": "32G", "discard": True, "iothread": True}},
        "networks": {"net0": {"bridge": "vmbr0", "mac_address": "BC:24:11:AA:BB:01", "firewall": True}},
        "firewall": DEBIAN["firewall"],
    }
    assert expected == DEBIAN
    assert DEBIAN["firewall"]["options"] == {"enable": True}


def test_what_is_normalised():
    desired = canon(
        'description = "text\\n\\n"\ntags = ["b", "a"]\nhotplug = ["usb", "disk"]\nboot_order = ["net0", "scsi0"]\n'
        'network "net0" {\n  bridge = "vmbr0"\n  mac_address = "bc:24:11:aa:bb:01"\n  trunks = [30, 20]\n}\n'
        'disk "scsi1" {\n  storage = "vmdata"\n  size = "1024M"\n}\n'
    )

    assert desired["description"] == "text"
    assert desired["tags"] == ["a", "b"]
    assert desired["hotplug"] == ["disk", "usb"]
    assert desired["boot_order"] == ["net0", "scsi0"]  # the one list whose order matters
    assert desired["networks"]["net0"] == {"bridge": "vmbr0", "mac_address": "BC:24:11:AA:BB:01", "trunks": [20, 30]}
    assert desired["disks"]["scsi1"]["size"] == "1G"


def test_the_full_config_keeps_every_option():
    desired = canonicalize(parse(FULL_VM))

    assert desired["boot"] is True and desired["kvm"] is False
    assert desired["disks"]["scsi0"]["import_from"] == "local:import/debian-13-genericcloud-amd64.qcow2"
    assert desired["tpm"] == {"volume": "vmdata:vm-205-disk-2", "version": "v2.0"}
    assert desired["startup"] == {"order": 2, "up": 30, "down": 60}


# --- the live VM -----------------------------------------------------------------------


def test_the_api_config_in_canonical_form():
    config, slots = config_from_api(DEBIAN_CONFIG)

    assert slots.mount_points == {} and slots.devices == {}
    assert config["name"] == "debian"
    assert config["tags"] == ["debian", "lab"]
    assert config["boot_order"] == ["scsi0", "net0"]
    assert config["cpu"] == {"cores": 2, "type": "host"}
    assert config["memory"] == {"dedicated": 2048}
    assert config["agent"] == {"enabled": True}
    assert config["efi_disk"] == {
        "volume": "vmdata:vm-200-disk-0",
        "storage": "vmdata",
        "type": "4m",
        "pre_enrolled_keys": True,
    }
    assert config["disks"] == {
        "scsi0": {
            "volume": "vmdata:vm-200-disk-1",
            "storage": "vmdata",
            "size": "32G",
            "discard": True,
            "iothread": True,
        }
    }  # the empty CD-ROM drive (ide2) is not a disk of this tool's
    assert config["networks"] == {
        "net0": {"model": "virtio", "mac_address": "BC:24:11:AA:BB:01", "bridge": "vmbr0", "firewall": True}
    }
    assert "digest" not in config and "vmgenid" not in config


def test_a_description_loses_its_trailing_newline():
    assert current()["description"] == "Debian lab VM"


def test_hotplug_zero_is_no_hotplug_and_a_list_is_sorted():
    assert current(hotplug="0")["hotplug"] == []
    assert current(hotplug="network,disk")["hotplug"] == ["disk", "network"]
    assert "hotplug" not in current()


def test_a_boot_without_an_order_is_no_boot_order():
    assert "boot_order" not in current(boot="legacy=cdn")
    assert "boot_order" not in current(boot=None)


def test_the_cpu_model_is_the_first_part_of_the_cpu_option():
    assert current(cpu="host,flags=+aes")["cpu"]["type"] == "host"
    assert current(cpu="cputype=x86-64-v2-AES")["cpu"]["type"] == "x86-64-v2-AES"
    assert "type" not in current(cpu="flags=+aes")["cpu"]
    config = current(cpu=None, cores=None)
    assert "cpu" not in config  # no cpu option at all


def test_other_blocks_are_read():
    config = current(
        startup="order=2,up=30,down=60",
        agent="enabled=1,fstrim_cloned_disks=1,freeze-fs-on-backup=0,type=isa",
        tpmstate0="vmdata:vm-200-disk-2,version=v2.0,size=4M",
        sockets=2,
        cpulimit="1.5",
        balloon=1024,
        shares=500,
        numa=1,
        affinity="0-3",
        cpuunits=2048,
    )

    assert config["startup"] == {"order": 2, "up": 30, "down": 60}
    assert config["agent"] == {
        "enabled": True,
        "fstrim_cloned_disks": True,
        "freeze_fs_on_backup": False,
        "type": "isa",
    }
    assert config["tpm"] == {"volume": "vmdata:vm-200-disk-2", "storage": "vmdata", "version": "v2.0"}
    assert config["cpu"] == {
        "cores": 2,
        "sockets": 2,
        "type": "host",
        "limit": 1.5,
        "units": 2048,
        "affinity": "0-3",
        "numa": True,
    }
    assert config["memory"] == {"dedicated": 2048, "minimum": 1024, "shares": 500}


def test_disks_are_read_by_their_slot():
    config = current(
        scsi1="vmdata:vm-200-disk-2,backup=0,cache=none,replicate=0,ro=1,ssd=1,size=1024M",
        virtio0="/dev/disk/by-id/x,size=1G",
        sata0="isos:iso/debian.iso,media=cdrom",
        ide0="none",
        unused0="vmdata:vm-200-disk-9",
    )

    assert config["disks"]["scsi1"] == {
        "volume": "vmdata:vm-200-disk-2",
        "storage": "vmdata",
        "size": "1G",
        "backup": False,
        "cache": "none",
        "replicate": False,
        "read_only": True,
        "ssd": True,
    }
    assert config["disks"]["virtio0"] == {"volume": "/dev/disk/by-id/x", "size": "1G"}  # not on a storage
    assert set(config["disks"]) == {"scsi0", "scsi1", "virtio0"}  # no CD-ROM, no empty drive, no unused disk


def test_a_disk_without_a_size_has_none():
    assert "size" not in current(scsi1="vmdata:vm-200-disk-2")["disks"]["scsi1"]


def test_network_cards_in_every_form():
    config = current(
        net1="e1000,bridge=vmbr1",
        net2="model=rtl8139,macaddr=bc:24:11:00:00:02,bridge=vmbr2,tag=20,trunks=30;20,rate=12.5,mtu=1400,queues=4,link_down=1",
        net3="vmxnet3=BC:24:11:00:00:03,bridge=vmbr3",
    )["networks"]

    assert config["net1"] == {"model": "e1000", "bridge": "vmbr1"}
    assert config["net2"] == {
        "model": "rtl8139",
        "mac_address": "BC:24:11:00:00:02",
        "bridge": "vmbr2",
        "vlan_tag": 20,
        "trunks": [20, 30],
        "rate_limit": 12.5,
        "mtu": 1400,
        "queues": 4,
        "link_down": True,
    }
    assert config["net3"]["mac_address"] == "BC:24:11:00:00:03"


def test_the_disk_keys_are_the_ones_of_a_disk_and_what_goes_with_it():
    for key in ("scsi0", "virtio15", "sata5", "ide3", "efidisk0", "tpmstate0", "unused2"):
        assert DISK_KEY.fullmatch(key)
    for key in ("net0", "rootfs", "scsi", "ide2x"):
        assert not DISK_KEY.fullmatch(key)


# --- completing and comparing ----------------------------------------------------------


def test_the_sample_matches_the_live_vm():
    live_state, _ = config_from_api(DEBIAN_CONFIG)
    live_state["firewall"] = {
        "options": {"enable": True},
        "rules": [DEBIAN["firewall"]["rules"][0]],
        "aliases": {},
        "ipsets": {},
    }

    wanted = complete_with_defaults(DEBIAN, live_state)

    assert diff_config(wanted, live_state, existing=True) == []


def test_what_the_file_leaves_out_is_reset_or_removed():
    state = current(
        machine="pc",
        vga="qxl",
        boot="order=net0",
        tablet=0,
        protection=1,
        hotplug="disk",
        description="old",
        tags="x",
        balloon=1024,
        shares=200,
        cpuunits=2048,
        net1="virtio=BC:24:11:AA:BB:02,bridge=vmbr1,tag=5,firewall=1",
        scsi0="vmdata:vm-200-disk-1,cache=writeback,size=32G",
        startup="order=1",
        agent="enabled=1,type=isa",
    )
    desired = {"name": "debian", "disks": {"scsi0": {"storage": "vmdata", "size": "32G"}}}

    wanted = complete_with_defaults(desired, state)
    changes = {change.path: change for change in diff_config(wanted, state, existing=True)}

    assert wanted["vga"] == "std" and wanted["tablet"] is True and wanted["protection"] is False
    assert wanted["machine"] is None and "boot_order" not in wanted  # never reset
    assert wanted["disks"]["scsi0"]["cache"] is None
    assert wanted["networks"] == {}  # none are wanted: all are removed
    for removed in ("machine", "network[net0]", "network[net1]", "startup.order", "memory.minimum"):
        assert changes[removed].op == OP_REMOVE, removed
    assert changes["tablet"] == Change("tablet", OP_CHANGE, False, True)
    assert changes["hotplug"].after == ["disk", "network", "usb"]
    assert changes["memory.shares"] == Change("memory.shares", OP_CHANGE, 200, 1000)
    assert changes["agent.type"] == Change("agent.type", OP_CHANGE, "isa", "virtio")
    assert changes["agent.enabled"] == Change("agent.enabled", OP_CHANGE, True, False)


def test_a_block_the_file_leaves_out_is_reset_but_efi_and_tpm_are_kept():
    state = current(tpmstate0="vmdata:vm-200-disk-2,version=v2.0")
    wanted = complete_with_defaults({"name": "debian"}, state)

    assert wanted["cpu"] == {"cores": 1, "type": "kvm64"}
    assert "efi_disk" not in wanted and "tpm" not in wanted  # never reset
    assert diff_config(wanted, state, existing=True)  # but the rest is


def test_the_firewall_is_reset_too():
    state, _ = config_from_api(DEBIAN_CONFIG)
    state["firewall"] = {"options": {"enable": True, "dhcp": True}, "rules": [], "aliases": {}, "ipsets": {}}

    wanted = complete_with_defaults({"name": "debian"}, state)

    assert wanted["firewall"]["options"] == {"dhcp": False, "enable": False}
    assert "firewall" not in complete_with_defaults({"name": "debian"}, current())


def test_a_new_vm_is_all_additions():
    desired = canon()
    changes = diff_config(desired, {}, existing=False)

    assert [change.path for change in changes] == ["name", "disk[scsi0]"]
    assert all(change.op == OP_ADD for change in changes)
    assert diff_config(canon('vmid = 700\npool = "p"\nboot = true\n'), {}, existing=False)[0].path == "vmid"


def test_a_disk_that_exists_is_not_compared_with_what_only_matters_at_creation():
    state = current()
    desired = {"disks": {"scsi0": {"storage": "vmdata", "import_from": "local:import/x.qcow2", "size": "40G"}}}

    changes = diff_config(desired, state, existing=True)

    assert changes == [Change("disk[scsi0].size", OP_CHANGE, "32G", "40G", "grow")]


def test_a_new_disk_is_an_addition_with_everything_it_says():
    desired = {"disks": {"scsi0": {}, "scsi1": {"storage": "vmdata", "import_from": "local:import/x.qcow2"}}}

    (change,) = diff_config(desired, current(), existing=True)

    assert change == Change("disk[scsi1]", OP_ADD, None, desired["disks"]["scsi1"])


def test_a_shrinking_disk_is_a_change_with_a_note():
    desired = {"disks": {"scsi0": {"size": "8G"}}}

    assert diff_config(desired, current(), existing=True)[0].note == "shrink"


@pytest.mark.parametrize(
    ("path", "note"),
    [
        ("memory.dedicated", "requires reboot"),
        ("cpu.cores", "requires reboot"),
        ("machine", "requires reboot"),
        ("agent.enabled", "requires reboot"),
        ("boot_order", "requires reboot"),
        ("ostype", "requires reboot"),
        ("name", None),
        ("tags", None),
        ("disk[scsi0].size", None),
        ("network[net0]", None),
        ("firewall.rule[0]", None),
        ("protection", None),
    ],
)
def test_what_needs_a_reboot(path, note):
    assert reboot_note(path) == note


def test_an_empty_live_firewall_leaves_no_firewall_to_want():
    state, _ = config_from_api(DEBIAN_CONFIG)
    state["firewall"] = {"options": {}, "rules": [], "aliases": {}, "ipsets": {}}

    assert "firewall" not in complete_with_defaults({"name": "debian"}, state)


def test_a_config_with_next_to_nothing_reads_back_as_next_to_nothing():
    canonical, slots = config_from_api({"name": "bare", "net0": "virtio=,bridge=vmbr0", "digest": "x"})

    assert canonical["name"] == "bare"
    assert canonical["networks"]["net0"]["model"] == "virtio"  # a bare model has no MAC address
    assert "mac_address" not in canonical["networks"]["net0"]
    for missing in ("description", "memory", "startup", "agent", "efi_disk", "tpm", "cpu"):
        assert missing not in canonical
    assert slots.mount_points == {}
