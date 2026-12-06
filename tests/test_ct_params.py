import copy
from typing import Any

import pytest
from fake_pve import ALMA_CONFIG, ALMA_RULES
from hcl_helpers import FULL_CT, canon, parse

from proxmox.ct_model import (
    SCALAR_KEYS,
    Slots,
    canonicalize,
    config_from_api,
    diff_config,
    firewall_from_api,
)
from proxmox.ct_params import (
    api_value,
    create_steps,
    device_string,
    environment_string,
    features_string,
    firewall_steps,
    free_slot,
    network_string,
    property_string,
    rule_params,
    startup_string,
    update_steps,
    volume_string,
)
from proxmox.plan_model import VMID_PLACEHOLDER, Step

ALMA_BASE = 'hostname = "alma"\nrootfs {\n  storage = "ct"\n  size = "8G"\n}\n'
NO_ROOTFS = 'hostname = "alma"\n'
NETWORKS = (
    'network "net0" {\n  name = "eth0"\n  bridge = "vmbr0"\n}\n'
    'network "net1" {\n  name = "eth1"\n  bridge = "vmbr1"\n}\n'
)

# --- building blocks -------------------------------------------------------------------


@pytest.mark.parametrize(("value", "expected"), [(True, 1), (False, 0), (5, 5), ("x", "x")])
def test_api_value(value, expected):
    assert api_value(value) == expected
    assert type(api_value(value)) is type(expected)


def test_property_string_skips_unset_values_and_formats_lists_and_booleans():
    text = property_string("first", [("a", 1), ("b", None), ("c", True), ("d", [1, 2]), ("e", "x")])

    assert text == "first,a=1,c=1,d=1;2,e=x"
    assert property_string(None, [("a", False)]) == "a=0"


def test_network_string_uses_proxmox_names_in_a_stable_order():
    body = {
        "type": "veth",
        "name": "eth0",
        "bridge": "vmbr0",
        "firewall": True,
        "gateway": "192.0.2.1",
        "gateway6": "2001:db8::1",
        "host_managed": False,
        "mac_address": "BC:24:11:00:00:01",
        "ip": "192.0.2.10/24",
        "ip6": "2001:db8::10/64",
        "link_down": True,
        "mtu": 1500,
        "rate_limit": 12.5,
        "vlan_tag": 100,
        "trunks": [10, 20],
    }

    assert network_string(body) == (
        "name=eth0,bridge=vmbr0,firewall=1,gw=192.0.2.1,gw6=2001:db8::1,host-managed=0,"
        "hwaddr=BC:24:11:00:00:01,ip=192.0.2.10/24,ip6=2001:db8::10/64,link_down=1,mtu=1500,"
        "rate=12.5,tag=100,trunks=10;20,type=veth"
    )


def test_device_string():
    assert device_string("/dev/fuse", {}) == "/dev/fuse"
    body = {"deny_write": True, "gid": 100, "mode": "0660", "uid": 200}
    assert device_string("/dev/fuse", body) == "/dev/fuse,deny-write=1,gid=100,mode=0660,uid=200"


def test_volume_string_for_a_new_volume_converts_the_size_to_gib():
    body = {"storage": "ct", "size": "512M", "mount_options": ["discard", "noatime"], "backup": True}

    assert volume_string(body, mount_path="/srv") == (
        "ct:0.5,backup=1,mountoptions=discard;noatime,mp=/srv"
    )
    assert volume_string({"storage": "ct", "size": "8G"}) == "ct:8"


def test_volume_string_for_an_existing_volume_keeps_its_size():
    body = {"volume": "ct:subvol-100-disk-1", "size": "1G", "read_only": True, "acl": False}

    assert volume_string(body, mount_path="/srv") == (
        "ct:subvol-100-disk-1,acl=0,ro=1,mp=/srv,size=1G"
    )
    assert volume_string({"volume": "/srv/media"}) == "/srv/media"


def test_features_startup_and_environment_strings():
    assert features_string({"nesting": True, "mount": ["cifs", "nfs"], "fuse": False}) == (
        "fuse=0,mount=cifs;nfs,nesting=1"
    )
    assert startup_string({"up": 30, "order": 2}) == "order=2,up=30"
    assert environment_string({"A": "1", "B": "x y"}) == "A=1\0B=x y"


