import hashlib

import pytest

from fake_pve import alma_responses
from hcl_helpers import parse
from plan_samples import build, drifted_responses, new_ct_responses
from proxmox.plan_model import (
    ACTION_UPDATE,
    CHECK_FAILED,
    CHECK_HINT,
    CHECK_OK,
    CHECK_UNCHECKED,
    OP_ADD,
    OP_CHANGE,
    OP_REMOVE,
    Change,
    Check,
    Plan,
)
from proxmox.plan_render import format_value, headline, render_checks, render_plan, shown, summary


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


def test_a_change_that_needs_a_reboot_says_so_on_the_line_below_it():
    plan, _ = build(drifted_responses())

    text = render_plan(plan)

    lines = text.splitlines()
    domain = next(i for i, line in enumerate(lines) if line.startswith("  ~ dns.domain:"))
    assert lines[domain + 1] == "    [requires reboot]"
    removed = next(i for i, line in enumerate(lines) if line.startswith("  - mount_point[/data]"))
    assert lines[removed + 1] == "    [requires reboot]"
    assert text.count("requires reboot") == 2


def test_a_change_that_applies_live_has_no_note():
    plan, _ = build(drifted_responses())

    text = render_plan(plan)

    lines = text.splitlines()
    for prefix in ("  ~ memory.dedicated:", "  ~ mount_point[/srv].size:", "  + network[net1]"):
        index = next(i for i, line in enumerate(lines) if line.startswith(prefix))
        assert not lines[index + 1].startswith("    [")


def test_an_added_option_is_followed_by_the_note():
    plan, _ = build(alma_responses())
    plan.action = "update"
    plan.changes = [Change("dns.domain", OP_ADD, None, ["infra.thetre.dev"])]

    assert '\n  + dns.domain = ["infra.thetre.dev"]\n    [requires reboot]\n' in render_plan(plan)


def test_the_reboot_note_is_orange_only_with_color():
    plan, _ = build(drifted_responses())

    assert "\033[" not in render_plan(plan)
    assert "\n    \033[38;5;208m[requires reboot]\033[0m\n" in render_plan(plan, color=True)


def test_a_new_ct_needs_no_reboot():
    plan, _ = build(new_ct_responses())

    assert any(change.path == "hostname" for change in plan.changes)
    assert "reboot" not in render_plan(plan, color=True)


def test_an_unprivileged_change_asks_for_a_restore():
    plan, _ = build(alma_responses())
    plan.action = "update"
    plan.changes = [Change("unprivileged", OP_CHANGE, False, True)]

    assert "\n    [requires backup and restore, not just a reboot]\n" in render_plan(plan)


# --- colors ----------------------------------------------------------------------------


def test_additions_are_green_changes_yellow_and_removals_red():
    plan, _ = build(drifted_responses())

    lines = render_plan(plan, color=True).splitlines()

    def line(prefix):
        return next(text for text in lines if text.startswith(prefix))

    assert line("  \033[32m+ network[net1]").endswith("\033[0m")
    assert line("  \033[33m~ memory.dedicated: 256 -> 512").endswith("\033[0m")
    assert line("  \033[31m- network[net2]").endswith("\033[0m")


def test_every_change_line_is_colored_by_its_kind():
    plan, _ = build(drifted_responses())

    lines = [
        line for line in render_plan(plan, color=True).split("Checks:")[0].splitlines() if line.startswith("  \033[")
    ]

    assert len(lines) == len(plan.changes)
    codes = {"+": "\033[32m", "~": "\033[33m", "-": "\033[31m"}
    assert all(line.startswith(f"  {codes[line[len('  \033[32m')]]}") for line in lines)


def test_nothing_is_colored_by_default():
    plan, _ = build(drifted_responses())

    assert "\033[" not in render_plan(plan)


def test_a_new_ct_is_all_green():
    plan, _ = build(new_ct_responses())

    changes = render_plan(plan, color=True).split("Checks:")[0].split("Changes:\n")[1]

    lines = [line for line in changes.splitlines() if line]
    assert lines and all(line.startswith("  \033[32m+ ") for line in lines)


# --- values the way the configuration writes them --------------------------------------


def test_a_single_search_domain_is_shown_as_a_string():
    plan, _ = build(drifted_responses())

    assert '  ~ dns.domain: "old.example.com" -> "infra.example.com"' in render_plan(plan)


