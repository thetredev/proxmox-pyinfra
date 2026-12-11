import copy

import pytest

from fake_pve import ALMA_CONFIG, ALMA_RULES
from hcl_helpers import canon
from proxmox.ct_model import (
    canonical_domains,
    complete_with_defaults,
    config_from_api,
    diff_config,
    manages_lxc,
    reboot_note,
    touched_options,
)
from proxmox.firewall import canonical_address_spec, canonical_cidr, canonical_rule, firewall_from_api
from proxmox.model_common import format_size, gib, parse_property_string, parse_size
from proxmox.plan_model import OP_ADD, OP_CHANGE, OP_REMOVE, Change

# --- sizes -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "size"),
    [
        ("8", 8),
        ("100K", 100 * 1024),
        ("512M", 512 * 1024**2),
        ("8G", 8 * 1024**3),
        ("1.5G", 1536 * 1024**2),
        ("2T", 2 * 1024**4),
        ("2GiB", 2 * 1024**3),
    ],
)
def test_parse_size(text, size):
    assert parse_size(text) == size


@pytest.mark.parametrize("text", ["", "G", "-1G", "8GB", "8 G", "1.5.5G"])
def test_parse_size_rejects_garbage(text):
    with pytest.raises(ValueError, match="not a size"):
        parse_size(text)


@pytest.mark.parametrize(
    ("size", "text"),
    [(8 * 1024**3, "8G"), (1536 * 1024**2, "1536M"), (1024**4, "1T"), (100, "100"), (0, "0")],
)
def test_format_size_uses_the_largest_exact_unit(size, text):
    assert format_size(size) == text


@pytest.mark.parametrize("text", ["8G", "512M", "1536M", "1T", "3"])
def test_format_then_parse_is_stable(text):
    assert format_size(parse_size(text)) == format_size(parse_size(format_size(parse_size(text))))


@pytest.mark.parametrize(
    ("size", "number"),
    [("8G", "8"), ("512M", "0.5"), ("1536M", "1.5"), ("1T", "1024"), ("1G", "1"), ("256M", "0.25")],
)
def test_gib(size, number):
    assert gib(size) == number


# --- property strings ------------------------------------------------------------------


def test_parse_property_string():
    assert parse_property_string("a=1,b=two,c=") == {"a": "1", "b": "two", "c": ""}


def test_parse_property_string_default_key():
    assert parse_property_string("/dev/fuse,mode=0660", "path") == {
        "path": "/dev/fuse",
        "mode": "0660",
    }
    assert parse_property_string("ct:vol,mp=/srv", "volume") == {"volume": "ct:vol", "mp": "/srv"}


def test_parse_property_string_ignores_empty_parts():
    assert parse_property_string(" a=1 ,, b=2 ,") == {"a": "1", "b": "2"}


@pytest.mark.parametrize("text", ["a=1,stray", "stray,a=1"])
def test_parse_property_string_rejects_a_bare_value_without_default_key(text):
    with pytest.raises(ValueError, match="unexpected value"):
        parse_property_string(text)


def test_parse_property_string_rejects_a_second_bare_value():
    with pytest.raises(ValueError, match="unexpected value"):
        parse_property_string("one,two", "path")


# --- canonical values ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("192.0.2.5/24", "192.0.2.0/24"),
        ("192.0.2.1", "192.0.2.1/32"),
        ("2001:DB8:0:0::1", "2001:db8::1/128"),
        ("lan", "lan"),
        ("dc/lan", "dc/lan"),
        ("not an ip!", "not an ip!"),
    ],
)
def test_canonical_cidr(value, expected):
    assert canonical_cidr(value) == expected


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("+trusted", "+trusted"),
        ("lan", "lan"),
        ("guest/lan", "guest/lan"),
        ("2001:DB8::1", "2001:db8::1"),
        ("192.0.2.0/24,198.51.100.7", "192.0.2.0/24,198.51.100.7"),
        ("192.0.2.1-192.0.2.9", "192.0.2.1-192.0.2.9"),
        ("2001:DB8::1-2001:DB8::FF", "2001:db8::1-2001:db8::ff"),
        ("2001:db8::10/128", "2001:db8::10/128"),
    ],
)
def test_canonical_address_spec(spec, expected):
    assert canonical_address_spec(spec) == expected


def test_canonical_rule_drops_what_proxmox_defaults_or_derives():
    rule = {
        "pos": 3,
        "digest": "x",
        "type": "in",
        "action": "ACCEPT",
        "enable": 1,
        "log": "nolog",
        "ipversion": 6,
        "comment": "",
        "proto": "tcp",
        "dport": 80,
        "sport": "1024:65535",
        "macro": "dns",
        "icmp-type": "echo-request",
        "iface": "net0",
    }

    assert canonical_rule(rule) == {
        "type": "in",
        "action": "ACCEPT",
        "proto": "tcp",
        "dport": "80",
        "sport": "1024:65535",
        "macro": "DNS",
        "icmp_type": "echo-request",
        "iface": "net0",
    }


def test_canonical_rule_keeps_a_disabled_rule_and_a_log_level():
    rule = canonical_rule({"type": "in", "action": "DROP", "enable": 0, "log": "info"})

    assert rule == {"type": "in", "action": "DROP", "enable": False, "log": "info"}


def test_canonical_rule_keeps_unknown_macros_and_addresses():
    rule = canonical_rule({"macro": "Custom", "dest": "192.0.2.1", "source": "+set"})

    assert rule == {"macro": "Custom", "dest": "192.0.2.1", "source": "+set"}


# --- canonicalize (the configuration) --------------------------------------------------


def test_canonicalize_scalars():
    out = canon(
        'tags = ["b", "a"]\ndescription = "text\\n\\n"\nostype = "centos"\nstart_on_boot = true\n'
        'vmid = 205\nnode = "pve"\npool = "prod"\nostemplate = "local:vztmpl/x.tar.xz"\n'
        'environment = { A = "1" }\n'
    )

    assert out["tags"] == ["a", "b"]
    assert out["description"] == "text"
    assert out["ostype"] == "centos"
    assert out["start_on_boot"] is True
    assert (out["vmid"], out["node"], out["pool"]) == (205, "pve", "prod")
    assert out["ostemplate"] == "local:vztmpl/x.tar.xz"
    assert out["environment"] == {"A": "1"}


