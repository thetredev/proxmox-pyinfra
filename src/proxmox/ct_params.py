"""The Proxmox API calls (steps) that create a CT or bring it to the configured state.

The steps are data, not actions: nothing here talks to Proxmox. A plan stores them so that
applying it later needs no further interpretation of the configuration.
"""

import re
from collections.abc import Mapping
from typing import Any

from proxmox.ct_model import Slots, gib, manages_lxc, touched_options
from proxmox.ct_raw import DEVICES_KEY, RAW_KEYS, is_own_volume, raw_params
from proxmox.plan_model import METHOD_DESTROY, METHOD_SSH, OP_REMOVE, VMID_PLACEHOLDER, Change, Step

_SCALAR_PARAMS = {
    "hostname": "hostname",
    "description": "description",
    "ostype": "ostype",
    "architecture": "arch",
    "unprivileged": "unprivileged",
    "start_on_boot": "onboot",
    "protection": "protection",
    "template": "template",
    "debug": "debug",
    "console": "console",
    "console_mode": "cmode",
    "tty": "tty",
    "entrypoint": "entrypoint",
    "hookscript": "hookscript",
    "timezone": "timezone",
}
_CPU_PARAMS = {"cores": "cores", "limit": "cpulimit", "units": "cpuunits"}
_MEMORY_PARAMS = {"dedicated": "memory", "swap": "swap"}
_VOLUME_OPTIONS = (
    ("acl", "acl"),
    ("backup", "backup"),
    ("idmap", "idmap"),
    ("keepattrs", "keepattrs"),
    ("mount_options", "mountoptions"),
    ("quota", "quota"),
    ("replicate", "replicate"),
    ("read_only", "ro"),
    ("shared", "shared"),
)
_NETWORK_OPTIONS = (
    ("name", "name"),
    ("bridge", "bridge"),
    ("firewall", "firewall"),
    ("gateway", "gw"),
    ("gateway6", "gw6"),
    ("host_managed", "host-managed"),
    ("mac_address", "hwaddr"),
    ("ip", "ip"),
    ("ip6", "ip6"),
    ("link_down", "link_down"),
    ("mtu", "mtu"),
    ("rate_limit", "rate"),
    ("vlan_tag", "tag"),
    ("trunks", "trunks"),
    ("type", "type"),
)
_DEVICE_OPTIONS = (("deny_write", "deny-write"), ("gid", "gid"), ("mode", "mode"), ("uid", "uid"))
_FEATURE_OPTIONS = ("force_rw_sys", "fuse", "keyctl", "mknod", "mount", "nesting")
_STARTUP_OPTIONS = ("order", "up", "down")
_RULE_PARAMS = (
    "type",
    "action",
    "iface",
    "comment",
    "log",
    "proto",
    "macro",
    "source",
    "sport",
    "dest",
    "dport",
    "icmp_type",
)
_PATH = re.compile(r"(?P<name>[a-z_]+)\[(?P<label>.+?)\](?:\.(?P<key>[a-z_0-9]+))?")


# --- values ----------------------------------------------------------------------------


def api_value(value: Any) -> Any:
    """A canonical value as the API expects it (booleans become 1/0)."""
    if isinstance(value, bool):
        return int(value)
    return value


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, list):
        return ";".join(str(item) for item in value)
    return str(value)


def property_string(first: str | None, pairs: list[tuple[str, Any]]) -> str:
    """``first,key=value,...``; pairs whose value is None are left out."""
    parts = [first] if first else []
    parts.extend(f"{key}={_text(value)}" for key, value in pairs if value is not None)
    return ",".join(parts)


def network_string(body: Mapping[str, Any]) -> str:
    return property_string(None, [(api, body.get(key)) for key, api in _NETWORK_OPTIONS])


def device_string(path: str, body: Mapping[str, Any]) -> str:
    return property_string(path, [(api, body.get(key)) for key, api in _DEVICE_OPTIONS])


def volume_string(body: Mapping[str, Any], *, mount_path: str | None = None) -> str:
    """A rootfs or mount point: a new volume (``storage:GiB``) or an existing one (``volume``)."""
    if "volume" in body:
        first, extra = body["volume"], [("size", body.get("size"))]
    else:
        first, extra = f"{body['storage']}:{gib(body['size'])}", []
    pairs = [(api, body.get(key)) for key, api in _VOLUME_OPTIONS]
    if mount_path is not None:
        pairs.append(("mp", mount_path))
    return property_string(first, pairs + extra)


