"""The VM option schema (proxmox.vm_schema) is complete and consistent, and everything reads it."""

import pytest

from proxmox import schema, vm_model, vm_params, vm_schema, vm_validation
from proxmox.schema import MISSING, Option

TABLES: dict[str, tuple[Option, ...]] = {"top level": vm_schema.TOP_LEVEL, **vm_schema.BLOCKS}


@pytest.mark.parametrize("table", TABLES.values(), ids=TABLES.keys())
def test_names_are_unique(table):
    names = vm_schema.names(table)
    assert len(names) == len(set(names))


@pytest.mark.parametrize("table", TABLES.values(), ids=TABLES.keys())
def test_an_option_that_resets_to_its_default_has_one(table):
    for option in table:
        if option.resettable and option.reset is schema.SAME:
            assert option.default is not MISSING, option.name
            assert option.reset_value == option.default


def test_create_only_and_tool_options_are_never_reset_or_compared():
    for option in vm_schema.TOP_LEVEL:
        if option.create_only or option.tool:
            assert not option.resettable, option.name
            assert option.name not in vm_model.SCALAR_KEYS
    disk = vm_schema.by_name(vm_schema.DISK)["import_from"]
    assert disk.create_only
    assert not disk.resettable


def test_every_top_level_option_is_handled_somewhere():
    handled = {
        *vm_model.CREATE_ONLY_KEYS,
        *vm_model.APPLY_ONLY_KEYS,
        *vm_model.SCALAR_KEYS,
        *vm_model.BLOCK_KEYS,
        "disk",
        "network",
        "firewall",
    }
    assert handled == set(vm_schema.names(vm_schema.TOP_LEVEL))


def test_the_validation_key_lists_are_the_schema():
    assert vm_schema.names(vm_schema.TOP_LEVEL) == vm_validation._TOP_LEVEL_KEYS
    for keys, table in (
        (vm_validation._CPU_KEYS, vm_schema.CPU),
        (vm_validation._MEMORY_KEYS, vm_schema.MEMORY),
        (vm_validation._STARTUP_KEYS, vm_schema.STARTUP),
        (vm_validation._AGENT_KEYS, vm_schema.AGENT),
        (vm_validation._EFI_DISK_KEYS, vm_schema.EFI_DISK),
        (vm_validation._TPM_KEYS, vm_schema.TPM),
        (vm_validation._DISK_KEYS, vm_schema.DISK),
        (vm_validation._NETWORK_KEYS, vm_schema.NETWORK),
    ):
        assert keys == vm_schema.names(table)


def test_the_firewall_is_the_cts():
    assert vm_schema.BLOCKS["firewall"] is schema.FIREWALL


def test_every_api_name_of_a_config_option_may_be_in_a_step():
    api_names = {option.api for option in vm_schema.TOP_LEVEL if option.api and not option.create_only}
    for table in (vm_schema.CPU, vm_schema.MEMORY):
        api_names |= {option.api for option in table if option.api}
    assert api_names <= vm_params._CONFIG_KEYS
    assert {"boot", "cpu", "agent", "startup", "tags", "hotplug"} <= vm_params._CONFIG_KEYS


def test_every_scalar_is_read_back_by_name_or_by_hand():
    by_hand = {"boot_order"}  # no API option of its own that read_options reads
    for name, option in vm_model.SCALAR_OPTIONS.items():
        assert option.api is not None or name in by_hand, name


def test_the_slots_of_every_bus():
    assert vm_schema.DISK_BUSES == {"scsi": 31, "virtio": 16, "sata": 6, "ide": 4}
    assert vm_schema.DISK_LABEL.fullmatch("scsi30")
    assert not vm_schema.DISK_LABEL.fullmatch("scsi01")