def test_canonicalize_blocks():
    out = canon(
        'features {\n  nesting = true\n  mount = ["nfs", "cifs"]\n}\n'
        "cpu {\n  cores = 2\n  limit = 1.5\n}\nmemory {\n  swap = 64\n}\n"
        "startup {\n  order = 1\n}\n"
        'dns {\n  domain  = "example.local"\n  servers = ["192.0.2.53"]\n}\n'
    )

    assert out["features"] == {"nesting": True, "mount": ["cifs", "nfs"]}
    assert out["cpu"] == {"cores": 2, "limit": 1.5}
    assert out["memory"] == {"swap": 64}
    assert out["startup"] == {"order": 1}
    assert out["dns"] == {"domain": "example.local", "servers": ["192.0.2.53"]}


def test_canonicalize_dns_list_and_null():
    out = canon('dns {\n  domain = ["a.example", "b.example"]\n  servers = null\n}\n')

    assert out["dns"] == {"domain": ["a.example", "b.example"], "servers": None}


def test_canonicalize_volumes_sort_options_and_normalise_sizes():
    out = canon(
        'mount_point "/srv" {\n  storage = "ct"\n  size = "1024M"\n  mount_options = ["noatime", "discard"]\n}\n',
        base='hostname = "app"\nrootfs {\n  storage = "ct"\n  size = "8192M"\n}\n',
    )

    assert out["rootfs"] == {"storage": "ct", "size": "8G"}
    assert out["mount_points"] == {"/srv": {"storage": "ct", "size": "1G", "mount_options": ["discard", "noatime"]}}


def test_canonicalize_devices_merges_the_list_and_the_blocks():
    out = canon('devices = ["/dev/net/tun"]\ndevice "/dev/fuse" {\n  mode = "0660"\n}\n')

    assert out["devices"] == {"/dev/net/tun": {}, "/dev/fuse": {"mode": "0660"}}


def test_canonicalize_only_device_blocks():
    out = canon('device "/dev/fuse" {\n  gid = 5\n}\n')

    assert out["devices"] == {"/dev/fuse": {"gid": 5}}


def test_canonicalize_networks_normalise_addresses():
    out = canon(
        'network "net0" {\n  name = "eth0"\n  bridge = "vmbr0"\n'
        '  mac_address = "bc:24:11:00:00:01"\n  trunks = [20, 10]\n'
        '  ip = "192.0.2.10/24"\n  ip6 = "2001:DB8:0::10/64"\n  gateway6 = "2001:DB8::2"\n}\n'
        'network "net1" {\n  name = "eth1"\n  bridge = "vmbr1"\n  mac_address = null\n'
        '  ip = "dhcp"\n  ip6 = "auto"\n}\n'
    )

    assert out["networks"]["net0"] == {
        "name": "eth0",
        "bridge": "vmbr0",
        "mac_address": "BC:24:11:00:00:01",
        "trunks": [10, 20],
        "ip": "192.0.2.10/24",
        "ip6": "2001:db8::10/64",
        "gateway6": "2001:db8::2",
    }
    assert out["networks"]["net1"] == {
        "name": "eth1",
        "bridge": "vmbr1",
        "ip": "dhcp",
        "ip6": "auto",
    }


def test_canonicalize_keeps_unparsable_addresses_as_typed():
    from proxmox.ct_model import canonical_network

    body = canonical_network({"ip": "weird", "ip6": "weird", "gateway": "weird"})

    assert body == {"ip": "weird", "ip6": "weird", "gateway": "weird"}


def test_canonicalize_firewall():
    out = canon(
        'firewall {\n  enable = true\n  policy_in = "DROP"\n'
        '  alias "Lan" {\n    cidr = "192.0.2.5/24"\n    comment = "the LAN"\n  }\n'
        '  alias "plain" {\n    cidr = "198.51.100.7"\n  }\n'
        '  ipset "Trusted" {\n    comment = "ok"\n'
        '    entry {\n      cidr = "198.51.100.9"\n      nomatch = true\n      comment = "no"\n    }\n'
        '    entry {\n      cidr = "192.0.2.0/24"\n    }\n  }\n'
        '  ipset "empty" {\n  }\n'
        '  rule {\n    type = "in"\n    action = "ACCEPT"\n    proto = "tcp"\n    dport = 80\n'
        '    enable = true\n    log = "nolog"\n    macro = "dns"\n    dest = "192.0.2.0/24"\n  }\n'
        "}\n"
    )

    assert out["firewall"]["options"] == {"enable": True, "policy_in": "DROP"}
    assert out["firewall"]["aliases"] == {
        "lan": {"name": "Lan", "cidr": "192.0.2.0/24", "comment": "the LAN"},
        "plain": {"name": "plain", "cidr": "198.51.100.7/32"},
    }
    assert out["firewall"]["ipsets"]["trusted"] == {
        "name": "Trusted",
        "comment": "ok",
        "entries": [
            {"cidr": "192.0.2.0/24"},
            {"cidr": "198.51.100.9/32", "nomatch": True, "comment": "no"},
        ],
    }
    assert out["firewall"]["ipsets"]["empty"] == {"name": "empty", "entries": []}
    assert out["firewall"]["rules"] == [
        {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "80", "macro": "DNS", "dest": "192.0.2.0/24"}
    ]


def test_canonicalize_empty_firewall_block():
    assert canon("firewall {\n}\n")["firewall"] == {}


# --- config_from_api (the live CT) -----------------------------------------------------


def test_config_from_api_matches_the_canonical_alma_config():
    out, slots = config_from_api(ALMA_CONFIG)

    assert out["hostname"] == "alma"
    assert out["architecture"] == "amd64"
    assert out["description"] == "## Some AlmaLinux CT"
    assert out["unprivileged"] is True
    assert out["start_on_boot"] is True
    assert out["features"] == {"nesting": True}
    assert out["cpu"] == {"cores": 1}
    assert out["memory"] == {"dedicated": 512, "swap": 128}
    assert out["rootfs"] == {
        "volume": "ct:subvol-100-disk-0",
        "storage": "ct",
        "size": "8G",
        "mount_options": ["discard", "lazytime", "noatime", "nosuid"],
    }
    assert out["mount_points"]["/srv"] == {
        "volume": "ct:subvol-100-disk-1",
        "storage": "ct",
        "size": "1G",
        "backup": True,
        "mount_options": ["discard", "lazytime", "noatime", "nosuid"],
    }
    assert out["devices"] == {"/dev/net/tun": {}}
    assert out["dns"] == {"domain": "infra.example.com"}
    assert out["networks"]["net0"] == {
        "name": "eth0",
        "bridge": "vmbr0",
        "firewall": True,
        "gateway6": "2001:db8::2",
        "mac_address": "BC:24:11:BB:F1:46",
        "ip6": "2001:db8::10/64",
        "type": "veth",
    }
    assert out["networks"]["net1"]["ip"] == "dhcp"
    assert slots.mount_points == {"/srv": "mp0"}
    assert slots.devices == {"/dev/net/tun": "dev0"}


