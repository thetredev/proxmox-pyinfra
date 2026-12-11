"""The kinds of guest this tool manages, each with the functions the generic modules call for it.

``plan``, ``apply`` and ``planfile`` do not import the CT modules for what differs between kinds of
guest: they look the ``GuestType`` up by kind (``Plan.kind``, the command, ``Guest.kind``) and call its
functions. Only CTs are managed so far, so ``GUEST_TYPES`` has one entry; a VM gets its own next to it.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from proxmox import ct, ct_checks, ct_hcl, ct_model, ct_params, ct_validation
from proxmox.ct_state import KIND_CT, CurrentCt, GuestKind, PveReader
from proxmox.plan_model import Change, Check, Step


@dataclass(frozen=True, slots=True)
class GuestType:
    """What is specific to one kind of guest (see the CT modules for what each one does)."""

    kind: GuestKind
    load: Callable[[Path], tuple[dict[str, Any], str]]  # a definition file: (validated configuration, digest)
    validate: Callable[[Mapping[str, Any]], None]  # ConfigError for an invalid configuration
    canonicalize: Callable[[Mapping[str, Any]], dict[str, Any]]
    config_from_api: Callable[[Mapping[str, Any]], tuple[dict[str, Any], Any]]  # (canonical form, slots)
    complete_with_defaults: Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]]
    diff_config: Callable[..., list[Change]]  # (desired, current, *, existing)
    create_steps: Callable[[str, int | None, Mapping[str, Any]], list[Step]]
    update_steps: Callable[..., list[Step]]
    step_problem: Callable[[Step, str, int], str | None]  # why a step of a diff file is not allowed (None: it is)
    run_checks: Callable[..., list[Check]]  # (desired, current, changes, probe, *, create)
    render_hcl: Callable[..., Any]  # canonical form -> HCL2 text (``show`` / ``import``)
    read_current: Callable[..., CurrentCt]  # (reader, guest, *, with_firewall, ...) -> the live guest

    @property
    def noun(self) -> str:
        return self.kind.noun


CT_TYPE = GuestType(
    kind=KIND_CT,
    load=ct.load_ct_config_with_digest,
    validate=ct_validation.validate_ct_config,
    canonicalize=ct_model.canonicalize,
    config_from_api=ct_model.config_from_api,
    complete_with_defaults=ct_model.complete_with_defaults,
    diff_config=ct_model.diff_config,
    create_steps=ct_params.create_steps,
    update_steps=ct_params.update_steps,
    step_problem=ct_params.step_problem,
    run_checks=ct_checks.run_checks,
    render_hcl=ct_hcl.render_ct,
    read_current=PveReader.read_ct,
)

GUEST_TYPES: Mapping[str, GuestType] = {KIND_CT: CT_TYPE}


class UnmanagedKindError(ValueError):
    """A kind of guest this tool does not manage (yet), or no kind of guest at all."""


def guest_type(kind: str) -> GuestType:
    """The ``GuestType`` of ``kind`` (``lxc``); UnmanagedKindError if it is not managed."""
    found = GUEST_TYPES.get(kind)
    if found is not None:
        return found
    try:
        noun = GuestKind(kind).noun
    except ValueError:
        raise UnmanagedKindError(f"unknown kind of guest {kind!r}") from None
    raise UnmanagedKindError(f"{noun}s are not managed by this tool")
