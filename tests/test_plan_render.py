import pytest
from fake_pve import alma_responses
from hcl_helpers import parse
from plan_samples import build, drifted_responses, new_ct_responses

from proxmox.plan_model import (
    CHECK_FAILED,
    OP_ADD,
    OP_CHANGE,
    OP_REMOVE,
    Change,
    Check,
)
from proxmox.plan_render import format_value, headline, render_plan, summary


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (True, "true"),
        (False, "false"),
        (None, "null"),
        (5, "5"),
        (1.5, "1.5"),
        ("text", '"text"'),
        ('a "quoted" \\ line\nbreak', '"a \\"quoted\\" \\\\ line\\nbreak"'),
        ([], "[]"),
        (["a", 1, True], '["a", 1, true]'),
        ({}, "{}"),
        ({"a": 1, "b": ["x"], "c": {"d": None}}, '{a = 1, b = ["x"], c = {d = null}}'),
    ],
)
def test_format_value(value, text):
    assert format_value(value) == text


def test_render_a_matching_ct():
    plan, _ = build(alma_responses())

    text = render_plan(plan)

    assert text.startswith("Configuration: tests/ct/almalinux.hcl\n")
    assert "CT 100 - alma on node pve matches the configuration." in text
    assert "Changes:" not in text
    assert "! ostemplate is ignored: the CT already has a root filesystem" in text
    assert text.endswith("Plan: no changes needed.")


def test_render_an_update_shows_each_kind_of_change():
    plan, _ = build(drifted_responses())

    text = render_plan(plan)

    assert "CT 100 - alma on node pve will be updated in place." in text
    assert "  ~ memory.dedicated: 256 -> 512" in text
    assert '  ~ mount_point[/srv].size: "512M" -> "1G"  (grow)' in text
    assert "  - mount_point[/data]  (was {volume = " in text
    assert '  + network[net1] = {name = "eth1", bridge = "vmbr1"' in text
    assert "Checks:\n  [ok] mount_point[/srv].size: grows from 512M to 1G" in text
    assert text.endswith("Plan: 11 change(s) to apply.")


def test_render_a_new_ct():
    plan, _ = build(new_ct_responses())

    text = render_plan(plan)

    assert 'CT "alma" does not exist yet. It will be created on node pve (ID chosen when applied).' in text
    assert '  + hostname = "alma"' in text
    assert "[unchecked] device[/dev/net/tun]:" in text
    assert text.endswith(f"Plan: 1 CT to create, {len(plan.changes)} option(s) to set.")


def test_render_a_new_ct_with_a_chosen_id():
    config = parse(
        'hostname = "alma"\nvmid = 205\nrootfs {\n  storage = "ct"\n  size = "8G"\n}\n'
        'ostemplate = "local:vztmpl/almalinux-10-default_20250930_amd64.tar.xz"\n'
    )
    plan, _ = build(new_ct_responses(), config)

    assert "(ID 205)" in headline(plan)


def test_render_failed_checks():
    responses = new_ct_responses()
    responses["nodes/pve/storage/local/content"] = []
    plan, _ = build(responses)

    text = render_plan(plan)

    assert "  [FAILED] ostemplate:" in text
    assert text.endswith("Plan: cannot be applied, 1 check(s) failed.")
    assert summary(plan) == "Plan: cannot be applied, 1 check(s) failed."


def test_the_password_is_never_shown():
    config = parse(
        'hostname = "alma"\npassword = "hunter22"\nrootfs {\n  storage = "ct"\n  size = "8G"\n}\n'
        'ostemplate = "local:vztmpl/almalinux-10-default_20250930_amd64.tar.xz"\n'
    )
    plan, _ = build(new_ct_responses(), config)

    text = render_plan(plan)

    assert "+ password = (sensitive)" in text
    assert "hunter22" not in text


def test_a_sensitive_value_is_hidden_in_every_kind_of_change():
    plan, _ = build(alma_responses())
    plan.changes = [
        Change("password", OP_ADD, None, "s3cret"),
        Change("password", OP_CHANGE, "old-secret", "s3cret"),
        Change("password", OP_REMOVE, "old-secret", None),
    ]
    plan.checks = [Check("x", CHECK_FAILED, "no")]

    text = render_plan(plan)

    assert "s3cret" not in text and "old-secret" not in text
    assert text.count("(sensitive)") == 4  # added, changed (before and after), removed


def test_headline_and_summary_for_each_action():
    created, _ = build(new_ct_responses())
    updated, _ = build(drifted_responses())
    unchanged, _ = build(alma_responses())

    assert "does not exist yet" in headline(created)
    assert "will be updated in place" in headline(updated)
    assert "matches the configuration" in headline(unchanged)
    assert summary(created).startswith("Plan: 1 CT to create")
    assert summary(updated) == "Plan: 11 change(s) to apply."
    assert summary(unchanged) == "Plan: no changes needed."