def test_config_from_api_every_option():
    api = {
        "hostname": "app",
        "ostype": "debian",
        "arch": "arm64",
        "onboot": "1",
        "unprivileged": 0,
        "protection": 1,
        "template": 0,
        "debug": 1,
        "console": 0,
        "cmode": "shell",
        "tty": "4",
        "entrypoint": "/init",
        "hookscript": "local:snippets/h.pl",
        "timezone": "Europe/Berlin",
        "description": "d\n",
        "tags": "b;a",
        "env": "A=1\0B=x=y",
        "features": "fuse=1,keyctl=1,mount=nfs;cifs,nesting=0",
        "cores": 2,
        "cpulimit": "1.5",
        "cpuunits": 100,
        "memory": 1024,
        "swap": 0,
        "startup": "order=2,up=30,down=60",
        "searchdomain": "a.example b.example",
        "nameserver": "192.0.2.1,192.0.2.2 fe80::1%eth0",
        "rootfs": "local-lvm:vm-1-disk-0,acl=1,idmap=passthrough,quota=0,replicate=0,ro=1,shared=1,size=8G",
        "mp3": "/srv/media,mp=/mnt/media,ro=1,shared=1",
        "mp0": "ct:subvol-1-disk-1,mp=/data,backup=1,keepattrs=1,size=512M",
        "dev1": "/dev/fuse,deny-write=1,gid=100,mode=0660,uid=200",
        "net0": "name=eth0,bridge=vmbr0,firewall=1,gw=192.0.2.1,gw6=2001:db8::1,host-managed=1,"
        "hwaddr=bc:24:11:00:00:01,ip=192.0.2.10/24,ip6=2001:db8::10/64,link_down=1,mtu=1500,"
        "rate=12.5,tag=100,trunks=20;10,type=veth",
        "digest": "ignored",
        "lock": "backup",
        "unused0": "ct:subvol-1-disk-9",
    }

    out, slots = config_from_api(api)

    assert out["description"] == "d"
    assert out["tags"] == ["a", "b"]
    assert out["environment"] == {"A": "1", "B": "x=y"}
    assert out["features"] == {"fuse": True, "keyctl": True, "nesting": False, "mount": ["cifs", "nfs"]}
    assert out["cpu"] == {"cores": 2, "limit": 1.5, "units": 100}
    assert out["memory"] == {"dedicated": 1024, "swap": 0}
    assert out["startup"] == {"order": 2, "up": 30, "down": 60}
    assert out["dns"] == {
        "domain": ["a.example", "b.example"],
        "servers": ["192.0.2.1", "192.0.2.2", "fe80::1%eth0"],
    }
    assert out["rootfs"] == {
        "volume": "local-lvm:vm-1-disk-0",
        "storage": "local-lvm",
        "size": "8G",
        "acl": True,
        "idmap": "passthrough",
        "quota": False,
        "replicate": False,
        "read_only": True,
        "shared": True,
    }
    assert out["mount_points"]["/mnt/media"] == {  # a bind mount has no storage
        "volume": "/srv/media",
        "read_only": True,
        "shared": True,
    }
    assert out["mount_points"]["/data"]["keepattrs"] is True
    assert slots.mount_points == {"/mnt/media": "mp3", "/data": "mp0"}
    assert out["devices"] == {"/dev/fuse": {"deny_write": True, "gid": 100, "mode": "0660", "uid": 200}}
    assert out["networks"]["net0"] == {
        "name": "eth0",
        "bridge": "vmbr0",
        "firewall": True,
        "gateway": "192.0.2.1",
        "gateway6": "2001:db8::1",
        "host_managed": True,
        "mac_address": "BC:24:11:00:00:01",
        "ip": "192.0.2.10/24",
        "ip6": "2001:db8::10/64",
        "link_down": True,
        "mtu": 1500,
        "rate_limit": 12.5,
        "vlan_tag": 100,
        "trunks": [10, 20],
        "type": "veth",
    }
    assert {k: out[k] for k in ("ostype", "architecture", "console_mode", "tty", "debug")} == {
        "ostype": "debian",
        "architecture": "arm64",
        "console_mode": "shell",
        "tty": 4,
        "debug": True,
    }
    assert "lock" not in out and "digest" not in out and "unused0" not in out


def test_config_from_api_of_an_empty_config():
    out, slots = config_from_api({})

    assert out == {}
    assert slots.mount_points == {} and slots.devices == {}


def test_config_from_api_integer_rate_stays_integer():
    out, _ = config_from_api({"net0": "name=eth0,rate=10"})

    assert out["networks"]["net0"]["rate_limit"] == 10
    assert isinstance(out["networks"]["net0"]["rate_limit"], int)


def test_firewall_from_api():
    out = firewall_from_api(
        {"enable": 1, "radv": "0", "policy_in": "DROP", "log_level_in": "info", "digest": "x"},
        copy.deepcopy(ALMA_RULES[:2]),
        [{"name": "LAN", "cidr": "192.0.2.0/24", "comment": "x", "digest": "d", "ipversion": 4}],
        {
            "trusted": (
                {"name": "trusted", "comment": "ok", "digest": "d"},
                [
                    {"cidr": "198.51.100.7", "nomatch": 1, "comment": "c", "digest": "d"},
                    {"cidr": "192.0.2.0/24"},
                ],
            )
        },
    )

    assert out["options"] == {
        "enable": True,
        "radv": False,
        "policy_in": "DROP",
        "log_level_in": "info",
    }
    assert out["rules"] == [
        {"type": "in", "action": "ACCEPT", "iface": "net1", "proto": "ipv6-icmp"},
        {"type": "in", "action": "ACCEPT", "iface": "net1", "macro": "DNS"},
    ]
    assert out["aliases"] == {"lan": {"name": "LAN", "cidr": "192.0.2.0/24", "comment": "x"}}
    assert out["ipsets"]["trusted"]["entries"] == [
        {"cidr": "192.0.2.0/24"},
        {"cidr": "198.51.100.7/32", "nomatch": True, "comment": "c"},
    ]


