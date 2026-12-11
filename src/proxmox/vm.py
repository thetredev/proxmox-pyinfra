"""Loading of virtual machine (VM) definitions written in HCL2.

The counterpart of ``ct``: files are parsed, ``includes`` are merged and the result is validated by
``vm_validation``. Only the blocks differ (how they merge, ``_BLOCKS``); the loading is ``ct``'s.
"""

from pathlib import Path
from typing import Any

from proxmox.ct import _BLOCKS as _CT_BLOCKS
from proxmox.ct import load_config_with_digest
from proxmox.vm_validation import validate_vm_config

# How the blocks of a VM definition merge, see ``ct._BLOCKS``. The firewall's blocks are the CT's.
_BLOCKS: dict[str, tuple[str, dict[str, Any]]] = {
    "cpu": ("single", {}),
    "memory": ("single", {}),
    "startup": ("single", {}),
    "agent": ("single", {}),
    "efi_disk": ("single", {}),
    "tpm": ("single", {}),
    "disk": ("labelled", {}),
    "network": ("labelled", {}),
    "firewall": _CT_BLOCKS["firewall"],
}


def load_vm_config_with_digest(path: Path) -> tuple[dict[str, Any], str]:
    """Parse and validate an HCL2 VM definition: its configuration and the digest of every file that went into it.

    Raises:
        ConfigError: if a file cannot be read, is not valid HCL2, includes itself, or the merged config is invalid.
    """
    return load_config_with_digest(path, validate_vm_config, _BLOCKS)


def load_vm_config(path: Path) -> dict[str, Any]:
    """``load_vm_config_with_digest`` without the digest."""
    return load_vm_config_with_digest(path)[0]
