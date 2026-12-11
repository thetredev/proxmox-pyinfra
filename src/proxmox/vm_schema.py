"""The VM options, in one place: their HCL names, API names, kinds, defaults and reset values.

The counterpart of ``schema`` (the CT options), built from the same ``Option`` primitives and read the same
way by ``vm_validation`` (the allowed keys), ``vm_model`` (defaults, resets, reboot flags, reading the API)
and ``vm_params`` (API names). The firewall is the CT's: ``schema.FIREWALL`` is used for both kinds.

An option with ``api=None`` has no API option of its own that ``model_common.read_options`` can read: its
reading and writing are code (``boot_order``, the ``type`` of ``cpu``, the ``agent`` property string).
"""

import re

from proxmox.schema import (
    FIREWALL,
    MISSING,
    NEVER,
    Kind,
    Option,
    block,
    by_name,
    create,
    flag,
    items,
    kept,
    names,
    removed,
)

__all__ = [
    "AGENT",
    "BLOCKS",
    "CPU",
    "DISK",
    "DISK_BUSES",
    "EFI_DISK",
    "MEMORY",
    "MISSING",
    "NETWORK",
    "NETWORK_MODELS",
    "STARTUP",
    "TOP_LEVEL",
    "TPM",
    "by_name",
    "names",
]

# The buses a disk can sit on and how many slots each has (``scsi0`` .. ``scsi30``).
DISK_BUSES: dict[str, int] = {"scsi": 31, "virtio": 16, "sata": 6, "ide": 4}
DISK_LABEL = re.compile(r"(scsi|virtio|sata|ide)(0|[1-9][0-9]*)")
NETWORK_MODELS = (
    "e1000",
    "e1000-82540em",
    "e1000-82544gc",
    "e1000-82545em",
    "e1000e",
    "i82551",
    "i82557b",
    "i82559er",
    "ne2k_isa",
    "ne2k_pci",
    "pcnet",
    "rtl8139",
    "virtio",
    "vmxnet3",
)

TOP_LEVEL: tuple[Option, ...] = (
    # identity and placement
    Option("name", Kind.TEXT, "name", reset=NEVER),
    create("vmid", Kind.INT, "vmid"),
    create("node", Kind.TEXT, None),
    create("pool", Kind.TEXT, "pool"),
    Option("description", Kind.TEXT, "description", ""),
    Option("tags", Kind.LIST, "tags", []),
    # after applying
    Option("boot", Kind.BOOL, reset=NEVER, tool=True),
    # general behaviour
    flag("start_on_boot", api="onboot"),
    flag("protection"),
    Option("ostype", Kind.TEXT, "ostype", "other", reboot=True),
    # hardware
    Option("machine", Kind.TEXT, "machine", reset=None, reboot=True),
    Option("bios", Kind.TEXT, "bios", "seabios", reboot=True),
    Option("scsi_controller", Kind.TEXT, "scsihw", "lsi", reboot=True),  # the API's default, not the web UI's
    Option("boot_order", Kind.LIST, None, reset=NEVER, reboot=True),  # `boot: order=scsi0;net0`; the order matters
    Option("vga", Kind.TEXT, "vga", "std", reboot=True),
    Option("kvm", Kind.BOOL, "kvm", True, reboot=True),
    Option("hotplug", Kind.LIST, "hotplug", ["disk", "network", "usb"], reboot=True),
    Option("tablet", Kind.BOOL, "tablet", True, reboot=True),
    Option("acpi", Kind.BOOL, "acpi", True, reboot=True),
    # blocks
    block("cpu", reboot=True),
    block("memory", reboot=True),
    block("startup", api="startup"),
    block("agent", reboot=True),
    block("efi_disk"),
    block("tpm"),
    items("disk"),
    items("network"),
    Option("firewall", Kind.SECTION, reset=NEVER),
)

CPU: tuple[Option, ...] = (
    Option("cores", Kind.INT, "cores", 1),
    Option("sockets", Kind.INT, "sockets", 1),
    Option("type", Kind.TEXT, None, "kvm64"),  # the model: the first part of the `cpu` property string
    Option("limit", Kind.NUMBER, "cpulimit", 0),
    removed("units", Kind.INT, "cpuunits"),
    removed("affinity", Kind.TEXT),
    flag("numa"),
)
MEMORY: tuple[Option, ...] = (
    Option("dedicated", Kind.INT, "memory", 512),
    removed("minimum", Kind.INT, "balloon"),
    Option("shares", Kind.INT, "shares", 1000),
)
STARTUP: tuple[Option, ...] = tuple(removed(name, Kind.INT) for name in ("order", "up", "down"))
# `agent: 1,fstrim_cloned_disks=1,...`: the API names are the keys of the property string.
AGENT: tuple[Option, ...] = (
    flag("enabled", api="enabled"),
    flag("fstrim_cloned_disks", api="fstrim_cloned_disks"),
    flag("freeze_fs_on_backup", True, api="freeze-fs-on-backup"),
    Option("type", Kind.TEXT, "type", "virtio"),
)
# efidisk0 / tpmstate0: the disk is made once; what is in it cannot change afterwards.
EFI_DISK: tuple[Option, ...] = (
    kept("volume", Kind.TEXT),
    kept("storage", Kind.TEXT),
    Option("type", Kind.TEXT, "efitype", "2m", NEVER),
    Option("pre_enrolled_keys", Kind.BOOL, "pre-enrolled-keys", False, NEVER),
)
TPM: tuple[Option, ...] = (
    kept("volume", Kind.TEXT),
    kept("storage", Kind.TEXT),
    Option("version", Kind.TEXT, "version", "v1.2", NEVER),
)
DISK: tuple[Option, ...] = (
    kept("volume", Kind.TEXT),  # where the disk is: never reset
    kept("storage", Kind.TEXT),
    kept("size", Kind.TEXT),
    Option("import_from", Kind.TEXT, "import-from", reset=NEVER, create_only=True),
    removed("cache", Kind.TEXT),
    flag("discard"),
    flag("iothread"),
    flag("ssd"),
    flag("backup", True),
    flag("replicate", True),
    flag("read_only", api="ro"),
)
NETWORK: tuple[Option, ...] = (
    Option("model", Kind.TEXT, None, "virtio", NEVER),  # the key of the property string: `virtio=MAC,...`
    kept("bridge", Kind.TEXT, "bridge"),
    kept("mac_address", Kind.TEXT),
    flag("firewall"),
    removed("vlan_tag", Kind.INT, "tag"),
    removed("trunks", Kind.LIST),
    removed("rate_limit", Kind.NUMBER, "rate"),
    removed("mtu", Kind.INT),
    removed("queues", Kind.INT),
    flag("link_down"),
)

# The options of each block, by the block's name.
BLOCKS = {
    "cpu": CPU,
    "memory": MEMORY,
    "startup": STARTUP,
    "agent": AGENT,
    "efi_disk": EFI_DISK,
    "tpm": TPM,
    "disk": DISK,
    "network": NETWORK,
    "firewall": FIREWALL,
}