def test_firewall_from_api_with_nothing_defined():
    assert firewall_from_api({}, [], [], {}) == {
        "options": {},
        "rules": [],
        "aliases": {},
        "ipsets": {},
    }


# --- diff_config -----------------------------------------------------------------------


def alma_current():
    return config_from_api(ALMA_CONFIG)[0]


def diff(extra: str, current=None, *, existing=True, base=None):
    desired = canon(extra, base=base) if base is not None else canon(extra)
    cur = alma_current() if current is None else current
    return diff_config(desired, cur, existing=existing)


ALMA_BASE = 'hostname = "alma"\nrootfs {\n  storage = "ct"\n  size = "8G"\n}\n'


def alma_diff(extra: str, current=None):
    return diff(extra, current, base=ALMA_BASE)


def test_diff_of_a_matching_config_is_empty():
    assert alma_diff("") == []


def test_diff_ignores_what_the_config_does_not_set():
    # the live CT has a MAC address, features, a mount point, ... none of which are in the config
    assert diff_config({"hostname": "alma"}, alma_current(), existing=True) == []


def test_diff_scalar_change_add_and_remove():
    changes = alma_diff('ostype = "debian"\nprotection = true\ntimezone = "Europe/Berlin"\n')

    assert changes == [
        Change("ostype", OP_CHANGE, "centos", "debian"),
        Change("protection", OP_CHANGE, False, True),
        Change("timezone", OP_ADD, None, "Europe/Berlin"),
    ]


def test_diff_explicit_defaults_are_not_changes():
    extra = (
        'protection = false\ndebug = false\ntemplate = false\nconsole = true\nconsole_mode = "tty"\n'
        'tty = 2\nentrypoint = "/sbin/init"\nenvironment = {}\ntags = []\n'
        'architecture = "amd64"\n'
    )

    assert alma_diff(extra) == []


def test_diff_bool_and_int_are_not_confused():
    changes = diff_config({"tty": 1}, {"tty": True}, existing=True)

    assert changes == [Change("tty", OP_CHANGE, True, 1)]


def test_diff_block_defaults():
    extra = (
        "features {\n  fuse = false\n  nesting = true\n  mount = []\n}\n"
        "cpu {\n  limit = 0\n}\nmemory {\n  dedicated = 512\n}\n"
    )

    assert alma_diff(extra) == []


def test_diff_block_changes():
    changes = alma_diff(
        "features {\n  fuse = true\n  nesting = false\n}\ncpu {\n  cores = 4\n  units = 100\n}\n"
        "memory {\n  dedicated = 1024\n}\nstartup {\n  order = 3\n}\n"
    )

    assert changes == [
        Change("features.fuse", OP_CHANGE, False, True),
        Change("features.nesting", OP_CHANGE, True, False),
        Change("cpu.cores", OP_CHANGE, 1, 4),
        Change("cpu.units", OP_ADD, None, 100),
        Change("memory.dedicated", OP_CHANGE, 512, 1024),
        Change("startup.order", OP_ADD, None, 3),
    ]


def test_diff_dns_null_removes_the_setting():
    changes = alma_diff("dns {\n  domain = null\n  servers = null\n}\n")

    assert changes == [Change("dns.domain", OP_REMOVE, "infra.example.com", None)]


def test_diff_dns_null_when_nothing_is_set_is_no_change():
    current = alma_current()
    del current["dns"]

    assert alma_diff("dns {\n  domain = null\n}\n", current) == []


def test_diff_dns_adds_servers():
    changes = alma_diff('dns {\n  servers = ["192.0.2.53"]\n}\n')

    assert changes == [Change("dns.servers", OP_ADD, None, ["192.0.2.53"])]


def test_diff_rootfs_size_grows_or_shrinks():
    grow = diff_config({"rootfs": {"size": "16G"}}, alma_current(), existing=True)
    shrink = diff_config({"rootfs": {"size": "4G"}}, alma_current(), existing=True)

    assert grow == [Change("rootfs.size", OP_CHANGE, "8G", "16G", "grow")]
    assert shrink == [Change("rootfs.size", OP_CHANGE, "8G", "4G", "shrink")]


def test_diff_rootfs_storage_and_options():
    changes = diff_config(
        {"rootfs": {"storage": "vm", "acl": True, "mount_options": ["noatime"]}},
        alma_current(),
        existing=True,
    )

    assert changes == [
        Change("rootfs.storage", OP_CHANGE, "ct", "vm"),
        Change("rootfs.acl", OP_ADD, None, True),
        Change(
            "rootfs.mount_options",
            OP_CHANGE,
            ["discard", "lazytime", "noatime", "nosuid"],
            ["noatime"],
        ),
    ]


def test_diff_mount_points():
    extra = (
        'mount_point "/srv" {\n  storage = "ct"\n  size = "2G"\n  backup = false\n}\n'
        'mount_point "/new" {\n  storage = "ct"\n  size = "5G"\n}\n'
    )

    changes = alma_diff(extra)

    assert changes == [
        Change("mount_point[/srv].size", OP_CHANGE, "1G", "2G", "grow"),
        Change("mount_point[/srv].backup", OP_CHANGE, True, False),
        Change("mount_point[/new]", OP_ADD, None, {"storage": "ct", "size": "5G"}),
    ]


def test_diff_mount_points_not_in_the_config_are_removed():
    changes = alma_diff('mount_point "/other" {\n  storage = "ct"\n  size = "1G"\n}\n')

    removed = [c for c in changes if c.op == OP_REMOVE]
    assert [c.path for c in removed] == ["mount_point[/srv]"]
    assert removed[0].before["volume"] == "ct:subvol-100-disk-1"


def test_diff_devices():
    changes = alma_diff('devices = ["/dev/fuse"]\n')

    assert changes == [
        Change("device[/dev/fuse]", OP_ADD, None, {}),
        Change("device[/dev/net/tun]", OP_REMOVE, {}, None),
    ]


def test_diff_device_options():
    changes = alma_diff('device "/dev/net/tun" {\n  mode = "0660"\n  deny_write = false\n}\n')

    assert changes == [Change("device[/dev/net/tun].mode", OP_ADD, None, "0660")]


