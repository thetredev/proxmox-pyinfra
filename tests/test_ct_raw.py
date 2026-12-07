import pytest

from fake_pve import ALMA_CONF
from proxmox.ct_raw import (
    DEFAULT_ID_MAP,
    RAW_KEYS,
    conf_path,
    id_map,
    is_device_entry,
    is_own_volume,
    lxc_from_conf,
    raw_options,
    raw_params,
    replace_devices,
    replace_raw_options,
)

ALLOW = "lxc.cgroup2.devices.allow"
DENY = "lxc.cgroup2.devices.deny"


def test_conf_path_is_the_same_from_every_node():
    assert conf_path("pve", 100) == "/etc/pve/nodes/pve/lxc/100.conf"


def test_raw_keys_are_the_lxc_options_of_the_schema():
    assert RAW_KEYS == {
        "cgroup2.devices_allow": ALLOW,
        "cgroup2.devices_deny": DENY,
    }


# --- reading ---------------------------------------------------------------------------


def test_raw_options_of_the_main_section_only():
    assert raw_options(ALMA_CONF) == {ALLOW: ["c 10:200 rwm"], DENY: ["b *:* m"]}


def test_raw_options_keep_every_line_in_file_order():
    text = f"{ALLOW}: c 1:3 rw\nhostname: x\n{ALLOW}: a\n"

    assert raw_options(text) == {ALLOW: ["c 1:3 rw", "a"]}


@pytest.mark.parametrize("line", [f"{ALLOW}: c 1:3 rw", f"{ALLOW} = c 1:3 rw", f"{ALLOW}:   c 1:3 rw  "])
def test_both_spellings_of_a_raw_line_are_read(line):
    assert raw_options(line + "\n") == {ALLOW: ["c 1:3 rw"]}


def test_other_lines_are_not_managed():
    text = "lxc.apparmor.profile: unconfined\nlxc.cap.drop:\nhostname: x\n#lxc.cgroup2.devices.allow: a\n"

    assert raw_options(text) == {}


def test_an_empty_file_has_no_options():
    assert raw_options("") == {}
    assert lxc_from_conf("") == {}


def test_lxc_from_conf_is_canonical():
    text = f"{ALLOW}: c 226:128 rw\n{ALLOW}: c 10:200 rwm\n{DENY}: b *:* m\n"

    assert lxc_from_conf(text) == {
        "cgroup2": {"devices_allow": ["c 10:200 rwm", "c 226:128 rw"], "devices_deny": ["b *:* m"]}
    }


def test_lxc_from_conf_leaves_out_what_the_file_does_not_set():
    assert lxc_from_conf(f"{DENY}: a\n") == {"cgroup2": {"devices_deny": ["a"]}}


def test_raw_params_name_the_file_keys():
    lxc = {"cgroup2": {"devices_allow": ["c 10:200 rwm"], "devices_deny": []}}

    assert raw_params(lxc) == {ALLOW: ["c 10:200 rwm"], DENY: []}


# --- writing ---------------------------------------------------------------------------


def test_replacing_keeps_every_other_line_and_the_snapshots():
    new = replace_raw_options(ALMA_CONF, {ALLOW: ["c 1:3 rw"]})

    assert new == ALMA_CONF.replace(f"{ALLOW}: c 10:200 rwm\n", "").replace(
        "ostype: centos\n", f"ostype: centos\n{ALLOW}: c 1:3 rw\n"
    )
    assert f"{DENY}: b *:* m" in new  # not mentioned, so not touched
    assert "[before-update]\narch: amd64\nlxc.cgroup2.devices.allow: c 226:0 rw\n" in new


def test_new_lines_go_to_the_end_of_the_main_section():
    new = replace_raw_options(ALMA_CONF, {ALLOW: ["a"], DENY: ["c 1:1 r"]})

    main, _, snapshots = new.partition("\n[before-update]\n")
    assert main.splitlines()[-2:] == [f"{ALLOW}: a", f"{DENY}: c 1:1 r"]
    assert snapshots == "arch: amd64\nlxc.cgroup2.devices.allow: c 226:0 rw\nsnaptime: 1765000000\n"


def test_blank_lines_before_a_section_stay_before_it():
    text = "hostname: x\n\n[snap]\nhostname: y\n"

    assert replace_raw_options(text, {ALLOW: ["a"]}) == f"hostname: x\n{ALLOW}: a\n\n[snap]\nhostname: y\n"


def test_an_empty_list_removes_every_line_of_the_option():
    new = replace_raw_options(ALMA_CONF, {ALLOW: []})

    assert raw_options(new) == {DENY: ["b *:* m"]}
    assert new.count("c 226:0 rw") == 1  # the snapshot section keeps its own


def test_replacing_is_idempotent():
    once = replace_raw_options(ALMA_CONF, {ALLOW: ["c 1:3 rw", "a"], DENY: []})

    assert replace_raw_options(once, {ALLOW: ["c 1:3 rw", "a"], DENY: []}) == once
    again = replace_raw_options(ALMA_CONF, raw_options(ALMA_CONF))
    assert raw_options(again) == raw_options(ALMA_CONF)
    assert replace_raw_options(again, raw_options(again)) == again


def test_a_file_without_a_final_newline_gets_one():
    assert replace_raw_options("hostname: x", {ALLOW: ["a"]}) == f"hostname: x\n{ALLOW}: a\n"