def test_free_slot_takes_the_lowest_unused_index():
    assert free_slot("mp", set()) == "mp0"
    assert free_slot("mp", {"mp0", "mp1", "mp3"}) == "mp2"
    assert free_slot("dev", {"mp0"}) == "dev0"


def test_rule_params():
    rule = {"type": "in", "action": "ACCEPT", "proto": "icmp", "icmp_type": "echo-request"}

    assert rule_params(rule) == {
        "type": "in",
        "action": "ACCEPT",
        "proto": "icmp",
        "icmp-type": "echo-request",
        "enable": 1,
    }
    assert rule_params({"type": "out", "action": "DROP", "enable": False})["enable"] == 0


# --- creating a CT ---------------------------------------------------------------------


def test_create_steps_of_the_alma_config():
    desired = canonicalize(parse(FULL_CT))

    first, devices, raw, *firewall = create_steps("pve", 205, desired)

    assert (first.method, first.path) == ("POST", "nodes/pve/lxc")
    assert (devices.method, devices.path) == ("SSH", "nodes/pve/lxc/205/raw")
    assert devices.params == {
        "devices": ["/dev/net/tun", "/dev/fuse,deny-write=0,gid=100,mode=0660,uid=100"]
    }
    assert devices.description == "set the devices (/dev/net/tun, /dev/fuse)"
    assert (raw.method, raw.path) == ("SSH", "nodes/pve/lxc/205/raw")
    assert first.params["vmid"] == 205
    assert first.params["ostemplate"] == "local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst"
    assert first.params["password"] == "change-me"
    assert first.params["pool"] == "prod"
    assert first.params["start"] == 1
    assert first.params["ha-managed"] == 0
    assert first.params["ssh-public-keys"].startswith("ssh-ed25519 AAAA")
    assert first.params["arch"] == "amd64"
    assert first.params["onboot"] == 1
    assert first.params["cmode"] == "tty"
    assert first.params["tags"] == "prod;web"
    assert first.params["env"] == "LANG=C.UTF-8\0TZ=UTC"
    assert first.params["cpulimit"] == 1.5 and first.params["cpuunits"] == 1024
    assert first.params["searchdomain"] == "example.local infra.example.local"
    assert first.params["nameserver"] == "192.0.2.53 fe80::1%eth0"
    assert first.params["rootfs"].startswith("local-lvm:8,acl=1,idmap=passthrough,")
    assert first.params["mp0"].startswith("local-lvm:1,acl=0,backup=1,")
    assert first.params["mp1"] == "/srv/media,ro=1,shared=1,mp=/mnt/media"
    assert not any(key.startswith("dev") for key in first.params)  # devices go over SSH
    assert first.params["net1"] == "name=eth1,bridge=vmbr1,ip=dhcp,ip6=auto"
    assert all(step.path.startswith("nodes/pve/lxc/205/firewall") for step in firewall)


def test_create_steps_without_a_known_vmid_use_a_placeholder():
    desired = canon('ostemplate = "local:vztmpl/x.tar.xz"\nfirewall {\n  enable = true\n}\n')

    first, options = create_steps("pve", None, desired)

    assert first.params["vmid"] == VMID_PLACEHOLDER
    assert options.path == f"nodes/pve/lxc/{VMID_PLACEHOLDER}/firewall/options"
    assert options.params == {"enable": 1}


def test_create_steps_leave_unset_options_out():
    desired = canon('ostemplate = "local:vztmpl/x.tar.xz"\ntags = []\nenvironment = {}\n')

    (step,) = create_steps("pve", 120, desired)

    assert set(step.params) == {"vmid", "ostemplate", "hostname", "rootfs"}
    assert step.params["rootfs"] == "ct:8"


def test_create_steps_firewall_order_is_options_aliases_ipsets_rules():
    desired = canon(
        'ostemplate = "local:vztmpl/x.tar.xz"\n'
        'firewall {\n  enable = true\n  alias "lan" {\n    cidr = "192.0.2.0/24"\n  }\n'
        '  ipset "trusted" {\n    entry {\n      cidr = "198.51.100.7"\n    }\n  }\n'
        '  rule {\n    type = "in"\n    action = "ACCEPT"\n  }\n}\n'
    )

    steps = create_steps("pve", 120, desired)

    assert [(s.method, s.path.removeprefix("nodes/pve/lxc/120/")) for s in steps[1:]] == [
        ("PUT", "firewall/options"),
        ("POST", "firewall/aliases"),
        ("POST", "firewall/ipset"),
        ("POST", "firewall/ipset/trusted"),
        ("POST", "firewall/rules"),
    ]


