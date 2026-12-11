"""Sanity checks for a parsed VM definition (the dict returned by ``vm.load_vm_config``).

The counterpart of ``ct_validation``: the options of a QEMU virtual machine as ``vm_schema`` lists them
(identity, hardware, disks, network cards, the firewall). The value rules come from the Proxmox VE API
schema and ``qemu-server``. Unknown options are rejected so that typos do not pass silently: what this
tool does not manage yet (cloud-init, ``clone``, serial ports, ``bootstrap``, PCI and USB passthrough, ...)
is rejected too, and a VM's own state (``lock``, ``unusedN``, snapshots, ``digest``) is not part of the schema.
The checks that are not about VMs are in ``validation_common``, the firewall's in ``firewall``.
"""

import re
from collections.abc import Mapping
from typing import Any

from proxmox import vm_schema as schema
from proxmox.config import ConfigError
from proxmox.firewall import validate_firewall
from proxmox.schema import Kind
from proxmox.validation_common import (
    DOMAIN_LABEL,
    MAX_VMID,
    MIN_VMID,
    VOLUME_ID,
    check_choice,
    check_description,
    check_flags,
    check_int,
    check_interface_name,
    check_keys,
    check_mac_address,
    check_network_limits,
    check_number,
    check_pattern,
    check_size,
    check_storage_id,
    check_str_list,
    check_tags,
    labeled_blocks,
    require,
    single_block,
    validate_hostname,
)

OSTYPES = frozenset(
    {"other", "wxp", "w2k", "w2k3", "w2k8", "wvista", "win7", "win8", "win10", "win11", "l24", "l26", "solaris"}
)
BIOS = frozenset({"seabios", "ovmf"})
SCSI_CONTROLLERS = frozenset(
    {"lsi", "lsi53c810", "virtio-scsi-pci", "virtio-scsi-single", "megasas", "pvscsi"},
)
HOTPLUG = frozenset({"disk", "network", "usb", "memory", "cpu"})
AGENT_TYPES = frozenset({"virtio", "isa"})
EFI_TYPES = frozenset({"2m", "4m"})
TPM_VERSIONS = frozenset({"v1.2", "v2.0"})
CACHE_MODES = frozenset({"none", "writethrough", "writeback", "unsafe", "directsync"})

_TOP_LEVEL_KEYS = schema.names(schema.TOP_LEVEL)
_BOOLEAN_OPTIONS = schema.names(option for option in schema.TOP_LEVEL if option.kind is schema.Kind.BOOL)
_CPU_KEYS = schema.names(schema.CPU)
_MEMORY_KEYS = schema.names(schema.MEMORY)
_STARTUP_KEYS = schema.names(schema.STARTUP)
_AGENT_KEYS = schema.names(schema.AGENT)
_AGENT_FLAGS = schema.names(option for option in schema.AGENT if option.kind is Kind.BOOL)
_EFI_DISK_KEYS = schema.names(schema.EFI_DISK)
_TPM_KEYS = schema.names(schema.TPM)
_DISK_KEYS = schema.names(schema.DISK)
_DISK_FLAGS = schema.names(option for option in schema.DISK if option.kind is Kind.BOOL)
_NETWORK_KEYS = schema.names(schema.NETWORK)
_NETWORK_FLAGS = schema.names(option for option in schema.NETWORK if option.kind is Kind.BOOL)

_POOL_ID = re.compile(r"[A-Za-z0-9._-]+")
_MACHINE = re.compile(r"[a-z0-9][a-z0-9.+-]*")
_VGA = re.compile(r"[a-z0-9-]+(?:,[a-z]+=[A-Za-z0-9._-]+)*")
_BOOT_DEVICE = re.compile(r"(?:scsi|virtio|sata|ide|net|usb|hostpci)[0-9]+")
_CPU_TYPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_AFFINITY = re.compile(r"[0-9]+(?:-[0-9]+)?(?:,[0-9]+(?:-[0-9]+)?)*")
_NETWORK_LABEL = re.compile(r"net(0|[1-9][0-9]*)")
_MIN_MEMORY = 16  # MiB
_MAX_NETWORKS = 32  # net0 .. net31


