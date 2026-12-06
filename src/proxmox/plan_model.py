"""Data model of a plan: what has to change, what was checked, and how to apply it."""

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

PLAN_VERSION = 1

ACTION_CREATE = "create"
ACTION_UPDATE = "update"
ACTION_NONE = "none"

OP_ADD = "add"
OP_CHANGE = "change"
OP_REMOVE = "remove"

CHECK_OK = "ok"
CHECK_FAILED = "failed"
CHECK_UNCHECKED = "unchecked"

# Placeholder for a container ID that is only known when the plan is applied (a new CT).
VMID_PLACEHOLDER = "{vmid}"


@dataclass(frozen=True, slots=True)
class Change:
    """One difference between the configuration and the current state."""

    path: str  # e.g. "memory.dedicated", "network[net0]", "firewall.rule[2]"
    op: str  # OP_ADD, OP_CHANGE or OP_REMOVE
    before: Any = None
    after: Any = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class Check:
    """The result of checking one option against the node."""

    subject: str  # the option checked, e.g. "ostemplate" or "network[net0].bridge"
    status: str  # CHECK_OK, CHECK_FAILED or CHECK_UNCHECKED
    detail: str


# The method of a step that is not an API call but an edit of the raw lxc.* lines of the CT's
# config file over SSH. Its params map raw keys to the list of their values.
METHOD_SSH = "SSH"
# The method of a step that destroys the disk a removed mount point used. Proxmox keeps it as an
# unused disk (``unusedN``) of the CT; the number is only known when applying, so the step names
# the volume and apply looks for exactly that one. Its params: ``{"volume": "<storage>:<volume>"}``.
METHOD_DESTROY = "DESTROY"


@dataclass(frozen=True, slots=True)
class Step:
    """One Proxmox API call (or, with ``METHOD_SSH``, one edit over SSH) needed to apply the plan."""

    method: str  # "POST", "PUT" or "DELETE"; or METHOD_SSH
    path: str  # relative to /api2/json, e.g. "nodes/pve/lxc/100/config"
    params: dict[str, Any]
    description: str


@dataclass(slots=True)
class Plan:
    action: str  # ACTION_CREATE, ACTION_UPDATE or ACTION_NONE
    hostname: str
    node: str | None
    vmid: int | None  # None: a new CT whose ID is chosen when the plan is applied
    config_file: str
    config_sha256: str
    created: str  # UTC, ISO 8601
    desired: dict[str, Any]  # the configuration in canonical form
    prior: dict[str, Any] | None  # the current state in canonical form (None for a new CT)
    prior_digest: str | None  # digest of `prior`, compared with the live state before applying
    api_digest: str | None  # Proxmox's own digest of the CT config, for optimistic locking
    changes: list[Change] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    version: int = PLAN_VERSION

    @property
    def ok(self) -> bool:
        """True if no check failed, so the plan could be applied."""
        return all(check.status != CHECK_FAILED for check in self.checks)

    @property
    def has_changes(self) -> bool:
        return bool(self.changes)

    def to_payload(self) -> dict[str, Any]:
        """The plan as plain dicts, lists and scalars (for serialisation)."""
        return {
            "version": self.version,
            "action": self.action,
            "hostname": self.hostname,
            "node": self.node,
            "vmid": self.vmid,
            "config_file": self.config_file,
            "config_sha256": self.config_sha256,
            "created": self.created,
            "desired": self.desired,
            "prior": self.prior,
            "prior_digest": self.prior_digest,
            "api_digest": self.api_digest,
            "changes": [[c.path, c.op, c.before, c.after, c.note] for c in self.changes],
            "checks": [[c.subject, c.status, c.detail] for c in self.checks],
            "steps": [[s.method, s.path, s.params, s.description] for s in self.steps],
            "warnings": self.warnings,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "Plan":
        return cls(
            version=payload["version"],
            action=payload["action"],
            hostname=payload["hostname"],
            node=payload["node"],
            vmid=payload["vmid"],
            config_file=payload["config_file"],
            config_sha256=payload["config_sha256"],
            created=payload["created"],
            desired=payload["desired"],
            prior=payload["prior"],
            prior_digest=payload["prior_digest"],
            api_digest=payload["api_digest"],
            # unpacked strictly: an entry with a missing or extra field is an error
            changes=[Change(path, op, before, after, note) for path, op, before, after, note in payload["changes"]],
            checks=[Check(subject, status, detail) for subject, status, detail in payload["checks"]],
            steps=[
                Step(method, path, params, description)
                for method, path, params, description in payload["steps"]
            ],
            warnings=payload["warnings"],
        )


def state_digest(state: Any) -> str:
    """A stable digest of a canonical state, to detect that the live state has changed."""
    text = json.dumps(state, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
