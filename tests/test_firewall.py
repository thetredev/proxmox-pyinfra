from proxmox.firewall import FIREWALL_STEP_SHAPES, complete_firewall

LIVE = {
    "options": {"enable": True, "policy_in": "DROP", "macfilter": True},
    "rules": [{"type": "in", "action": "ACCEPT"}],
    "aliases": {"lan": {"name": "lan", "cidr": "10.0.0.0/8"}},
    "ipsets": {},
}


def test_what_the_configuration_leaves_out_of_the_firewall_is_reset_or_removed():
    wanted = {"options": {"enable": True}}

    completed = complete_firewall(wanted, LIVE)

    assert completed == {
        "options": {"enable": True, "policy_in": None},  # policy_in is removed, macfilter is at its default
        "rules": [],
        "aliases": {},
    }
    assert wanted == {"options": {"enable": True}}  # not changed itself


def test_a_live_firewall_with_nothing_set_needs_nothing():
    assert complete_firewall(None, {"options": {}, "rules": [], "aliases": {}, "ipsets": {}}) == {}


def test_firewall_steps_are_below_the_guest_s_firewall():
    assert all(path.pattern.startswith("firewall/") for _, path, _ in FIREWALL_STEP_SHAPES)