def test_diff_networks():
    extra = (
        'network "net0" {\n  name = "eth0"\n  bridge = "vmbr2"\n  firewall = false\n'
        '  ip6 = "2001:db8::10/64"\n}\n'
        'network "net2" {\n  name = "eth2"\n  bridge = "vmbr0"\n}\n'
    )

    changes = alma_diff(extra)

    paths = [(c.path, c.op) for c in changes]
    assert paths == [
        ("network[net0].bridge", OP_CHANGE),
        ("network[net0].firewall", OP_CHANGE),
        ("network[net2]", OP_ADD),
        ("network[net1]", OP_REMOVE),
    ]


def test_diff_network_defaults_are_not_changes():
    extra = 'network "net1" {\n  name = "eth1"\n  bridge = "vmbr1"\n  link_down = false\n  type = "veth"\n}\n'
    current = alma_current()
    del current["networks"]["net0"]

    assert alma_diff(extra, current) == []


def test_diff_mac_address_null_leaves_the_mac_alone():
    extra = (
        'network "net0" {\n  name = "eth0"\n  bridge = "vmbr0"\n  mac_address = null\n}\n'
        'network "net1" {\n  name = "eth1"\n  bridge = "vmbr1"\n}\n'
    )

    assert alma_diff(extra) == []


def test_diff_mac_address_change():
    extra = (
        'network "net0" {\n  name = "eth0"\n  bridge = "vmbr0"\n  mac_address = "BC:24:11:00:00:01"\n}\n'
        'network "net1" {\n  name = "eth1"\n  bridge = "vmbr1"\n}\n'
    )

    assert [c.path for c in alma_diff(extra)] == ["network[net0].mac_address"]


# --- diff_config: the firewall ---------------------------------------------------------


def alma_firewall_current():
    current = alma_current()
    current["firewall"] = firewall_from_api({"enable": 1, "radv": 0}, copy.deepcopy(ALMA_RULES), [], {})
    return current


def test_diff_firewall_options():
    changes = alma_diff(
        "firewall {\n  enable = false\n  radv = false\n  ndp = true\n  macfilter = false\n"
        '  policy_in = "DROP"\n  log_level_in = "nolog"\n}\n',
        alma_firewall_current(),
    )

    assert changes == [
        Change("firewall.enable", OP_CHANGE, True, False),
        Change("firewall.macfilter", OP_CHANGE, True, False),
        Change("firewall.policy_in", OP_ADD, None, "DROP"),
    ]


def rule_block(**fields):
    body = "".join(f'    {key} = "{value}"\n' for key, value in fields.items())
    return "  rule {\n" + body + "  }\n"


def test_diff_firewall_rules_are_unmanaged_unless_listed():
    assert alma_diff("firewall {\n  enable = true\n}\n", alma_firewall_current()) == []


def test_diff_firewall_rules_identical():
    current = alma_firewall_current()
    desired = canon("", base=ALMA_BASE)
    desired["firewall"] = {"rules": copy.deepcopy(current["firewall"]["rules"])}

    assert diff_config(desired, current, existing=True) == []


def test_diff_firewall_rules_append_change_and_remove():
    current = alma_firewall_current()
    rules = copy.deepcopy(current["firewall"]["rules"])

    def with_rules(new_rules):
        desired = canon("", base=ALMA_BASE)
        desired["firewall"] = {"rules": new_rules}
        return diff_config(desired, current, existing=True)

    appended = with_rules([*rules, {"type": "out", "action": "DROP"}])
    assert [(c.path, c.op) for c in appended] == [("firewall.rule[6]", OP_ADD)]

    changed = with_rules([*rules[:2], {"type": "out", "action": "DROP"}, *rules[3:]])
    assert [(c.path, c.op) for c in changed] == [("firewall.rule[2]", OP_CHANGE)]

    removed = with_rules(rules[:4])
    assert [(c.path, c.op) for c in removed] == [
        ("firewall.rule[4]", OP_REMOVE),
        ("firewall.rule[5]", OP_REMOVE),
    ]
    assert removed[0].before == rules[4]


def test_diff_firewall_aliases():
    current = alma_firewall_current()
    current["firewall"]["aliases"] = {
        "keep": {"name": "keep", "cidr": "192.0.2.0/24"},
        "change": {"name": "change", "cidr": "192.0.2.1/32", "comment": "old"},
        "gone": {"name": "gone", "cidr": "198.51.100.0/24"},
    }
    desired = canon("", base=ALMA_BASE)
    desired["firewall"] = {
        "aliases": {
            "keep": {"name": "Keep", "cidr": "192.0.2.0/24"},
            "change": {"name": "change", "cidr": "192.0.2.2/32"},
            "new": {"name": "new", "cidr": "203.0.113.0/24"},
        }
    }

    changes = diff_config(desired, current, existing=True)

    assert [(c.path, c.op) for c in changes] == [
        ("firewall.alias[change].cidr", OP_CHANGE),
        ("firewall.alias[change].comment", OP_CHANGE),
        ("firewall.alias[new]", OP_ADD),
        ("firewall.alias[gone]", OP_REMOVE),
    ]


def test_diff_firewall_ipsets():
    current = alma_firewall_current()
    current["firewall"]["ipsets"] = {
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
        "gone": {"name": "gone", "entries": []},
    }
    desired = canon("", base=ALMA_BASE)
    desired["firewall"] = {
        "ipsets": {
            "same": {"name": "same", "entries": [{"cidr": "192.0.2.1/32"}]},
            "edit": {
                "name": "edit",
                "entries": [
                    {"cidr": "192.0.2.1/32"},
                    {"cidr": "192.0.2.2/32", "comment": "y"},
                    {"cidr": "192.0.2.9/32"},
                ],
            },
            "new": {"name": "new", "entries": []},
        }
    }

    changes = diff_config(desired, current, existing=True)

    assert [(c.path, c.op) for c in changes] == [
        ("firewall.ipset[edit].comment", OP_CHANGE),
        ("firewall.ipset[edit].entry[192.0.2.2/32]", OP_CHANGE),
        ("firewall.ipset[edit].entry[192.0.2.9/32]", OP_ADD),
        ("firewall.ipset[edit].entry[192.0.2.3/32]", OP_REMOVE),
        ("firewall.ipset[new]", OP_ADD),
        ("firewall.ipset[gone]", OP_REMOVE),
    ]