def test_what_create_sends_is_what_the_api_reports_back():
    """Parameters built for `create` must parse back to the configuration."""
    desired = canonicalize(parse(FULL_CT))
    (post, devices, *_) = create_steps("pve", 205, desired)
    create_only = {"vmid", "ostemplate", "password", "pool", "ssh-public-keys", "start", "ha-managed"}
    api = {key: value for key, value in post.params.items() if key not in create_only}
    api.update({f"dev{n}": entry for n, entry in enumerate(devices.params["devices"])})

    live, slots = config_from_api(api)

    for key in SCALAR_KEYS:
        if key in desired:
            assert live[key] == desired[key], key
    for block in ("features", "cpu", "memory", "startup", "dns"):
        assert live[block] == desired[block], block
    assert live["networks"] == desired["networks"]
    assert live["devices"] == desired["devices"]
    # a new volume is described as storage + size; the live view only knows the volume string
    assert live["rootfs"]["storage"] == "local-lvm"
    assert {k: v for k, v in desired["rootfs"].items() if k != "size"}.items() <= live["rootfs"].items()
    assert slots.mount_points == {"/srv": "mp0", "/mnt/media": "mp1"}
    assert live["mount_points"]["/mnt/media"] == desired["mount_points"]["/mnt/media"]
    srv = {k: v for k, v in desired["mount_points"]["/srv"].items() if k != "size"}
    assert srv.items() <= live["mount_points"]["/srv"].items()


# --- updating a CT ---------------------------------------------------------------------


def steps_for(
    extra: str,
    api: dict[str, Any] | None = None,
    *,
    firewall: dict | None = None,
    base: str = ALMA_BASE,
):
    desired = canon(extra, base=base)
    current, slots = config_from_api(copy.deepcopy(ALMA_CONFIG if api is None else api))
    if firewall is not None:
        current["firewall"] = firewall
    changes = diff_config(desired, current, existing=True)
    return update_steps("pve", 100, desired, current, slots, changes, api_digest="abc")


def config_step(steps: list[Step]) -> Step:
    (step,) = [s for s in steps if s.path == "nodes/pve/lxc/100/config"]
    return step


def test_no_changes_no_steps():
    assert steps_for("") == []


def test_update_sends_the_config_digest_for_optimistic_locking():
    step = config_step(steps_for("protection = true\n"))

    assert step.method == "PUT"
    assert step.params == {"protection": 1, "digest": "abc"}


def test_update_without_a_digest():
    desired = canon("protection = true\n", base=ALMA_BASE)
    current, slots = config_from_api(copy.deepcopy(ALMA_CONFIG))
    changes = diff_config(desired, current, existing=True)

    (step,) = update_steps("pve", 100, desired, current, slots, changes, api_digest=None)

    assert step.params == {"protection": 1}


def test_update_scalars_tags_and_environment():
    api = {**ALMA_CONFIG, "tags": "x;y"}
    extra = (
        'ostype = "debian"\ndescription = "new"\ntags = ["b", "a"]\nenvironment = { A = "1" }\n'
        'timezone = "host"\nentrypoint = "/init"\nhookscript = "local:snippets/h.pl"\n'
    )

    params = config_step(steps_for(extra, api)).params

    assert params["ostype"] == "debian"
    assert params["description"] == "new"
    assert params["tags"] == "a;b"
    assert params["env"] == "A=1"
    assert params["timezone"] == "host"
    assert params["entrypoint"] == "/init"
    assert params["hookscript"] == "local:snippets/h.pl"


def test_update_removing_all_tags_or_variables_deletes_them():
    api = {**ALMA_CONFIG, "tags": "x;y", "env": "A=1"}

    params = config_step(steps_for("tags = []\nenvironment = {}\n", api)).params

    assert sorted(params["delete"].split(",")) == ["env", "tags"]
    assert "tags" not in params and "env" not in params


