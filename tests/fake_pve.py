"""A fake Proxmox API for tests: ``api(path).get(**params)`` answered from a dict of responses.

Never touches the network. ``FakeApi.requests`` records every request so tests can assert that
planning only reads.
"""

import copy
from typing import Any

from proxmoxer import ResourceException

TEMPLATE = "local:vztmpl/almalinux-10-default_20250930_amd64.tar.xz"

# CT 100 "alma" exactly as the Proxmox API returns it for tests/ct/almalinux.hcl (plus the values
# Proxmox generates itself: MAC addresses, volume names, the digest).
ALMA_CONFIG: dict[str, Any] = {
    "arch": "amd64",
    "cores": 1,
    "description": "## Some AlmaLinux CT\n",
    "dev0": "/dev/net/tun",
    "digest": "cfg-digest-1",
    "features": "nesting=1",
    "hostname": "alma",
    "memory": 512,
    "mp0": "ct:subvol-100-disk-1,backup=1,mountoptions=discard;lazytime;noatime;nosuid,"
    "mp=/srv,size=1G",
    "net0": "name=eth0,bridge=vmbr0,firewall=1,gw6=2001:db8::2,hwaddr=BC:24:11:BB:F1:46,"
    "ip6=2001:db8::10/64,type=veth",
    "net1": "name=eth1,bridge=vmbr1,firewall=1,hwaddr=BC:24:11:24:75:8D,ip=dhcp,ip6=dhcp,"
    "type=veth",
    "onboot": 1,
    "ostype": "centos",
    "rootfs": "ct:subvol-100-disk-0,mountoptions=discard;lazytime;noatime;nosuid,size=8G",
    "searchdomain": "infra.example.com",
    "swap": 128,
    "unprivileged": 1,
}

ALMA_RULES: list[dict[str, Any]] = [
    {"pos": 0, "type": "in", "action": "ACCEPT", "iface": "net1", "ipversion": 6,
     "proto": "ipv6-icmp", "log": "nolog", "enable": 1, "digest": "r"},
    {"pos": 1, "type": "in", "action": "ACCEPT", "iface": "net1", "macro": "DNS",
     "log": "nolog", "enable": 1, "digest": "r"},
    {"pos": 2, "type": "in", "action": "ACCEPT", "iface": "net0", "ipversion": "6",
     "proto": "udp", "dest": "2001:db8::10/128", "dport": "51820", "log": "nolog",
     "enable": 1, "digest": "r"},
    {"pos": 3, "type": "group", "action": "http", "iface": "net1", "enable": 1, "digest": "r"},
    {"pos": 4, "type": "in", "action": "ACCEPT", "iface": "net1", "macro": "DNS",
     "log": "nolog", "enable": 1, "digest": "r"},
    {"pos": 5, "type": "in", "action": "ACCEPT", "iface": "net1", "macro": "DHCPv6",
     "log": "nolog", "enable": 1, "digest": "r"},
]


class FakeResource:
    def __init__(self, api: "FakeApi", path: str) -> None:
        self._api = api
        self._path = path

    def get(self, **params: Any) -> Any:
        return self._api.request("GET", self._path, params)

    def post(self, **params: Any) -> Any:
        return self._api.request("POST", self._path, params)

    def put(self, **params: Any) -> Any:
        return self._api.request("PUT", self._path, params)

    def delete(self, **params: Any) -> Any:
        return self._api.request("DELETE", self._path, params)


class FakeApi:
    """Answers requests from ``responses`` (value, exception or callable(**params)).

    GET responses are keyed by path; writes by ``"<METHOD> <path>"`` and succeed with ``None``
    unless a response is given. ``on_write(method, path, params)`` runs after every write, so a
    test can change what later reads return.
    """

    def __init__(self, responses: dict[str, Any], *, on_write: Any = None) -> None:
        self.responses = responses
        self.on_write = on_write
        self.requests: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(self, path: str) -> FakeResource:
        return FakeResource(self, path)

    @property
    def writes(self) -> list[tuple[str, str, dict[str, Any]]]:
        return [request for request in self.requests if request[0] != "GET"]

    def request(self, method: str, path: str, params: dict[str, Any]) -> Any:
        self.requests.append((method, path, params))
        key = path if method == "GET" else f"{method} {path}"
        if method == "GET" and key not in self.responses:
            raise ResourceException(404, "Not Found", f"no such path: {path}")
        value = self.responses.get(key)
        if callable(value):
            value = value(**params)
        if isinstance(value, Exception):
            raise value
        if method != "GET" and self.on_write is not None:
            self.on_write(method, path, params)
        return copy.deepcopy(value)


def forbidden(path: str = "") -> ResourceException:
    return ResourceException(403, "Forbidden", f"Permission check failed {path}".strip())


def node_responses(*, node: str = "pve") -> dict[str, Any]:
    """A node with the template, storages, bridges and security group the almalinux CT needs."""

    def storage_content(content: str | None = None, **_: Any) -> list[dict[str, str]]:
        if content == "vztmpl":
            return [{"volid": TEMPLATE, "content": "vztmpl"}]
        return []

    return {
        "nodes": [{"node": node}],
        "cluster/resources": [],
        f"nodes/{node}/storage": [
            {"storage": "local", "content": "iso,vztmpl,backup,snippets", "enabled": 1},
            {"storage": "ct", "content": "rootdir,images", "enabled": 1},
        ],
        f"nodes/{node}/storage/local/content": storage_content,
        f"nodes/{node}/storage/ct/content": [
            {"volid": "ct:subvol-100-disk-0"},
            {"volid": "ct:subvol-100-disk-1"},
        ],
        f"nodes/{node}/network": [
            {"iface": "vmbr0", "type": "bridge"},
            {"iface": "vmbr1", "type": "bridge"},
            {"iface": "eth0", "type": "eth"},
        ],
        "pools": [{"poolid": "prod"}],
        "cluster/firewall/groups": [{"group": "http"}],
        "cluster/firewall/aliases": [],
        "cluster/firewall/ipset": [],
        "cluster/sdn/vnets": [],
    }


def alma_responses(*, node: str = "pve", vmid: int = 100) -> dict[str, Any]:
    """A node on which CT ``vmid`` "alma" exists and matches tests/ct/almalinux.hcl."""
    responses = node_responses(node=node)
    base = f"nodes/{node}/lxc/{vmid}"
    responses["cluster/resources"] = [
        {"type": "lxc", "vmid": vmid, "name": "alma", "node": node, "status": "running"}
    ]
    responses[f"{base}/config"] = copy.deepcopy(ALMA_CONFIG)
    responses[f"{base}/firewall/options"] = {"enable": 1, "radv": 0, "digest": "fw-digest-1"}
    responses[f"{base}/firewall/rules"] = copy.deepcopy(ALMA_RULES)
    responses[f"{base}/firewall/aliases"] = []
    responses[f"{base}/firewall/ipset"] = []
    return responses
