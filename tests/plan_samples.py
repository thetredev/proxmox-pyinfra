"""Plans built against the fake Proxmox API, shared by the plan tests."""

import copy
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from fake_pve import ALMA_RULES, FakeApi, FakeShell, alma_responses, alma_shell, node_responses
from proxmox.ct import load_ct_config
from proxmox.ct_state import Guest, PveReader
from proxmox.plan import build_plan
from proxmox.plan_model import Plan
from proxmox.selection import Selection
from samples import ALMALINUX_SAMPLE

NOW = datetime(2026, 12, 6, 12, 30, 45, tzinfo=UTC)


def alma_config() -> dict[str, Any]:
    """The parsed tests/ct/almalinux.hcl."""
    return load_ct_config(ALMALINUX_SAMPLE)


def build(
    responses: Mapping[str, Any],
    config: Mapping[str, Any] | None = None,
    *,
    confirm: Callable[[Guest], bool] | None = None,
    shell: FakeShell | None = None,
    destroy: bool = False,
    select: Selection | None = None,
) -> tuple[Plan, FakeApi]:
    """Plan ``config`` (default: the almalinux sample) against a fake node (and its SSH shell)."""
    api = FakeApi(dict(responses))
    plan = build_plan(
        alma_config() if config is None else config,
        PveReader(api, alma_shell() if shell is None else shell),
        config_path="tests/ct/almalinux.hcl",
        config_sha256="sha256-of-the-file",
        confirm=confirm or (lambda guest: True),
        now=NOW,
        destroy_volumes=destroy,
        select=select,
    )
    return plan, api


def drifted_responses() -> dict[str, Any]:
    """CT 100 differs from the sample in many ways: scalars, disks, networks and firewall."""
    responses = alma_responses()
    config = responses["nodes/pve/lxc/100/config"]
    config["memory"] = 256
    config["swap"] = 512
    del config["net1"]
    config["net2"] = "name=eth2,bridge=vmbr0,hwaddr=BC:24:11:00:00:09,type=veth"
    config["mp0"] = config["mp0"].replace("size=1G", "size=512M")
    config["mp1"] = "ct:subvol-100-disk-2,mp=/data,size=2G"
    config["searchdomain"] = "old.example.com"
    responses["nodes/pve/lxc/100/firewall/options"] = {"enable": 0, "radv": 0, "digest": "x"}
    responses["nodes/pve/lxc/100/firewall/rules"] = [
        *copy.deepcopy(ALMA_RULES[:3]),
        {"pos": 3, "type": "in", "action": "DROP", "iface": "net0", "enable": 1, "digest": "x"},
    ]
    return responses


def new_ct_responses() -> dict[str, Any]:
    """A node on which no CT exists yet."""
    return node_responses()