def test_update_cpu_and_memory_send_only_what_changed():
    params = config_step(
        steps_for("cpu {\n  cores = 4\n  limit = 2\n  units = 50\n}\nmemory {\n  swap = 64\n}\n")
    ).params

    assert params == {"cores": 4, "cpulimit": 2, "cpuunits": 50, "swap": 64, "digest": "abc"}


def test_update_features_and_startup_are_merged_with_the_current_values():
    api = {**ALMA_CONFIG, "features": "keyctl=1,nesting=1", "startup": "order=1,up=5"}

    params = config_step(
        steps_for("features {\n  fuse = true\n}\nstartup {\n  down = 9\n}\n", api)
    ).params

    assert params["features"] == "fuse=1,keyctl=1,nesting=1"
    assert params["startup"] == "order=1,up=5,down=9"


def test_update_dns_set_change_and_remove():
    changed = config_step(
        steps_for('dns {\n  domain = ["a.example", "b.example"]\n  servers = ["192.0.2.1"]\n}\n')
    ).params
    removed = config_step(steps_for("dns {\n  domain = null\n}\n")).params

    assert changed["searchdomain"] == "a.example b.example"
    assert changed["nameserver"] == "192.0.2.1"
    assert removed["delete"] == "searchdomain"


def test_update_rootfs_options_are_merged_into_the_current_volume():
    params = config_step(
        steps_for(
            'rootfs {\n  storage = "ct"\n  size = "8G"\n  acl = true\n'
            '  mount_options = ["noatime"]\n}\n',
            base=NO_ROOTFS,
        )
    ).params

    assert params["rootfs"] == "ct:subvol-100-disk-0,acl=1,mountoptions=noatime,size=8G"


def test_update_growing_a_disk_is_a_resize():
    steps = steps_for(
        'rootfs {\n  storage = "ct"\n  size = "16G"\n}\n'
        'mount_point "/srv" {\n  storage = "ct"\n  size = "2G"\n}\n',
        base=NO_ROOTFS,
    )

    assert [s.path for s in steps] == ["nodes/pve/lxc/100/resize", "nodes/pve/lxc/100/resize"]
    assert [s.params for s in steps] == [
        {"disk": "rootfs", "size": "16G"},
        {"disk": "mp0", "size": "2G"},
    ]


def test_update_mount_point_option_change_keeps_the_volume_and_path():
    params = config_step(
        steps_for('mount_point "/srv" {\n  storage = "ct"\n  size = "1G"\n  backup = false\n}\n')
    ).params

    assert params["mp0"] == (
        "ct:subvol-100-disk-1,backup=0,mountoptions=discard;lazytime;noatime;nosuid,"
        "mp=/srv,size=1G"
    )


def test_update_new_mount_point_takes_the_first_free_slot_and_removed_slots_are_deleted():
    api = {**ALMA_CONFIG, "mp1": "ct:subvol-100-disk-2,mp=/old,size=1G"}
    extra = (
        'mount_point "/srv" {\n  storage = "ct"\n  size = "1G"\n}\n'
        'mount_point "/new" {\n  storage = "ct"\n  size = "512M"\n}\n'
        'mount_point "/other" {\n  storage = "ct"\n  size = "1G"\n}\n'
    )

    params = config_step(steps_for(extra, api)).params

    assert params["delete"] == "mp1"
    assert params["mp2"] == "ct:0.5,mp=/new"
    assert params["mp3"] == "ct:1,mp=/other"
    assert "mp0" not in params


def test_update_removed_mount_point_frees_its_slot_for_a_new_one():
    extra = 'mount_point "/new" {\n  storage = "ct"\n  size = "1G"\n}\n'

    params = config_step(steps_for(extra)).params

    assert params["delete"] == "mp0"
    assert params["mp1"] == "ct:1,mp=/new"


def test_update_devices_are_written_over_ssh_as_all_configured_devices():
    api = {**ALMA_CONFIG, "dev1": "/dev/fuse"}
    extra = (
        'device "/dev/net/tun" {\n  mode = "0660"\n}\n'
        'device "/dev/dri/card0" {\n  gid = 5\n}\n'
    )

    steps = steps_for(extra, api)

    assert not any(key.startswith("dev") for key in config_step(steps).params) if config_step_exists(steps) else True
    (step,) = [s for s in steps if s.method == "SSH"]
    assert step.path == "nodes/pve/lxc/100/raw"
    assert step.params == {"devices": ["/dev/net/tun,mode=0660", "/dev/dri/card0,gid=5"]}
    assert step.description == "set the devices (/dev/net/tun, /dev/dri/card0)"


