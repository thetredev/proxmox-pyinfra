"""Reading the current state of containers through the Proxmox API (read-only)."""

from dataclasses import dataclass
from typing import Any

from proxmox.ct_model import Slots, config_from_api, firewall_from_api


@dataclass(frozen=True, slots=True)
class Guest:
    """A container or virtual machine, as listed in the cluster resources."""

    vmid: int
    name: str | None
    node: str
    kind: str  # "lxc" or "qemu"
    status: str | None


@dataclass(slots=True)
class CurrentCt:
    """A live container in canonical form."""

    guest: Guest
    canonical: dict[str, Any]
    slots: Slots
    api_digest: str | None  # Proxmox's digest of the CT config


class PveReader:
    """Read-only access to the Proxmox API (``GET`` requests only).

    ``api`` is a proxmoxer ``ProxmoxAPI`` (or anything with the same ``api(path).get(**params)``).
    """

    def __init__(self, api: Any) -> None:
        self._api = api

    def get(self, path: str, **params: Any) -> Any:
        return self._api(path).get(**params)

    def nodes(self) -> list[str]:
        return [item["node"] for item in self.get("nodes") or []]

    def guests(self) -> list[Guest]:
        """All containers and virtual machines of the cluster."""
        return [
            Guest(
                vmid=int(item["vmid"]),
                name=item.get("name"),
                node=item["node"],
                kind=item["type"],
                status=item.get("status"),
            )
            for item in self.get("cluster/resources", type="vm") or []
            if item.get("type") in ("lxc", "qemu")
        ]

    def read_ct(self, guest: Guest, *, with_firewall: bool) -> CurrentCt:
        """The config of a container and, if asked, its firewall, in canonical form."""
        base = f"nodes/{guest.node}/lxc/{guest.vmid}"
        config = self.get(f"{base}/config")
        canonical, slots = config_from_api(config)
        if with_firewall:
            canonical["firewall"] = self._read_firewall(f"{base}/firewall")
        return CurrentCt(guest, canonical, slots, config.get("digest"))

    def _read_firewall(self, base: str) -> dict[str, Any]:
        ipsets = {}
        for entry in self.get(f"{base}/ipset") or []:
            ipsets[entry["name"]] = (entry, self.get(f"{base}/ipset/{entry['name']}") or [])
        return firewall_from_api(
            self.get(f"{base}/options") or {},
            self.get(f"{base}/rules") or [],
            self.get(f"{base}/aliases") or [],
            ipsets,
        )