def features_string(features: Mapping[str, Any]) -> str:
    """``key=value`` pairs; an empty ``mount`` list is left out (it is the default)."""
    pairs = [(key, features.get(key)) for key in _FEATURE_OPTIONS]
    return property_string(None, [(key, value) for key, value in pairs if value != []])


def startup_string(startup: Mapping[str, Any]) -> str:
    return property_string(None, [(key, startup.get(key)) for key in _STARTUP_OPTIONS])


def environment_string(environment: Mapping[str, str]) -> str:
    return "\0".join(f"{name}={value}" for name, value in environment.items())


def free_slot(prefix: str, used: set[str]) -> str:
    """The first unused ``mpN``/``devN`` name."""
    index = 0
    while f"{prefix}{index}" in used:
        index += 1
    return f"{prefix}{index}"


# --- creating a CT ---------------------------------------------------------------------


def create_steps(node: str, vmid: int | None, desired: Mapping[str, Any]) -> list[Step]:
    """The calls that create the CT and then configure its firewall."""
    vmid_value: Any = vmid if vmid is not None else VMID_PLACEHOLDER
    params: dict[str, Any] = {"vmid": vmid_value}
    for key in ("ostemplate", "password", "pool"):
        if key in desired:
            params[key] = desired[key]
    if "ssh_public_keys" in desired:
        params["ssh-public-keys"] = "\n".join(desired["ssh_public_keys"])
    for key, api in (("start", "start"), ("ha_managed", "ha-managed")):
        if key in desired:
            params[api] = api_value(desired[key])
    params.update(_config_params(desired))

    steps = [Step("POST", f"nodes/{node}/lxc", params, "create the container")]
    steps.extend(device_steps(node, vmid_value, desired, {}, force=bool(desired.get("devices"))))
    if manages_lxc(desired):
        raw = {key: rules for key, rules in raw_params(desired["lxc"]).items() if rules}
        steps.extend(_raw_lxc_steps(node, vmid_value, raw))
    steps.extend(firewall_steps(f"nodes/{node}/lxc/{vmid_value}/firewall", desired, {}, None))
    return steps


def removed_volumes(changes: list[Change]) -> dict[str, str]:
    """The disk of every mount point that the changes remove (bind mounts have none)."""
    removed = {}
    for change in changes:
        match = _PATH.fullmatch(change.path)
        if match and match["name"] == "mount_point" and match["key"] is None and change.op == OP_REMOVE:
            volume = str((change.before or {}).get("volume", ""))
            if is_own_volume(volume, None):
                removed[match["label"]] = volume
    return removed


def destroy_steps(node: str, vmid: int, changes: list[Change]) -> list[Step]:
    return [
        Step(
            METHOD_DESTROY,
            f"nodes/{node}/lxc/{vmid}/config",
            {"volume": volume},
            f"destroy the disk {volume} of the removed mount point {label}",
        )
        for label, volume in removed_volumes(changes).items()
    ]


def device_steps(
    node: str,
    vmid: Any,
    desired: Mapping[str, Any],
    current: Mapping[str, Any],
    *,
    force: bool,
) -> list[Step]:
    """The edit of the CT's ``devN`` lines over SSH, as all configured devices.

    Only ``root@pam`` may set devices through the API, an API token never may, so they are
    written into the CT's config file. ``force``: there is a device change to make.
    """
    if not force:
        return []
    entries = [
        device_string(path, {**current.get("devices", {}).get(path, {}), **body})
        for path, body in desired.get("devices", {}).items()
    ]
    paths = ", ".join(desired.get("devices", {})) or "none"
    return [Step(METHOD_SSH, f"nodes/{node}/lxc/{vmid}/raw", {DEVICES_KEY: entries}, f"set the devices ({paths})")]


def _raw_lxc_steps(node: str, vmid: Any, raw: Mapping[str, list[str]]) -> list[Step]:
    """The edit of the CT's raw lxc.* lines over SSH (nothing if there is nothing to set)."""
    if not raw:
        return []
    names = ", ".join(sorted(raw))
    return [Step(METHOD_SSH, f"nodes/{node}/lxc/{vmid}/raw", dict(raw), f"set raw LXC options ({names})")]