def config_step_exists(steps):
    return any(s.path == "nodes/pve/lxc/100/config" for s in steps)


def test_removing_every_device_writes_an_empty_list():
    steps = steps_for("devices = []\n")

    (step,) = steps
    assert step.method == "SSH" and step.params == {"devices": []}
    assert step.description == "set the devices (none)"


def test_matching_devices_need_no_step():
    assert steps_for('devices = ["/dev/net/tun"]\n') == []


def test_update_networks_are_merged_added_and_removed():
    extra = (
        'network "net0" {\n  name = "eth0"\n  bridge = "vmbr2"\n}\n'
        'network "net2" {\n  name = "eth2"\n  bridge = "vmbr0"\n  ip = "192.0.2.5/24"\n}\n'
    )

    params = config_step(steps_for(extra)).params

    assert params["net0"] == (  # the live MAC address and type are kept
        "name=eth0,bridge=vmbr2,firewall=1,gw6=2001:db8::2,hwaddr=BC:24:11:BB:F1:46,"
        "ip6=2001:db8::10/64,type=veth"
    )
    assert params["net2"] == "name=eth2,bridge=vmbr0,ip=192.0.2.5/24"
    assert params["delete"] == "net1"


def test_update_a_changed_volume_storage_sends_nothing_for_it():
    # moving a volume is not something the plan can apply (the check reports it)
    steps = steps_for('rootfs {\n  storage = "vm"\n  size = "8G"\n}\n', base=NO_ROOTFS)

    assert steps == []


# --- the firewall ----------------------------------------------------------------------


def firewall_current(**sections: Any) -> dict[str, Any]:
    base = firewall_from_api({"enable": 1, "radv": 0}, copy.deepcopy(ALMA_RULES), [], {})
    base.update(sections)
    return base


def fw(extra: str, current: dict[str, Any]) -> list[Step]:
    steps = steps_for("firewall {\n" + extra + "}\n", firewall=current, base=ALMA_BASE + NETWORKS)
    return [s for s in steps if "/firewall/" in s.path]


def test_firewall_option_steps_only_send_changed_options():
    steps = fw("  enable = false\n  radv = false\n  policy_in = \"DROP\"\n", firewall_current())

    assert [(s.method, s.path, s.params) for s in steps] == [
        ("PUT", "nodes/pve/lxc/100/firewall/options", {"enable": 0, "policy_in": "DROP"})
    ]


def test_firewall_rules_update_in_place_append_and_delete():
    rule = '  rule {\n    type = "%s"\n    action = "%s"\n  }\n'
    current = firewall_current()
    kept = "".join(
        '  rule {\n    type = "in"\n    action = "ACCEPT"\n    iface = "net1"\n    proto = "ipv6-icmp"\n  }\n'
        for _ in range(1)
    )

    # same first rule, a different second rule, and nothing else: the rest is deleted
    steps = fw(kept + rule % ("out", "DROP"), current)

    assert [(s.method, s.path.removeprefix("nodes/pve/lxc/100/firewall/")) for s in steps] == [
        ("PUT", "rules/1"),
        ("DELETE", "rules/5"),
        ("DELETE", "rules/4"),
        ("DELETE", "rules/3"),
        ("DELETE", "rules/2"),
    ]
    assert steps[0].params == {"type": "out", "action": "DROP", "enable": 1, "delete": "iface,macro"}


def test_firewall_rules_are_appended():
    current = firewall_current(rules=firewall_current()["rules"][:1])
    new = '  rule {\n    type = "out"\n    action = "DROP"\n  }\n'
    first = (
        '  rule {\n    type = "in"\n    action = "ACCEPT"\n    iface = "net1"\n    proto = "ipv6-icmp"\n  }\n'
    )

    steps = fw(first + new, current)

    assert [(s.method, s.path.removeprefix("nodes/pve/lxc/100/firewall/")) for s in steps] == [
        ("POST", "rules")
    ]
    assert steps[0].description == "add rule #1"


