import pytest

from proxmox import ct, ct_checks, ct_hcl, ct_model, ct_params, ct_validation
from proxmox.ct_state import KIND_CT, KIND_VM, GuestKind, PveReader
from proxmox.guest_types import CT_TYPE, GUEST_TYPES, UnmanagedKindError, guest_type
from proxmox.plan_model import GUEST_KINDS


def test_the_ct_type_is_made_of_the_ct_modules():
    assert CT_TYPE.kind is GuestKind.CT
    assert CT_TYPE.noun == "CT"
    assert CT_TYPE.load is ct.load_ct_config_with_digest
    assert CT_TYPE.validate is ct_validation.validate_ct_config
    assert CT_TYPE.canonicalize is ct_model.canonicalize
    assert CT_TYPE.config_from_api is ct_model.config_from_api
    assert CT_TYPE.complete_with_defaults is ct_model.complete_with_defaults
    assert CT_TYPE.diff_config is ct_model.diff_config
    assert CT_TYPE.create_steps is ct_params.create_steps
    assert CT_TYPE.update_steps is ct_params.update_steps
    assert CT_TYPE.step_problem is ct_params.step_problem
    assert CT_TYPE.run_checks is ct_checks.run_checks
    assert CT_TYPE.render_hcl is ct_hcl.render_ct
    assert CT_TYPE.read_current is PveReader.read_ct


def test_only_cts_are_managed():
    assert dict(GUEST_TYPES) == {KIND_CT: CT_TYPE}
    assert guest_type("lxc") is CT_TYPE


def test_a_vm_has_no_type_yet():
    with pytest.raises(UnmanagedKindError, match=r"^VMs are not managed by this tool$"):
        guest_type(KIND_VM)


def test_an_unknown_kind_is_named():
    with pytest.raises(UnmanagedKindError, match=r"^unknown kind of guest 'storage'$"):
        guest_type("storage")


def test_the_kinds_a_plan_may_name_are_the_guest_kinds():
    assert tuple(GuestKind) == GUEST_KINDS
