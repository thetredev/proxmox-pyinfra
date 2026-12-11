"""The option schema (proxmox.schema) is complete and consistent, and everything reads it."""

import pytest

from proxmox import ct_model, ct_params, ct_validation, firewall, schema
from proxmox.schema import MISSING, Kind, Option

TABLES: dict[str, tuple[Option, ...]] = {"top level": schema.TOP_LEVEL, **schema.BLOCKS}


@pytest.mark.parametrize("table", TABLES.values(), ids=TABLES.keys())
def test_names_are_unique(table):
    names = schema.names(table)
    assert len(names) == len(set(names))


@pytest.mark.parametrize("table", TABLES.values(), ids=TABLES.keys())
def test_an_option_that_resets_to_its_default_has_one(table):
    for option in table:
        if option.resettable and option.reset is schema.SAME:
            assert option.default is not MISSING, option.name
            assert option.reset_value == option.default


def test_create_only_and_tool_options_are_never_reset_or_compared():
    for option in schema.TOP_LEVEL:
        if option.create_only or option.tool:
            assert not option.resettable, option.name
            assert option.name not in ct_model.SCALAR_KEYS


def test_every_top_level_option_is_handled_somewhere():
    handled = {
        *ct_model.CREATE_ONLY_KEYS,
        *ct_model.APPLY_ONLY_KEYS,
        *ct_model.SCALAR_KEYS,
        *ct_model.BLOCK_KEYS,
        "mount_point",
        "devices",
        "device",
        "network",
        "firewall",
        "lxc",
        "bootstrap",
    }
    assert handled == set(schema.names(schema.TOP_LEVEL))


def test_the_validation_key_lists_are_the_schema():
    assert schema.names(schema.TOP_LEVEL) == ct_validation._TOP_LEVEL_KEYS
    for name, keys in (
        ("features", ct_validation._FEATURES_KEYS),
        ("cpu", ct_validation._CPU_KEYS),
        ("memory", ct_validation._MEMORY_KEYS),
        ("startup", ct_validation._STARTUP_KEYS),
        ("dns", ct_validation._DNS_KEYS),
        ("rootfs", ct_validation._ROOTFS_KEYS),
        ("mount_point", ct_validation._MOUNT_POINT_KEYS),
        ("device", ct_validation._DEVICE_KEYS),
        ("network", ct_validation._NETWORK_KEYS),
        ("firewall", firewall._FIREWALL_KEYS),
    ):
        assert keys == schema.names(schema.BLOCKS[name]), name


def test_every_api_name_is_a_parameter_a_step_may_set():
    top_level = {option.api for option in schema.TOP_LEVEL if option.api}
    blocks = {option.api for name in ("cpu", "memory", "dns") for option in schema.BLOCKS[name] if option.api}
    assert top_level | blocks == set(ct_params._CREATE_KEYS)


def test_every_option_of_a_property_string_has_its_api_name():
    assert {name for name, _ in ct_params._VOLUME_OPTIONS} == {
        option.name for option in schema.MOUNT_POINT if option.api
    }
    assert {name for name, _ in ct_params._NETWORK_OPTIONS} == set(schema.names(schema.NETWORK))
    assert {name for name, _ in ct_params._DEVICE_OPTIONS} == set(schema.names(schema.DEVICE))
    assert ct_params._NETWORK_OPTIONS[0] == ("name", "name")  # as Proxmox writes it


SAMPLES = {Kind.TEXT: "x", Kind.BOOL: "1", Kind.INT: "2", Kind.NUMBER: "1.5", Kind.LIST: "b;a", Kind.MAP: "A=1"}


def test_every_scalar_is_read_back_from_the_api_by_its_api_name_and_kind():
    api = {option.api: SAMPLES[option.kind] for option in ct_model.SCALAR_OPTIONS.values() if option.api}

    config, _ = ct_model.config_from_api(api)

    assert set(config) == set(ct_model.SCALAR_KEYS)
    assert config["start_on_boot"] is True and config["tty"] == 2
    assert config["tags"] == ["a", "b"] and config["environment"] == {"A": "1"}


def test_firewall_options_are_read_by_kind():
    options = firewall.firewall_from_api({"enable": "1", "macfilter": 0, "policy_in": "DROP"}, [], [], {})["options"]
    assert options == {"enable": True, "macfilter": False, "policy_in": "DROP"}


def test_the_reboot_options_are_top_level_names():
    assert set(schema.names(schema.TOP_LEVEL)) >= ct_model._REBOOT_OPTIONS
    assert {"hostname", "rootfs", "mount_point", "device", "lxc"} <= ct_model._REBOOT_OPTIONS