def _config_params(desired: Mapping[str, Any]) -> dict[str, Any]:
    """The config options of a new container as API parameters."""
    params: dict[str, Any] = {}
    for key, api in _SCALAR_PARAMS.items():
        if key in desired:
            params[api] = api_value(desired[key])
    if desired.get("tags"):
        params["tags"] = ";".join(desired["tags"])
    if desired.get("environment"):
        params["env"] = environment_string(desired["environment"])
    for key, api in _CPU_PARAMS.items():
        if key in desired.get("cpu", {}):
            params[api] = desired["cpu"][key]
    for key, api in _MEMORY_PARAMS.items():
        if key in desired.get("memory", {}):
            params[api] = desired["memory"][key]
    if "features" in desired:
        params["features"] = features_string(desired["features"])
    if "startup" in desired:
        params["startup"] = startup_string(desired["startup"])
    dns = desired.get("dns", {})
    if dns.get("domain"):
        params["searchdomain"] = space_separated(dns["domain"])
    if dns.get("servers"):
        params["nameserver"] = " ".join(dns["servers"])
    params["rootfs"] = volume_string(desired["rootfs"])  # required, so always present
    for path, body in desired.get("mount_points", {}).items():
        params[free_slot("mp", set(params))] = volume_string(body, mount_path=path)
    for label, body in desired.get("networks", {}).items():  # devices: see device_steps
        params[label] = network_string(body)
    return params


# --- updating a CT ---------------------------------------------------------------------


def update_steps(
    node: str,
    vmid: int,
    desired: Mapping[str, Any],
    current: Mapping[str, Any],
    slots: Slots,
    changes: list[Change],
    *,
    api_digest: str | None,
    destroy_volumes: bool = False,
) -> list[Step]:
    """The calls that bring an existing CT (and its firewall) to the configured state.

    ``destroy_volumes``: also destroy the disks of the mount points that are removed.
    """
    touched = touched_options(changes)
    params, delete, resizes = _update_config(desired, current, slots, changes, touched)

    steps: list[Step] = []
    if delete:
        params["delete"] = ",".join(delete)
    if params:
        if api_digest:
            params["digest"] = api_digest
        steps.append(Step("PUT", f"nodes/{node}/lxc/{vmid}/config", params, "update the configuration"))
    for disk, size in resizes:
        steps.append(
            Step("PUT", f"nodes/{node}/lxc/{vmid}/resize", {"disk": disk, "size": size}, f"grow {disk} to {size}")
        )
    if destroy_volumes:
        steps.extend(destroy_steps(node, vmid, changes))
    steps.extend(
        device_steps(
            node,
            vmid,
            desired,
            current,
            force=any(change.path.startswith("device[") for change in changes),
        )
    )
    if "lxc" in touched:
        raw = raw_params(desired["lxc"])
        changed = {
            RAW_KEYS[change.path.removeprefix("lxc.")]
            for change in changes
            if change.path.startswith("lxc.")
        }
        steps.extend(_raw_lxc_steps(node, vmid, {key: raw[key] for key in raw if key in changed}))
    if "firewall" in desired and "firewall" in touched:
        options = {
            change.path.split(".", 1)[1]
            for change in changes
            if change.path.startswith("firewall.") and "[" not in change.path
        }
        steps.extend(
            firewall_steps(
                f"nodes/{node}/lxc/{vmid}/firewall", desired, current.get("firewall", {}), options
            )
        )
    return steps


def _update_config(
    desired: Mapping[str, Any],
    current: Mapping[str, Any],
    slots: Slots,
    changes: list[Change],
    touched: set[str],
) -> tuple[dict[str, Any], list[str], list[tuple[str, str]]]:
    params: dict[str, Any] = {}
    delete: list[str] = []
    resizes: list[tuple[str, str]] = []

    for key, api in _SCALAR_PARAMS.items():
        if key in touched:
            if desired[key] in (None, ""):  # reset to the default: remove the option
                delete.append(api)
            else:
                params[api] = api_value(desired[key])
    _set_or_delete(params, delete, "tags", ";".join(desired.get("tags", [])), "tags" in touched)
    if "environment" in touched:
        _set_or_delete(params, delete, "env", environment_string(desired["environment"]), True)

    for change in changes:
        block, _, key = change.path.partition(".")
        if block in ("cpu", "memory"):
            api = (_CPU_PARAMS if block == "cpu" else _MEMORY_PARAMS)[key]
            _set_or_delete(params, delete, api, change.after, True, keep_zero=True)
    if "features" in touched:
        features = features_string({**current.get("features", {}), **desired["features"]})
        _set_or_delete(params, delete, "features", features, True)
    if "startup" in touched:
        startup = startup_string({**current.get("startup", {}), **desired["startup"]})
        _set_or_delete(params, delete, "startup", startup, True)
    for change in changes:
        if change.path.startswith("dns."):
            key = change.path.split(".")[1]
            api = "searchdomain" if key == "domain" else "nameserver"
            value = space_separated(change.after) if change.after else None
            _set_or_delete(params, delete, api, value, True)

    _update_rootfs(params, resizes, desired, current, changes)
    _update_items(params, delete, resizes, desired, current, slots, changes)
    return params, delete, resizes