# --- a new CT --------------------------------------------------------------------------


def test_diff_of_a_new_ct_adds_everything_including_create_only_options():
    desired = canon(
        'ostemplate = "local:vztmpl/x.tar.xz"\npool = "prod"\nvmid = 150\n'
        "protection = false\nmemory {\n  dedicated = 512\n}\n"
        'mount_point "/srv" {\n  storage = "ct"\n  size = "1G"\n}\n'
        "firewall {\n  enable = false\n}\n"
    )

    changes = diff_config(desired, {}, existing=False)

    paths = [change.path for change in changes]
    assert {"vmid", "pool", "ostemplate", "hostname", "protection"} <= set(paths)
    assert "memory.dedicated" in paths  # no defaults when creating: it is set explicitly
    assert "firewall.enable" in paths
    assert all(change.op == OP_ADD for change in changes)


def test_diff_of_an_existing_ct_skips_create_only_options():
    desired = canon('ostemplate = "local:vztmpl/x.tar.xz"\npool = "prod"\nvmid = 100\n', base=ALMA_BASE)

    assert diff_config(desired, alma_current(), existing=True) == []


def test_touched_options():
    changes = [
        Change("memory.dedicated", OP_CHANGE),
        Change("network[net0]", OP_ADD),
        Change("firewall.rule[1]", OP_ADD),
        Change("hostname", OP_CHANGE),
        Change("mount_point[/srv].size", OP_CHANGE),
    ]

    assert touched_options(changes) == {"memory", "network", "firewall", "hostname", "mount_point"}


@pytest.mark.parametrize(
    "path",
    [
        "features.nesting",
        "features.mount",
        "mount_point[/srv]",
        "mount_point[/srv].mount_options",
        "mount_point[/srv].backup",
        "rootfs.mount_options",
        "rootfs.quota",
        "device[/dev/net/tun]",
        "architecture",
        "ostype",
        "console_mode",
        "tty",
        "hostname",
        "dns.domain",
        "dns.servers",
        "timezone",
        "entrypoint",
        "environment",
        "lxc.cgroup2.devices_allow",
    ],
)
def test_reboot_note_for_options_a_running_ct_applies_after_a_reboot(path):
    assert reboot_note(path) == "requires reboot"


@pytest.mark.parametrize(
    "path",
    [
        "memory.dedicated",
        "memory.swap",
        "cpu.cores",
        "network[net0]",
        "network[net1].bridge",
        "description",
        "tags",
        "start_on_boot",
        "startup.order",
        "protection",
        "firewall.rule[0]",
        "firewall.enable",
        # growing a volume happens live
        "rootfs.size",
        "mount_point[/srv].size",
    ],
)
def test_reboot_note_is_none_for_what_applies_live(path):
    assert reboot_note(path) is None


def test_reboot_note_for_unprivileged_asks_for_a_restore():
    assert reboot_note("unprivileged") == "requires backup and restore, not just a reboot"


def test_a_single_search_domain_is_a_string_and_several_are_a_list():
    """As the reference (configs/ct.hcl) writes it: `domain` is a name, or a list of names."""
    assert canonical_domains("a.example") == "a.example"
    assert canonical_domains(["a.example"]) == "a.example"
    assert canonical_domains(["a.example", "b.example"]) == ["a.example", "b.example"]
    assert canonical_domains(None) is None
    assert canonical_domains([]) == []


def test_the_search_domain_of_a_live_ct_has_the_same_shape_as_the_configuration():
    one = config_from_api({"searchdomain": "a.example"})[0]["dns"]
    several = config_from_api({"searchdomain": "a.example b.example"})[0]["dns"]

    assert one == canon('dns {\n  domain = ["a.example"]\n}\n')["dns"] == {"domain": "a.example"}
    assert several == {"domain": ["a.example", "b.example"]}
    assert diff_config({"dns": {"domain": "a.example"}}, {"dns": one}, existing=True) == []


def test_a_single_dns_server_stays_a_list():
    assert canon('dns {\n  servers = ["192.0.2.53"]\n}\n')["dns"] == {"servers": ["192.0.2.53"]}


# --- raw LXC options -------------------------------------------------------------------

LXC_CURRENT = {"lxc": {"cgroup2": {"devices_allow": ["c 10:200 rwm"], "devices_deny": ["b *:* m"]}}}


def lxc_diff(extra: str, current=None, **options):
    cur = {**alma_current(), **(LXC_CURRENT if current is None else current)}
    return diff(extra, cur, base=ALMA_BASE, **options)


def test_canonical_lxc_options_are_sorted():
    out = canon(
        'lxc {\n  cgroup2 {\n    devices_allow = ["c 226:128 rw", "c 10:200 rwm"]\n    devices_deny = []\n  }\n}\n'
    )

    assert out["lxc"] == {"cgroup2": {"devices_allow": ["c 10:200 rwm", "c 226:128 rw"], "devices_deny": []}}


def test_canonical_empty_lxc_blocks():
    assert canon("lxc {\n}\n")["lxc"] == {}
    assert canon("lxc {\n  cgroup2 {\n  }\n}\n")["lxc"] == {"cgroup2": {}}
    assert "lxc" not in canon("")


def test_manages_lxc_only_when_an_option_is_set():
    assert not manages_lxc(canon(""))
    assert not manages_lxc(canon("lxc {\n}\n"))
    assert not manages_lxc(canon("lxc {\n  cgroup2 {\n  }\n}\n"))
    assert manages_lxc(canon("lxc {\n  cgroup2 {\n    devices_allow = []\n  }\n}\n"))
    assert manages_lxc(canon('lxc {\n  cgroup2 {\n    devices_deny = ["a"]\n  }\n}\n'))


def test_lxc_that_matches_is_no_change():
    extra = 'lxc {\n  cgroup2 {\n    devices_allow = ["c 10:200 rwm"]\n    devices_deny = ["b *:* m"]\n  }\n}\n'

    assert lxc_diff(extra) == []


def test_lxc_order_of_rules_is_no_change():
    current = {"lxc": {"cgroup2": {"devices_allow": ["a", "c 1:3 rw"]}}}

    assert lxc_diff('lxc {\n  cgroup2 {\n    devices_allow = ["c 1:3 rw", "a"]\n  }\n}\n', current) == []


