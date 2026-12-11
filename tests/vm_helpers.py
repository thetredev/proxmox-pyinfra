"""Helpers to turn VM HCL snippets into parsed and canonical configs inside a test's temp dir."""

from pathlib import Path
from typing import Any

from proxmox import firewall as firewall_rules
from proxmox import vm_validation as validation
from proxmox.vm import load_vm_config
from proxmox.vm_model import canonicalize
from samples import FULL_VM

__all__ = ["FULL_VM", "MINIMAL", "assert_uses_every_vm_option", "canon", "parse"]  # FULL_VM: tests/vm/snippet.hcl

MINIMAL = 'name = "app"\n\ndisk "scsi0" {\n  storage = "vmdata"\n  size    = "8G"\n}\n\n'


def parse(text: str) -> dict[str, Any]:
    """Parse and validate VM HCL (relative to the current directory, which tests make temporary)."""
    path = Path("vm.hcl")
    path.write_text(text, encoding="utf-8")
    return load_vm_config(path)


def canon(extra: str = "", *, base: str = MINIMAL) -> dict[str, Any]:
    """The canonical form of the minimal VM plus the given extra HCL."""
    return canonicalize(parse(base + extra))


def _union(bodies: Any) -> set[str]:
    return set().union(*(set(body) for body in bodies))


def assert_uses_every_vm_option(data: dict[str, Any]) -> None:
    """Assert that ``data`` (a parsed VM config) uses every option the VM schema knows."""
    assert set(data) == set(validation._TOP_LEVEL_KEYS)
    for name, keys in {
        "cpu": validation._CPU_KEYS,
        "memory": validation._MEMORY_KEYS,
        "startup": validation._STARTUP_KEYS,
        "agent": validation._AGENT_KEYS,
        "firewall": firewall_rules._FIREWALL_KEYS,
    }.items():
        assert set(data[name][0]) == set(keys), name

    # volume replaces storage, so a block uses one of them
    for name, keys in (("efi_disk", validation._EFI_DISK_KEYS), ("tpm", validation._TPM_KEYS)):
        body = set(data[name][0])
        assert body | {"volume"} == set(keys) or body | {"storage"} == set(keys), name
    assert _union(body for item in data["disk"] for body in item.values()) == set(validation._DISK_KEYS)
    assert _union(body for item in data["network"] for body in item.values()) == set(validation._NETWORK_KEYS)

    firewall = data["firewall"][0]
    assert _union(firewall["rule"]) == set(firewall_rules._RULE_KEYS)
    assert _union(body for item in firewall["alias"] for body in item.values()) == set(firewall_rules._ALIAS_KEYS)
    ipsets = [body for item in firewall["ipset"] for body in item.values()]
    assert _union(ipsets) == set(firewall_rules._IPSET_KEYS)
    assert _union(entry for ipset in ipsets for entry in ipset["entry"]) == set(firewall_rules._IPSET_ENTRY_KEYS)