def validate_vm_config(data: Mapping[str, Any]) -> None:
    """Validate a parsed VM definition.

    Raises:
        ConfigError: describing the first problem found.
    """
    check_keys("config", data, _TOP_LEVEL_KEYS)
    _validate_scalars(data)
    _validate_creation_options(data)
    _validate_cpu(data)
    _validate_memory(data)
    _validate_startup(data)
    _validate_agent(data)
    _validate_efi_disk(data)
    _validate_tpm(data)
    _validate_disks(data)
    networks = _validate_networks(data)
    validate_firewall(data, networks)


# --- top-level options -----------------------------------------------------------------


def _validate_scalars(data: Mapping[str, Any]) -> None:
    if "name" in data:
        validate_hostname(data["name"], "name")
    check_flags("config", data, _BOOLEAN_OPTIONS)
    if "description" in data:
        check_description("config", data["description"])
    if "tags" in data:
        check_tags("config", data["tags"])
    if "ostype" in data:
        check_choice("config", "ostype", data["ostype"], OSTYPES)
    if "machine" in data:
        check_pattern("config", "machine", data["machine"], _MACHINE, "a machine type like q35 or pc-q35-9.0")
    if "bios" in data:
        check_choice("config", "bios", data["bios"], BIOS)
    if "scsi_controller" in data:
        check_choice("config", "scsi_controller", data["scsi_controller"], SCSI_CONTROLLERS)
    if "boot_order" in data:
        for device in check_str_list("config", "boot_order", data["boot_order"]):
            check_pattern("config", "boot_order entry", device, _BOOT_DEVICE, "a device like scsi0 or net0")
    if "vga" in data:
        check_pattern("config", "vga", data["vga"], _VGA, "a display like std, qxl or serial0")
    if "hotplug" in data:
        for item in check_str_list("config", "hotplug", data["hotplug"]):
            check_choice("config", "hotplug entry", item, HOTPLUG)


def _validate_creation_options(data: Mapping[str, Any]) -> None:
    """Options used when the VM is created (and for placement)."""
    if "vmid" in data:
        check_int("config", "vmid", data["vmid"], minimum=MIN_VMID, maximum=MAX_VMID)
    if "node" in data:
        check_pattern("config", "node", data["node"], DOMAIN_LABEL, "a node name (letters, digits, '-')")
    if "pool" in data:
        check_pattern("config", "pool", data["pool"], _POOL_ID, "a pool ID (letters, digits, '.', '_', '-')")


# --- blocks ----------------------------------------------------------------------------


def _validate_cpu(data: Mapping[str, Any]) -> None:
    block = single_block(data, "cpu", _CPU_KEYS)
    if not block:
        return
    if "cores" in block:
        check_int("cpu", "cores", block["cores"], minimum=1, maximum=8192)
    if "sockets" in block:
        check_int("cpu", "sockets", block["sockets"], minimum=1, maximum=4)
    if "type" in block:
        check_pattern("cpu", "type", block["type"], _CPU_TYPE, "a CPU model like host or x86-64-v2-AES")
    if "limit" in block:
        check_number("cpu", "limit", block["limit"], minimum=0, maximum=128)
    if "units" in block:
        check_int("cpu", "units", block["units"], minimum=1, maximum=10000)
    if "affinity" in block:
        check_pattern("cpu", "affinity", block["affinity"], _AFFINITY, "host CPUs like 0-3,8")
    check_flags("cpu", block, ("numa",))


def _validate_memory(data: Mapping[str, Any]) -> None:
    block = single_block(data, "memory", _MEMORY_KEYS)
    if not block:
        return
    if "dedicated" in block:
        check_int("memory", "dedicated", block["dedicated"], minimum=_MIN_MEMORY)
    if "minimum" in block:
        check_int("memory", "minimum", block["minimum"], minimum=0)
    if "shares" in block:
        check_int("memory", "shares", block["shares"], minimum=0, maximum=50000)


def _validate_startup(data: Mapping[str, Any]) -> None:
    block = single_block(data, "startup", _STARTUP_KEYS)
    for key in _STARTUP_KEYS:
        if block and key in block:
            check_int("startup", key, block[key], minimum=0)


def _validate_agent(data: Mapping[str, Any]) -> None:
    block = single_block(data, "agent", _AGENT_KEYS)
    if not block:
        return
    check_flags("agent", block, _AGENT_FLAGS)
    if "type" in block:
        check_choice("agent", "type", block["type"], AGENT_TYPES)