def test_lxc_rules_added_changed_and_removed():
    extra = 'lxc {\n  cgroup2 {\n    devices_allow = ["c 1:3 rw", "c 10:200 rwm"]\n    devices_deny = []\n  }\n}\n'

    assert lxc_diff(extra) == [
        Change("lxc.cgroup2.devices_allow", OP_CHANGE, ["c 10:200 rwm"], ["c 10:200 rwm", "c 1:3 rw"]),
        Change("lxc.cgroup2.devices_deny", OP_REMOVE, ["b *:* m"], None),
    ]


def test_lxc_rules_for_an_option_the_ct_does_not_have_are_an_addition():
    extra = 'lxc {\n  cgroup2 {\n    devices_allow = ["c 1:3 rw"]\n  }\n}\n'

    assert lxc_diff(extra, {"lxc": {}}) == [Change("lxc.cgroup2.devices_allow", OP_ADD, None, ["c 1:3 rw"])]
    assert diff(extra, {}, base=ALMA_BASE, existing=False)[-1] == Change(
        "lxc.cgroup2.devices_allow", OP_ADD, None, ["c 1:3 rw"]
    )


def test_no_rules_where_the_ct_has_none_is_no_change():
    extra = "lxc {\n  cgroup2 {\n    devices_allow = []\n  }\n}\n"

    assert lxc_diff(extra, {"lxc": {}}) == []
    assert lxc_diff(extra, {}) == []


def test_options_that_the_config_does_not_mention_are_left_alone():
    extra = 'lxc {\n  cgroup2 {\n    devices_deny = ["b *:* m"]\n  }\n}\n'

    assert lxc_diff(extra) == []
    assert lxc_diff("lxc {\n}\n") == []
    assert lxc_diff("") == []


# --- what a block leaves out is the default ---------------------------------------------


def complete(extra: str, current: dict):
    return complete_with_defaults(canon(extra, base=""), current)


def test_a_network_without_ip6_resets_it():
    current = {
        "networks": {
            "net0": {
                "name": "eth0",
                "bridge": "vmbr0",
                "ip6": "2001:db8::10/64",
                "gateway6": "2001:db8::2",
                "mtu": 1400,
                "firewall": True,
                "mac_address": "BC:24:11:00:00:01",
                "type": "veth",
            }
        }
    }

    wanted = complete('network "net0" {\n  name = "eth0"\n  bridge = "vmbr0"\n}\n', current)

    assert wanted["networks"]["net0"] == {
        "name": "eth0",
        "bridge": "vmbr0",
        "firewall": False,
        "mtu": None,
        "ip6": None,
        "gateway6": None,
    }  # the MAC address and the type are not reset
    assert [(c.path, c.op) for c in diff_config(wanted, current, existing=True)] == [
        ("network[net0].firewall", OP_CHANGE),
        ("network[net0].mtu", OP_REMOVE),
        ("network[net0].ip6", OP_REMOVE),
        ("network[net0].gateway6", OP_REMOVE),
    ]


def test_options_the_ct_has_at_their_default_are_not_touched():
    current = {"networks": {"net0": {"name": "eth0", "bridge": "vmbr0", "firewall": False}}}

    wanted = complete('network "net0" {\n  name = "eth0"\n  bridge = "vmbr0"\n}\n', current)

    assert wanted["networks"]["net0"] == {"name": "eth0", "bridge": "vmbr0"}


def test_what_the_file_does_not_mention_is_reset_or_removed():
    current = {
        "description": "x",
        "tags": ["a"],
        "start_on_boot": True,
        "cpu": {"cores": 4},
        "features": {"nesting": True},
        "memory": {"dedicated": 1024},
        "dns": {"domain": "a.example"},
        "rootfs": {"quota": True},
        "networks": {"net0": {"name": "eth0", "bridge": "vmbr0"}},
        "devices": {"/dev/fuse": {}},
        "mount_points": {"/srv": {"backup": True}},
        "firewall": {"options": {"enable": True}},
    }

    wanted = complete("", current)

    assert wanted["description"] == "" and wanted["tags"] == [] and wanted["start_on_boot"] is False
    assert wanted["cpu"] == {"cores": None}
    assert wanted["features"]["nesting"] is False
    assert wanted["memory"] == {"dedicated": 512}  # only what the CT has set is reset
    assert wanted["dns"] == {"domain": None}
    assert wanted["rootfs"] == {"quota": False}
    assert (wanted["networks"], wanted["devices"], wanted["mount_points"]) == ({}, {}, {})
    assert wanted["firewall"] == {"options": {"enable": False}}
    removed = {c.path for c in diff_config(wanted, current, existing=True) if c.op == OP_REMOVE}
    assert removed == {"network[net0]", "device[/dev/fuse]", "mount_point[/srv]", "dns.domain"} | {"cpu.cores"}


def test_blocks_reset_the_options_they_leave_out():
    current = {
        "features": {"nesting": True, "fuse": True, "mount": ["nfs"]},
        "cpu": {"cores": 4, "limit": 2, "units": 2048},
        "memory": {"dedicated": 1024, "swap": 128},
        "startup": {"order": 1, "up": 5},
        "dns": {"domain": "a.example", "servers": ["192.0.2.1"]},
    }
    extra = "features {\n  fuse = true\n}\ncpu {\n}\nmemory {\n}\nstartup {\n}\ndns {\n}\n"

    wanted = complete(extra, current)

    assert wanted["features"] == {"fuse": True, "nesting": False, "mount": []}
    assert wanted["cpu"] == {"cores": None, "limit": 0, "units": None}
    assert wanted["memory"] == {"dedicated": 512, "swap": 512}
    assert wanted["startup"] == {"order": None, "up": None}
    assert wanted["dns"] == {"domain": None, "servers": None}


def test_rootfs_mount_points_and_devices_reset_their_options():
    current = {
        "rootfs": {
            "storage": "ct",
            "size": "8G",
            "quota": True,
            "acl": True,
            "mount_options": ["noatime"],
            "replicate": False,
        },
        "mount_points": {"/srv": {"storage": "ct", "size": "1G", "backup": True, "keepattrs": True, "read_only": True}},
        "devices": {"/dev/fuse": {"deny_write": True, "gid": 100, "mode": "0660", "uid": 100}},
    }
    extra = (
        'rootfs {\n  storage = "ct"\n  size = "8G"\n}\n'
        'mount_point "/srv" {\n  storage = "ct"\n  size = "1G"\n}\n'
        'device "/dev/fuse" {\n}\n'
    )

    wanted = complete(extra, current)

    assert wanted["rootfs"] == {
        "storage": "ct",
        "size": "8G",
        "acl": None,
        "mount_options": None,
        "quota": False,
        "replicate": True,
    }
    assert wanted["mount_points"]["/srv"] == {
        "storage": "ct",
        "size": "1G",
        "read_only": False,
        "backup": False,
        "keepattrs": False,
    }
    assert wanted["devices"]["/dev/fuse"] == {"deny_write": False, "gid": None, "mode": None, "uid": None}