def test_firewall_aliases():
    current = firewall_current(
        aliases={
            "same": {"name": "same", "cidr": "192.0.2.0/24"},
            "edit": {"name": "edit", "cidr": "192.0.2.1/32", "comment": "x"},
            "gone": {"name": "Gone", "cidr": "198.51.100.0/24"},
        }
    )
    extra = (
        '  alias "same" {\n    cidr = "192.0.2.0/24"\n  }\n'
        '  alias "edit" {\n    cidr = "192.0.2.2"\n  }\n'
        '  alias "Fresh" {\n    cidr = "203.0.113.0/24"\n    comment = "new"\n  }\n'
    )

    steps = fw(extra, current)

    assert [(s.method, s.path.removeprefix("nodes/pve/lxc/100/firewall/"), s.params) for s in steps] == [
        ("DELETE", "aliases/Gone", {}),
        ("PUT", "aliases/edit", {"cidr": "192.0.2.2/32", "comment": ""}),
        ("POST", "aliases", {"name": "Fresh", "cidr": "203.0.113.0/24", "comment": "new"}),
    ]


def test_firewall_ipsets():
    current = firewall_current(
        ipsets={
            "same": {"name": "same", "entries": [{"cidr": "192.0.2.1/32"}]},
            "edit": {
                "name": "edit",
                "comment": "old",
                "entries": [
                    {"cidr": "192.0.2.1/32"},
                    {"cidr": "192.0.2.2/32", "comment": "x"},
                    {"cidr": "192.0.2.3/32"},
                ],
            },
            "gone": {"name": "Gone", "entries": []},
        }
    )
    extra = (
        '  ipset "same" {\n    entry {\n      cidr = "192.0.2.1"\n    }\n  }\n'
        '  ipset "edit" {\n    comment = "new"\n'
        '    entry {\n      cidr = "192.0.2.1"\n    }\n'
        '    entry {\n      cidr = "192.0.2.2"\n      comment = "y"\n    }\n'
        '    entry {\n      cidr = "192.0.2.9"\n      nomatch = true\n    }\n  }\n'
        '  ipset "fresh" {\n    comment = "c"\n    entry {\n      cidr = "198.51.100.1"\n    }\n  }\n'
    )

    steps = fw(extra, current)

    summary = [(s.method, s.path.removeprefix("nodes/pve/lxc/100/firewall/")) for s in steps]
    assert summary == [
        ("DELETE", "ipset/Gone"),
        ("POST", "ipset"),
        ("DELETE", "ipset/edit/192.0.2.3/32"),
        ("PUT", "ipset/edit/192.0.2.2/32"),
        ("POST", "ipset/edit"),
        ("POST", "ipset"),
        ("POST", "ipset/fresh"),
    ]
    assert steps[0].params == {"force": 1}
    assert steps[1].params == {"name": "edit", "rename": "edit", "comment": "new"}
    assert steps[4].params == {"cidr": "192.0.2.9/32", "nomatch": 1, "comment": ""}


def test_firewall_steps_are_empty_without_a_firewall_block():
    assert firewall_steps("nodes/pve/lxc/100/firewall", {}, {}, None) == []


def test_firewall_steps_for_an_empty_firewall_block_set_nothing():
    steps = fw("", firewall_current())

    assert steps == []


def test_update_only_emits_firewall_steps_when_the_firewall_changed():
    # nothing under firewall differs, but another option does
    desired = canon("protection = true\nfirewall {\n  enable = true\n}\n", base=ALMA_BASE)
    current, slots = config_from_api(copy.deepcopy(ALMA_CONFIG))
    current["firewall"] = firewall_current()
    changes = diff_config(desired, current, existing=True)

    steps = update_steps("pve", 100, desired, current, slots, changes, api_digest="abc")

    assert [s.path for s in steps] == ["nodes/pve/lxc/100/config"]


def test_slots_dataclass_defaults_are_independent():
    first, second = Slots(), Slots()
    first.mount_points["/a"] = "mp0"

    assert second.mount_points == {}


def test_update_a_changed_mount_point_storage_sends_nothing_for_it():
    steps = steps_for('mount_point "/srv" {\n  storage = "vm"\n  size = "1G"\n}\n')

    assert steps == []