def space_separated(value: str | list[str]) -> str:
    """A value that is one string or a list of strings, as Proxmox wants it (separated by space)."""
    return value if isinstance(value, str) else " ".join(value)


def _set_or_delete(
    params: dict[str, Any],
    delete: list[str],
    api: str,
    value: Any,
    wanted: bool,
    *,
    keep_zero: bool = False,
) -> None:
    if not wanted:
        return
    if value or (keep_zero and value == 0 and value is not None and not isinstance(value, bool)):
        params[api] = value
    else:
        delete.append(api)


def _update_rootfs(
    params: dict[str, Any],
    resizes: list[tuple[str, str]],
    desired: Mapping[str, Any],
    current: Mapping[str, Any],
    changes: list[Change],
) -> None:
    keys = {change.path.split(".", 1)[1] for change in changes if change.path.startswith("rootfs.")}
    if "size" in keys:
        resizes.append(("rootfs", desired["rootfs"]["size"]))
    if keys - {"size", "storage", "volume"}:
        merged = _merge_volume(current["rootfs"], desired["rootfs"])
        params["rootfs"] = volume_string(merged)


def _merge_volume(current: Mapping[str, Any], desired: Mapping[str, Any]) -> dict[str, Any]:
    """The current volume with the options the configuration sets (storage and size stay)."""
    merged = dict(current)
    merged.update({k: v for k, v in desired.items() if k not in ("storage", "size", "volume")})
    return merged


def _update_items(
    params: dict[str, Any],
    delete: list[str],
    resizes: list[tuple[str, str]],
    desired: Mapping[str, Any],
    current: Mapping[str, Any],
    slots: Slots,
    changes: list[Change],
) -> None:
    mount_slots = dict(slots.mount_points)
    used_mp = set(mount_slots.values())

    for change in changes:
        match = _PATH.fullmatch(change.path)
        if not match or match["name"] not in ("network", "mount_point"):
            continue
        name, label, key = match["name"], match["label"], match["key"]
        removing = change.op == OP_REMOVE and key is None

        if name == "network":
            if removing:
                delete.append(label)
            else:
                merged = {**current.get("networks", {}).get(label, {}), **desired["networks"][label]}
                params[label] = network_string(merged)
        else:
            if removing:
                delete.append(mount_slots[label])
                used_mp.discard(mount_slots.pop(label))
                continue
            slot = mount_slots.get(label)
            if slot is None:  # a new mount point
                slot = mount_slots[label] = free_slot("mp", used_mp)
                used_mp.add(slot)
                params[slot] = volume_string(desired["mount_points"][label], mount_path=label)
                continue
            if key == "size":
                resizes.append((slot, desired["mount_points"][label]["size"]))
            elif key not in ("storage", "volume"):
                merged = _merge_volume(current["mount_points"][label], desired["mount_points"][label])
                params[slot] = volume_string(merged, mount_path=label)


# --- the firewall ----------------------------------------------------------------------


def rule_params(rule: Mapping[str, Any]) -> dict[str, Any]:
    """A canonical firewall rule as API parameters."""
    params: dict[str, Any] = {key.replace("_", "-"): rule[key] for key in _RULE_PARAMS if key in rule}
    params["enable"] = int(rule.get("enable", True))
    return params


