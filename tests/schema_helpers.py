"""Helpers for tests that check a parsed config against the whole CT option schema."""

from typing import Any

from proxmox import ct_validation as validation
from proxmox import firewall as firewall_rules


def _union(bodies: Any) -> set[str]:
    return set().union(*(set(body) for body in bodies))


def assert_uses_every_schema_option(data: dict[str, Any]) -> None:
    """Assert that ``data`` (a parsed CT config) uses every option the schema knows.

    Fails when an option is added to ``ct_validation`` but a config that is meant to be
    exhaustive does not use it yet.
    """
    # password, password_env and password_file are three ways to give one value: one is used
    assert set(data) | set(validation.PASSWORD_KEYS) == set(validation._TOP_LEVEL_KEYS)
    assert len(set(data) & set(validation.PASSWORD_KEYS)) == 1

    single_blocks = {
        "features": validation._FEATURES_KEYS,
        "cpu": validation._CPU_KEYS,
        "memory": validation._MEMORY_KEYS,
        "startup": validation._STARTUP_KEYS,
        "dns": validation._DNS_KEYS,
        "firewall": firewall_rules._FIREWALL_KEYS,
    }
    for name, keys in single_blocks.items():
        assert set(data[name][0]) == set(keys), name

    # volume replaces storage, so the two never appear together; volume is used by a mount point
    assert set(data["rootfs"][0]) | {"volume"} == set(validation._ROOTFS_KEYS)
    mount_points = _union(body for item in data["mount_point"] for body in item.values())
    assert mount_points == set(validation._MOUNT_POINT_KEYS)
    assert _union(body for item in data["device"] for body in item.values()) == set(validation._DEVICE_KEYS)
    assert _union(body for item in data["network"] for body in item.values()) == set(validation._NETWORK_KEYS)

    (bootstrap,) = data["bootstrap"]
    assert set(bootstrap) == set(validation._BOOTSTRAP_KEYS)
    assert set(bootstrap["internet"][0]) == set(validation._INTERNET_KEYS)

    (lxc,) = data["lxc"]
    assert set(lxc) == set(validation._LXC_KEYS)
    assert set(lxc["cgroup2"][0]) == set(validation._CGROUP2_KEYS)

    firewall = data["firewall"][0]
    assert _union(firewall["rule"]) == set(firewall_rules._RULE_KEYS)
    assert _union(body for item in firewall["alias"] for body in item.values()) == set(firewall_rules._ALIAS_KEYS)
    ipsets = [body for item in firewall["ipset"] for body in item.values()]
    assert _union(ipsets) == set(firewall_rules._IPSET_KEYS)
    assert _union(entry for ipset in ipsets for entry in ipset["entry"]) == set(firewall_rules._IPSET_ENTRY_KEYS)