def test_a_single_search_domain_is_sent_as_it_is():
    steps = steps_for('dns {\n  domain = "a.example"\n}\n')

    assert config_step(steps).params["searchdomain"] == "a.example"


# --- raw LXC options (written over SSH) ------------------------------------------------

RAW_ALLOW = "lxc.cgroup2.devices.allow"
RAW_DENY = "lxc.cgroup2.devices.deny"
LXC_CURRENT = {"cgroup2": {"devices_allow": ["c 10:200 rwm"], "devices_deny": ["b *:* m"]}}


def raw_steps_for(extra: str, current_lxc=LXC_CURRENT):
    desired = canon(extra, base=ALMA_BASE)
    current, slots = config_from_api(copy.deepcopy(ALMA_CONFIG))
    current["lxc"] = current_lxc
    changes = diff_config(desired, current, existing=True)
    return update_steps("pve", 100, desired, current, slots, changes, api_digest="abc")


def test_a_new_ct_gets_its_raw_options_right_after_it_is_created():
    desired = canon(
        'lxc {\n  cgroup2 {\n    devices_allow = ["c 10:200 rwm"]\n    devices_deny = []\n  }\n}\n'
    )

    create, raw = create_steps("pve", None, desired)

    assert create.method == "POST"
    assert raw == Step(
        "SSH",
        f"nodes/pve/lxc/{VMID_PLACEHOLDER}/raw",
        {RAW_ALLOW: ["c 10:200 rwm"]},
        f"set raw LXC options ({RAW_ALLOW})",
    )


def test_a_new_ct_without_raw_rules_needs_no_ssh_step():
    for extra in ("", "lxc {\n}\n", "lxc {\n  cgroup2 {\n    devices_allow = []\n  }\n}\n"):
        steps = create_steps("pve", 205, canon(extra))

        assert [step.method for step in steps] == ["POST"]


def test_changed_raw_options_are_one_ssh_step_after_the_config_update():
    steps = raw_steps_for(
        'description = "x"\nlxc {\n  cgroup2 {\n    devices_allow = ["c 1:3 rw"]\n    devices_deny = []\n  }\n}\n'
    )

    assert [(step.method, step.path.removeprefix("nodes/pve/lxc/100/")) for step in steps] == [
        ("PUT", "config"),
        ("SSH", "raw"),
    ]
    assert steps[1].params == {RAW_ALLOW: ["c 1:3 rw"], RAW_DENY: []}
    assert steps[1].description == f"set raw LXC options ({RAW_ALLOW}, {RAW_DENY})"


def test_only_the_raw_options_that_changed_are_written():
    steps = raw_steps_for('lxc {\n  cgroup2 {\n    devices_allow = ["c 1:3 rw"]\n    devices_deny = ["b *:* m"]\n  }\n}\n')

    (step,) = steps
    assert step.params == {RAW_ALLOW: ["c 1:3 rw"]}


def test_matching_raw_options_need_no_step():
    assert raw_steps_for('lxc {\n  cgroup2 {\n    devices_deny = ["b *:* m"]\n  }\n}\n') == []


# --- resetting what a block leaves out -------------------------------------------------


def reset_steps(extra: str, api: dict | None = None, firewall: dict | None = None):
    from proxmox.ct_model import complete_with_defaults

    current, slots = config_from_api(copy.deepcopy(ALMA_CONFIG if api is None else api))
    if firewall is not None:
        current["firewall"] = firewall
    desired = complete_with_defaults(canon(extra, base=ALMA_BASE), current)
    changes = diff_config(desired, current, existing=True)
    return update_steps("pve", 100, desired, current, slots, changes, api_digest="abc")


def test_a_network_without_ip6_is_sent_without_it():
    extra = 'network "net0" {\n  name = "eth0"\n  bridge = "vmbr0"\n  firewall = true\n}\n'

    params = config_step(reset_steps(extra)).params

    assert params["net0"] == "name=eth0,bridge=vmbr0,firewall=1,hwaddr=BC:24:11:BB:F1:46,type=veth"


def test_options_without_a_default_are_deleted():
    api = {**ALMA_CONFIG, "cpuunits": 2048, "startup": "order=1", "searchdomain": "a.example", "nameserver": "192.0.2.1"}

    params = config_step(reset_steps("cpu {\n}\nstartup {\n}\ndns {\n}\n", api)).params

    assert {"cores", "cpuunits", "startup", "searchdomain", "nameserver"} <= set(params["delete"].split(","))