def firewall_steps(
    base: str,
    desired: Mapping[str, Any],
    current: Mapping[str, Any],
    options: set[str] | None,
) -> list[Step]:
    """The calls that bring a CT's firewall to the configured state.

    ``options`` names the firewall options that differ (None: set all configured options).
    """
    wanted = desired.get("firewall", {})
    if not wanted:
        return []
    steps = _option_steps(base, wanted, options)

    rules = wanted.get("rules")
    rule_updates: list[Step] = []
    deletions: list[Step] = []
    additions: list[Step] = []
    if rules is not None:
        current_rules = current.get("rules", [])
        for index, (new, old) in enumerate(zip(rules, current_rules, strict=False)):
            if new != old:
                params = rule_params(new)
                unset = sorted(
                    key.replace("_", "-") for key in old if key in _RULE_PARAMS and key not in new
                )
                if unset:
                    params["delete"] = ",".join(unset)
                rule_updates.append(
                    Step("PUT", f"{base}/rules/{index}", params, f"update rule #{index}")
                )
        for position in reversed(range(len(rules), len(current_rules))):
            deletions.append(
                Step("DELETE", f"{base}/rules/{position}", {}, f"delete rule #{position}")
            )
        for index in range(len(current_rules), len(rules)):
            additions.append(
                Step("POST", f"{base}/rules", rule_params(rules[index]), f"add rule #{index}")
            )

    removals, updates = _alias_and_ipset_steps(base, wanted, current)
    return [*steps, *rule_updates, *deletions, *removals, *updates, *additions]


def _option_steps(
    base: str, wanted: Mapping[str, Any], options: set[str] | None
) -> list[Step]:
    configured = wanted.get("options", {})
    changed = {key: value for key, value in configured.items() if options is None or key in options}
    if not changed:
        return []
    params = {key: api_value(value) for key, value in changed.items() if value is not None}
    unset = [key for key, value in changed.items() if value is None]
    if unset:  # reset to the default: remove the option
        params["delete"] = ",".join(unset)
    return [Step("PUT", f"{base}/options", params, "set the firewall options")]


def _alias_and_ipset_steps(
    base: str, wanted: Mapping[str, Any], current: Mapping[str, Any]
) -> tuple[list[Step], list[Step]]:
    removals: list[Step] = []
    updates: list[Step] = []

    if "aliases" in wanted:
        have = current.get("aliases", {})
        for key, old in have.items():
            if key not in wanted["aliases"]:
                removals.append(Step("DELETE", f"{base}/aliases/{old['name']}", {}, f"delete alias {old['name']}"))
        for key, alias in wanted["aliases"].items():
            params = {"cidr": alias["cidr"], "comment": alias.get("comment", "")}
            if key not in have:
                updates.append(Step("POST", f"{base}/aliases", {"name": alias["name"], **params}, f"add alias {alias['name']}"))
            elif (alias["cidr"], alias.get("comment", "")) != (have[key]["cidr"], have[key].get("comment", "")):
                updates.append(Step("PUT", f"{base}/aliases/{have[key]['name']}", params, f"update alias {alias['name']}"))

    if "ipsets" in wanted:
        have = current.get("ipsets", {})
        for key, old in have.items():
            if key not in wanted["ipsets"]:
                removals.append(Step("DELETE", f"{base}/ipset/{old['name']}", {"force": 1}, f"delete IP set {old['name']}"))
        for key, ipset in wanted["ipsets"].items():
            updates.extend(_ipset_steps(base, ipset, have.get(key)))
    return removals, updates


def _ipset_steps(base: str, ipset: Mapping[str, Any], old: Mapping[str, Any] | None) -> list[Step]:
    name = ipset["name"]
    steps: list[Step] = []
    if old is None:
        steps.append(Step("POST", f"{base}/ipset", {"name": name, "comment": ipset.get("comment", "")}, f"add IP set {name}"))
        old = {"entries": []}
    elif ipset.get("comment", "") != old.get("comment", ""):
        steps.append(
            Step("POST", f"{base}/ipset", {"name": name, "rename": name, "comment": ipset.get("comment", "")}, f"update IP set {name}")
        )
    old_entries = {entry["cidr"]: entry for entry in old["entries"]}
    new_entries = {entry["cidr"]: entry for entry in ipset["entries"]}
    set_path = f"{base}/ipset/{name}"
    for cidr in old_entries:
        if cidr not in new_entries:
            steps.append(Step("DELETE", f"{set_path}/{cidr}", {}, f"remove {cidr} from IP set {name}"))
    for cidr, entry in new_entries.items():
        params = {"nomatch": int(entry.get("nomatch", False)), "comment": entry.get("comment", "")}
        if cidr not in old_entries:
            steps.append(Step("POST", set_path, {"cidr": cidr, **params}, f"add {cidr} to IP set {name}"))
        elif entry != old_entries[cidr]:
            steps.append(Step("PUT", f"{set_path}/{cidr}", params, f"update {cidr} in IP set {name}"))
    return steps