def _validate_special_disk(name: str, block: Mapping[str, Any]) -> None:
    """The storage (or the existing volume) of an ``efi_disk`` or ``tpm``."""
    if "volume" in block and "storage" in block:
        raise ConfigError(f"{name}: volume cannot be combined with storage; use one of them")
    if "volume" in block:
        check_pattern(name, "volume", block["volume"], VOLUME_ID, "a volume ID like local-lvm:vm-100-disk-1")
    if "storage" in block:
        check_storage_id(name, block["storage"])


def _validate_efi_disk(data: Mapping[str, Any]) -> None:
    block = single_block(data, "efi_disk", _EFI_DISK_KEYS)
    if block is None:
        return
    _validate_special_disk("efi_disk", block)
    if "type" in block:
        check_choice("efi_disk", "type", block["type"], EFI_TYPES)
    check_flags("efi_disk", block, ("pre_enrolled_keys",))


def _validate_tpm(data: Mapping[str, Any]) -> None:
    block = single_block(data, "tpm", _TPM_KEYS)
    if block is None:
        return
    _validate_special_disk("tpm", block)
    if "version" in block:
        check_choice("tpm", "version", block["version"], TPM_VERSIONS)


def _validate_disks(data: Mapping[str, Any]) -> None:
    for label, block in labeled_blocks(data, "disk").items():
        where = f'disk "{label}"'
        match = schema.DISK_LABEL.fullmatch(label)
        if not match or int(match.group(2)) >= schema.DISK_BUSES[match.group(1)]:
            buses = ", ".join(f"{bus}0 to {bus}{count - 1}" for bus, count in schema.DISK_BUSES.items())
            raise ConfigError(f"disk: label must be a slot ({buses}), got {label!r}")
        check_keys(where, block, _DISK_KEYS)
        _validate_disk_source(where, block)
        if "size" in block:
            check_size(where, block["size"])
        check_flags(where, block, _DISK_FLAGS)
        if "cache" in block:
            check_choice(where, "cache", block["cache"], CACHE_MODES)


def _validate_disk_source(where: str, disk: Mapping[str, Any]) -> None:
    """Where the disk comes from: an existing ``volume``, or ``storage`` (a new volume, maybe ``import_from``)."""
    if "volume" in disk:
        if "storage" in disk or "import_from" in disk:
            raise ConfigError(
                f"{where}: volume uses an existing disk and cannot be combined with storage or import_from"
            )
        check_pattern(where, "volume", disk["volume"], VOLUME_ID, "a volume ID like local-lvm:vm-100-disk-0")
    if "storage" in disk:
        check_storage_id(where, disk["storage"])
    if "import_from" in disk:
        if "storage" not in disk:
            raise ConfigError(f"{where}: import_from needs the storage the imported disk is put on")
        check_pattern(
            where, "import_from", disk["import_from"], VOLUME_ID, "a volume ID like local:import/debian-13.qcow2"
        )


def _validate_networks(data: Mapping[str, Any]) -> frozenset[str]:
    """Validate all network blocks and return their labels."""
    seen_macs: dict[str, str] = {}
    networks = labeled_blocks(data, "network")
    for label, block in networks.items():
        where = f'network "{label}"'
        match = _NETWORK_LABEL.fullmatch(label)
        if not match or int(match.group(1)) >= _MAX_NETWORKS:
            raise ConfigError(f"network: label must be net0 to net{_MAX_NETWORKS - 1}, got {label!r}")
        check_keys(where, block, _NETWORK_KEYS)
        require(where, block, "bridge")
        check_interface_name(where, "bridge", block["bridge"], "a bridge name like vmbr0")
        check_flags(where, block, _NETWORK_FLAGS)
        if "model" in block:
            check_choice(where, "model", block["model"], schema.NETWORK_MODELS)
        if block.get("mac_address") is not None:
            mac = check_mac_address(where, block["mac_address"]).lower()
            if mac in seen_macs:
                raise ConfigError(
                    f'{where}: mac_address {block["mac_address"]!r} is already used by network "{seen_macs[mac]}"'
                )
            seen_macs[mac] = label
        check_network_limits(where, block)
        if "queues" in block:
            check_int(where, "queues", block["queues"], minimum=1, maximum=64)
    return frozenset(networks)