def test_several_search_domains_are_shown_as_a_list():
    plan, _ = build(alma_responses())
    plan.changes = [Change("dns.domain", OP_ADD, None, ["a.example", "b.example"])]

    assert '  + dns.domain = ["a.example", "b.example"]' in render_plan(plan)


def test_rule_ports_and_protocol_numbers_are_shown_as_numbers():
    plan, _ = build(alma_responses())
    rule = {"type": "in", "action": "ACCEPT", "proto": "6", "sport": "1024:65535", "dport": "443"}
    plan.changes = [Change("firewall.rule[0]", OP_ADD, None, rule)]

    assert (
        '+ firewall.rule[0] = {type = "in", action = "ACCEPT", proto = 6, '
        'sport = "1024:65535", dport = 443}' in render_plan(plan)
    )


def test_rule_lists_and_names_stay_text():
    plan, _ = build(alma_responses())
    rule = {"type": "in", "action": "ACCEPT", "proto": "udp", "dport": "80,443"}
    plan.changes = [Change("firewall.rule[0]", OP_CHANGE, rule, {**rule, "dport": "8000:8100"})]

    text = render_plan(plan)

    assert 'proto = "udp", dport = "80,443"} -> ' in text
    assert 'dport = "8000:8100"}' in text


def test_an_alias_is_shown_without_its_name():
    plan, _ = build(alma_responses())
    alias = {"name": "lan", "cidr": "192.0.2.0/24", "comment": "LAN"}
    plan.changes = [Change("firewall.alias[lan]", OP_ADD, None, alias)]

    assert '+ firewall.alias[lan] = {cidr = "192.0.2.0/24", comment = "LAN"}' in render_plan(plan)


def test_an_ip_set_is_shown_with_entry_and_without_its_name():
    plan, _ = build(alma_responses())
    ipset = {
        "name": "trusted",
        "comment": "hosts",
        "entries": [{"cidr": "192.0.2.1/32"}, {"cidr": "lan", "nomatch": True}],
    }
    plan.changes = [Change("firewall.ipset[trusted]", OP_REMOVE, ipset, None)]

    assert (
        '- firewall.ipset[trusted]  (was {comment = "hosts", entry = [{cidr = "192.0.2.1/32"}, '
        '{cidr = "lan", nomatch = true}]})' in render_plan(plan)
    )


def test_an_ip_set_without_entries_shows_an_empty_entry_list():
    plan, _ = build(alma_responses())
    plan.changes = [Change("firewall.ipset[x]", OP_ADD, None, {"name": "x"})]

    assert "+ firewall.ipset[x] = {entry = []}" in render_plan(plan)


def test_parts_of_an_alias_or_ip_set_are_shown_as_they_are():
    plan, _ = build(alma_responses())
    plan.changes = [
        Change("firewall.alias[lan].cidr", OP_CHANGE, "192.0.2.0/24", "192.0.3.0/24"),
        Change("firewall.ipset[x].entry[a]", OP_ADD, None, {"cidr": "a", "name": "kept"}),
    ]

    text = render_plan(plan)

    assert '~ firewall.alias[lan].cidr: "192.0.2.0/24" -> "192.0.3.0/24"' in text
    assert '+ firewall.ipset[x].entry[a] = {cidr = "a", name = "kept"}' in text


def test_shown_hides_secrets_and_formats_by_path():
    assert shown("password", "hunter22") == "(sensitive)"
    assert shown("memory.swap", 128) == "128"
    assert shown("firewall.rule[1]", {"dport": "53"}) == "{dport = 53}"


def test_checks_are_green_when_ok_red_when_failed_and_yellow_when_unchecked():
    plan, _ = build(alma_responses())
    plan.checks = [
        Check("network[net0].bridge", CHECK_OK, "bridge 'vmbr0' exists"),
        Check("ostemplate", CHECK_FAILED, "not found"),
        Check("device[/dev/net/tun]", CHECK_UNCHECKED, "cannot be checked on a new CT"),
    ]

    text = render_plan(plan, color=True)

    assert "\n  \033[32m[ok] network[net0].bridge: bridge 'vmbr0' exists\033[0m\n" in text
    assert "\n  \033[31m[FAILED] ostemplate: not found\033[0m\n" in text
    assert "\n  \033[33m[unchecked] device[/dev/net/tun]: cannot be checked on a new CT\033[0m\n" in text