def test_an_item_that_is_not_on_the_ct_has_nothing_to_reset():
    current = {"networks": {"net0": {"name": "eth0", "bridge": "vmbr0", "ip": "dhcp"}}}

    wanted = complete('network "net1" {\n  name = "eth1"\n  bridge = "vmbr1"\n}\n', current)

    assert wanted["networks"] == {"net1": {"name": "eth1", "bridge": "vmbr1"}}


def test_a_firewall_block_resets_the_options_it_leaves_out():
    current = {
        "firewall": {"options": {"enable": True, "macfilter": False, "policy_in": "DROP", "log_level_in": "info"}}
    }

    wanted = complete("firewall {\n  radv = true\n}\n", current)

    assert wanted["firewall"]["options"] == {
        "radv": True,
        "enable": False,
        "macfilter": True,
        "log_level_in": "nolog",
        "policy_in": None,
    }


def test_a_firewall_block_without_options_gets_them_only_when_the_ct_has_some():
    assert complete("firewall {\n}\n", {"firewall": {"options": {"enable": True}}})["firewall"]["options"] == {
        "enable": False
    }
    assert "options" not in complete("firewall {\n}\n", {"firewall": {"options": {}}})["firewall"]


def test_an_lxc_block_resets_the_rules_it_leaves_out():
    current = {"lxc": {"cgroup2": {"devices_allow": ["a"], "devices_deny": ["b *:* m"]}}}

    wanted = complete('lxc {\n  cgroup2 {\n    devices_allow = ["c 1:3 rw"]\n  }\n}\n', current)

    assert wanted["lxc"]["cgroup2"] == {"devices_allow": ["c 1:3 rw"], "devices_deny": []}
    assert [c.op for c in diff_config(wanted, current, existing=True)] == [OP_CHANGE, OP_REMOVE]


def test_completing_does_not_change_its_input():
    desired = canon('network "net0" {\n  name = "eth0"\n  bridge = "vmbr0"\n}\n', base="")
    before = copy.deepcopy(desired)

    complete_with_defaults(desired, {"networks": {"net0": {"ip": "dhcp"}}})

    assert desired == before


def test_an_empty_lxc_controller_block_removes_its_rules():
    current = {"lxc": {"cgroup2": {"devices_allow": ["a"]}}}

    assert complete("lxc {\n  cgroup2 {\n  }\n}\n", current)["lxc"] == {"cgroup2": {"devices_allow": []}}


def test_a_raw_controller_the_ct_has_no_rules_for_has_nothing_to_reset():
    assert "lxc" not in complete("", {"lxc": {"cgroup2": {}}})


def test_boot_is_kept_in_the_configuration_but_never_compared():
    desired = canon("boot = true\n")

    assert desired["boot"] is True
    assert all(change.path != "boot" for change in diff_config(desired, alma_current(), existing=True))
    assert all(change.path != "boot" for change in diff_config(desired, {}, existing=False))


# --- the model's option tables agree with the validation schema ------------------------------
# A new option has to be known in both places; this turns drift into a failing test.


def test_every_scalar_option_is_either_compared_with_a_default_or_says_which_ct_is_meant():
    from proxmox import ct_model as model

    identity = {"hostname", "ostype"}  # never reset, no default: they name the CT and its system
    assert set(model.SCALAR_OPTIONS) | identity == set(model.SCALAR_KEYS)


def test_the_block_tables_know_exactly_the_options_of_each_block():
    from proxmox import ct_model as model
    from proxmox import ct_validation as validation
    from proxmox import firewall

    assert set(model.BLOCK_OPTIONS["features"]) == set(validation._FEATURES_KEYS)
    assert set(model.BLOCK_OPTIONS["cpu"]) == set(validation._CPU_KEYS)
    assert set(model.BLOCK_OPTIONS["memory"]) == set(validation._MEMORY_KEYS)
    assert set(model.BLOCK_OPTIONS["startup"]) == set(validation._STARTUP_KEYS)
    assert set(model.BLOCK_OPTIONS["dns"]) == set(validation._DNS_KEYS)
    volume = {"volume", "storage", "size"}  # where the disk is: never reset
    assert set(model.VOLUME_OPTIONS) | volume == set(validation._ROOTFS_KEYS)
    assert set(model.ITEM_OPTIONS["mount_point"]) | volume == set(validation._MOUNT_POINT_KEYS)
    assert set(model.ITEM_OPTIONS["device"]) == set(validation._DEVICE_KEYS)
    network = {"name", "bridge", "mac_address"}  # which interface it is: never reset
    assert set(model.ITEM_OPTIONS["network"]) | network == set(validation._NETWORK_KEYS)
    assert set(firewall.FIREWALL_OPTIONS) == set(firewall.FIREWALL_OPTION_KEYS)
    assert set(firewall.FIREWALL_OPTION_KEYS) <= set(firewall._FIREWALL_KEYS)


def test_the_reset_tables_are_derived_from_the_option_tables():
    from proxmox import ct_model as model
    from proxmox import firewall

    assert model._RESET_SCALARS["entrypoint"] is None  # removed, although Proxmox assumes /sbin/init
    assert model._SCALAR_DEFAULTS["entrypoint"] == "/sbin/init"
    assert "architecture" not in model._RESET_SCALARS and model._SCALAR_DEFAULTS["architecture"] == "amd64"
    assert "hookscript" not in model._SCALAR_DEFAULTS and model._RESET_SCALARS["hookscript"] is None
    assert model._RESET_MOUNT_POINT == {**model._RESET_VOLUME, "backup": False, "keepattrs": False}
    assert firewall._RESET_FIREWALL == {**firewall._FIREWALL_DEFAULTS, "policy_in": None, "policy_out": None}
    assert "type" not in model._RESET_NETWORK and model._ITEM_DEFAULTS["network"]["type"] == "veth"