def test_an_empty_file_can_be_filled():
    assert replace_raw_options("", {ALLOW: ["a"]}) == f"{ALLOW}: a\n"
    assert replace_raw_options("", {ALLOW: []}) == ""


def test_other_raw_options_cannot_be_replaced():
    with pytest.raises(ValueError, match=r"not a managed raw LXC option: lxc.apparmor.profile"):
        replace_raw_options("", {"lxc.apparmor.profile": ["unconfined"]})


# --- devices ---------------------------------------------------------------------------

DEVICES_CONF = "arch: amd64\ndev0: /dev/net/tun\ndev2: /dev/fuse,gid=100\nhostname: x\n\n[snap]\ndev0: /dev/old\n"


@pytest.mark.parametrize(
    "entry",
    [
        "/dev/net/tun",
        "/dev/fuse,deny-write=1",
        "/dev/x,deny-write=0,gid=100,mode=0660,uid=0",
        "/dev/dri/card0,mode=02660",
    ],
)
def test_device_entries_that_are_accepted(entry):
    assert is_device_entry(entry)


@pytest.mark.parametrize(
    "entry",
    [
        "",
        "/etc/passwd",
        "/dev",
        "/dev/",
        "/dev/../etc",
        "/dev/a b",
        "/dev/a,",
        "/dev/a,uid=x",
        "/dev/a,mode=660",
        "/dev/a,evil=1",
        "/dev/a;b",
        "/dev/a\nb",
        5,
        None,
        ["/dev/a"],
    ],
)
def test_device_entries_that_are_refused(entry):
    assert not is_device_entry(entry)


def test_devices_keep_their_slots_and_new_ones_take_the_lowest_free_one():
    new = replace_devices(DEVICES_CONF, ["/dev/fuse,gid=100", "/dev/dri/card0", "/dev/net/tun"])

    main, _, snapshot = new.partition("\n[snap]\n")
    assert main.splitlines() == [
        "arch: amd64",
        "hostname: x",
        "dev0: /dev/net/tun",
        "dev1: /dev/dri/card0",
        "dev2: /dev/fuse,gid=100",
    ]
    assert snapshot == "dev0: /dev/old\n"


def test_devices_are_removed_and_options_updated():
    new = replace_devices(DEVICES_CONF, ["/dev/fuse,gid=5"])

    assert "dev0:" not in new.split("[snap]")[0] and "dev2: /dev/fuse,gid=5\n" in new


def test_no_devices_removes_every_device_line_of_the_main_section():
    new = replace_devices(DEVICES_CONF, [])

    assert new == "arch: amd64\nhostname: x\n\n[snap]\ndev0: /dev/old\n"


def test_devices_are_written_into_an_empty_file():
    assert replace_devices("", ["/dev/a", "/dev/b"]) == "dev0: /dev/a\ndev1: /dev/b\n"
    assert replace_devices("", []) == ""


# --- which volumes are a CT's own ------------------------------------------------------


@pytest.mark.parametrize(
    "volume",
    [
        "ct:subvol-100-disk-1",
        "vm:vm-100-disk-0",
        "local-lvm:vm-100-disk-3",
        "local:100/vm-100-disk-0.raw",
        "ct:base-100-disk-0",
    ],
)
def test_volumes_that_proxmox_allocated_for_a_ct(volume):
    assert is_own_volume(volume, None) and is_own_volume(volume, 100)
    assert not is_own_volume(volume, 101)


@pytest.mark.parametrize(
    "volume",
    [
        "",
        "/srv/media",
        "/mnt/subvol-100-disk-1",
        "ct:subvol-100-disk-1/../x",
        "ct:subvol-100-disk-",
        "ct:subvol--disk-1",
        "ct:100-disk-1",
        "ct:subvol-100-disk-1,size=1G",
        "ct:subvol-100-disk-1 ",
        "ct:backup/vzdump-lxc-100.tar",
        "iso:iso/a.iso",
    ],
)
def test_volumes_that_are_not_a_cts_own_disk(volume):
    assert not is_own_volume(volume, None)


# --- the ID map of an unprivileged CT ----------------------------------------------------------


def test_without_idmap_lines_the_default_range_is_used():
    assert id_map("arch: amd64\n", 100) == DEFAULT_ID_MAP == (100000, 65536)


def test_a_contiguous_idmap_gives_its_range():
    text = "lxc.idmap: g 0 200000 65536\nlxc.idmap = u 0 200000 65536\n[snap]\nlxc.idmap: u 0 1 1\n"
    assert id_map(text, 100) == (200000, 65536)


@pytest.mark.parametrize(
    "lines",
    [
        ["u 0 100000 1000", "u 1000 1000 1", "g 0 100000 65536"],  # a hole for one user
        ["u 0 100000 65536"],  # no group map
        ["u 0 100000 65536", "g 0 200000 65536"],  # different ranges
        ["u 1 100000 65536", "g 1 100000 65536"],  # not from 0
        ["u 0 100000 65536", "u 0 100000 65536"],  # twice the users
        ["u 0 100000 65536", "x y z"],  # not an ID map line
    ],
)
def test_an_idmap_that_nspawn_cannot_express_is_an_error(lines):
    text = "".join(f"lxc.idmap: {line}\n" for line in lines)
    with pytest.raises(ValueError, match="CT 7 has its own ID map"):
        id_map(text, 7)