def test_a_hint_is_light_blue_and_is_not_a_failure():
    plan, _ = build(alma_responses())
    plan.checks = [Check("kvm", CHECK_HINT, "not usable")]

    assert "\n  \033[94m[hint] kvm: not usable\033[0m\n" in render_plan(plan, color=True)
    assert render_checks([Check("kvm", CHECK_HINT, "not usable")]) == "  [hint] kvm: not usable"


def test_checks_have_no_color_by_default():
    plan, _ = build(alma_responses())
    plan.checks = [Check("a", CHECK_OK, "fine"), Check("b", CHECK_FAILED, "bad")]

    text = render_plan(plan)

    assert "\033[" not in text
    assert "  [ok] a: fine\n  [FAILED] b: bad" in text


def test_a_plan_without_checks_has_no_checks_section():
    plan, _ = build(drifted_responses())
    plan.checks = []

    text = render_plan(plan)

    assert "Checks:" not in text
    assert "Changes:" in text and "Warnings:" in text


# --- secrets anywhere, and text that must not drive the terminal --------------------------------


def test_a_secret_in_a_nested_path_or_value_is_hidden():
    assert shown("network[net0].token", "abc") == "(sensitive)"
    assert shown("api_secret", "abc") == "(sensitive)"
    assert shown("bootstrap", {"api_token": "abc", "x": 1}) == '{api_token = "(sensitive)", x = 1}'


def test_values_from_the_node_cannot_send_escape_sequences():
    assert format_value("ok\x1b]0;owned\x07") == '"ok\\x1b]0;owned\\x07"'
    assert format_value({"k\x1b": "v"}) == '{k\\x1b = "v"}'
    assert format_value(b"\x1b") == "b'\\x1b'"  # anything else is shown through str() (repr of bytes)


def test_the_rendered_plan_shows_escape_sequences_instead_of_sending_them():
    plan = Plan(
        kind="lxc",
        action=ACTION_UPDATE,
        hostname="alma\x1b[2J",
        node="pve",
        vmid=100,
        config_file="ct\x07.hcl",
        config_sha256="0" * 64,
        created="2025-01-01T00:00:00Z",
        desired={},
        prior={},
        prior_digest=None,
        api_digest=None,
        changes=[Change("description", OP_CHANGE, "a", "b\x1b[31m", note="n\x1b")],
        checks=[Check("storage\x1b", CHECK_OK, "fine\x9b")],
        warnings=["careful\x1b"],
    )

    text = render_plan(plan, color=True)

    assert "\x1b[2J" not in text and "\x07" not in text and "\x9b" not in text
    assert "\\x1b[2J" in text and "ct\\x07.hcl" in text and "careful\\x1b" in text
    assert "\x1b[33m" in text  # the colours stay


# --- what a bootstrap block will run --------------------------------------------------------


def test_the_plan_lists_the_bootstrap_scripts_with_their_digests():
    plan = build(new_ct_responses())[0]
    plan.desired["bootstrap"] = {"chroot": ["\n  dnf -y install x\n  echo done\n"], "boot": ["true"]}

    text = render_plan(plan)

    digest = hashlib.sha256(b"\n  dnf -y install x\n  echo done\n").hexdigest()
    assert "Bootstrap scripts (run as root on the node, after the CT is created):" in text
    assert f"  chroot 1/1: dnf -y install x ...  (3 line(s), sha256 {digest})" in text
    assert "  boot 1/1: true  (1 line(s)," in text


def test_an_existing_ct_lists_its_bootstrap_scripts_as_run_only_on_request():
    plan = build(alma_responses())[0]
    plan.desired["bootstrap"] = {"chroot": [], "boot": []}

    text = render_plan(plan)

    assert "Bootstrap scripts (run as root on the node, only with `ct apply --bootstrap`):\n  (none)" in text


def test_the_plan_lists_the_variable_names_but_not_their_values():
    plan = build(new_ct_responses())[0]
    plan.desired["bootstrap"] = {"variables": {"TOKEN": "hunter2", "PORT": "22"}, "boot": ["echo {{ PORT }}"]}

    text = render_plan(plan)

    assert "variables: TOKEN, PORT" in text
    assert "hunter2" not in text