def test_a_limit_that_is_reset_is_sent_as_zero():
    params = config_step(reset_steps("cpu {\n  cores = 1\n}\n", {**ALMA_CONFIG, "cpulimit": 2})).params

    assert params["cpulimit"] == 0 and "cpulimit" not in params.get("delete", "")


def test_memory_that_is_reset_is_sent_as_the_default():
    params = config_step(reset_steps("memory {\n}\n")).params

    assert params["swap"] == 512 and "memory" not in params


def test_features_that_are_reset_are_sent_as_off():
    api = {**ALMA_CONFIG, "features": "nesting=1,mount=nfs;cifs"}

    assert config_step(reset_steps("features {\n  fuse = true\n}\n", api)).params["features"] == "fuse=1,nesting=0"


def test_features_with_nothing_left_are_deleted():
    params = config_step(reset_steps("features {\n}\n", {**ALMA_CONFIG, "features": "mount=nfs"})).params

    assert "features" in params["delete"].split(",") and "features" not in params


def test_firewall_options_that_are_reset_are_deleted_or_sent_as_defaults():
    firewall = {"options": {"enable": True, "policy_in": "DROP", "log_level_in": "info"}, "rules": [], "aliases": {}, "ipsets": {}}

    steps = reset_steps("firewall {\n}\n", firewall=firewall)

    (step,) = [s for s in steps if s.path.endswith("/firewall/options")]
    assert step.params == {"enable": 0, "log_level_in": "nolog", "delete": "policy_in"}


def test_a_device_without_options_is_written_without_them():
    api = {**ALMA_CONFIG, "dev0": "/dev/net/tun,mode=0660,gid=5"}

    (step,) = [s for s in reset_steps('device "/dev/net/tun" {\n}\n', api) if s.method == "SSH"]

    assert step.params == {"devices": ["/dev/net/tun"]}


# --- destroying the disk of a removed mount point --------------------------------------

MOUNT_POINT_API = {**ALMA_CONFIG}  # mp0: ct:subvol-100-disk-1 at /srv


def removal_steps(destroy: bool, api: dict | None = None):
    current, slots = config_from_api(copy.deepcopy(MOUNT_POINT_API if api is None else api))
    from proxmox.ct_model import complete_with_defaults

    desired = complete_with_defaults(canon("", base=ALMA_BASE), current)  # no mount point is wanted
    changes = diff_config(desired, current, existing=True)
    return update_steps("pve", 100, desired, current, slots, changes, api_digest="abc", destroy_volumes=destroy)


def test_a_removed_mount_point_is_detached_and_its_disk_is_destroyed_only_on_request():
    without = removal_steps(False)
    with_destroy = removal_steps(True)

    assert [s.method for s in without if s.method == "DESTROY"] == []
    assert [s.method for s in with_destroy if s.method != "DESTROY"] == [s.method for s in without]
    destroy = next(s for s in with_destroy if s.method == "DESTROY")
    assert destroy.path == "nodes/pve/lxc/100/config"
    assert destroy.params == {"volume": "ct:subvol-100-disk-1"}
    assert destroy.description == "destroy the disk ct:subvol-100-disk-1 of the removed mount point /srv"
    assert with_destroy[0].path == "nodes/pve/lxc/100/config" and with_destroy[1] is destroy  # right after it


def test_a_bind_mount_has_no_disk_to_destroy():
    api = {**ALMA_CONFIG, "mp1": "/srv/media,mp=/mnt/media"}

    destroy = [s for s in removal_steps(True, api) if s.method == "DESTROY"]

    assert [s.params["volume"] for s in destroy] == ["ct:subvol-100-disk-1"]


def test_only_removals_destroy_a_disk():
    current, slots = config_from_api(copy.deepcopy(ALMA_CONFIG))
    desired = canon('mount_point "/srv" {\n  storage = "ct"\n  size = "2G"\n  backup = false\n}\n', base=ALMA_BASE)
    changes = diff_config(desired, current, existing=True)

    steps = update_steps("pve", 100, desired, current, slots, changes, api_digest="abc", destroy_volumes=True)

    assert all(s.method != "DESTROY" for s in steps)
