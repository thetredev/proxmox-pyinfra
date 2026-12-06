import pytest
from fake_pve import FakeApi, alma_responses, forbidden
from hcl_helpers import parse
from plan_samples import alma_config, build, drifted_responses, new_ct_responses

from proxmox.plan import PlanError
from proxmox.plan_model import (
    ACTION_CREATE,
    ACTION_NONE,
    ACTION_UPDATE,
    CHECK_FAILED,
    OP_ADD,
    OP_CHANGE,
    OP_REMOVE,
    VMID_PLACEHOLDER,
    state_digest,
)

ALMA_HCL = 'hostname = "alma"\nrootfs {\n  storage = "ct"\n  size = "8G"\n}\n'


def guests(*items: tuple[int, str, str]) -> list[dict[str, object]]:
    return [
        {"type": kind, "vmid": vmid, "name": name, "node": "pve", "status": "running"}
        for vmid, name, kind in items
    ]


# --- an existing CT that matches -------------------------------------------------------


def test_a_matching_ct_needs_no_changes():
    plan, _ = build(alma_responses())

    assert plan.action == ACTION_NONE
    assert plan.changes == [] and plan.steps == []
    assert plan.ok and not plan.has_changes
    assert (plan.hostname, plan.node, plan.vmid) == ("alma", "pve", 100)


def test_the_plan_records_the_state_it_was_made_from():
    plan, _ = build(alma_responses())

    assert plan.prior is not None
    assert plan.prior_digest == state_digest(plan.prior)
    assert plan.api_digest == "cfg-digest-1"
    assert plan.config_file == "tests/ct/almalinux.hcl"
    assert plan.config_sha256 == "sha256-of-the-file"
    assert plan.created == "2026-12-06T12:30:45Z"
    assert plan.desired["hostname"] == "alma"
    assert plan.prior["firewall"]["rules"][0]["proto"] == "ipv6-icmp"


def test_planning_only_reads():
    _, api = build(drifted_responses())

    assert api.requests
    assert {method for method, _, _ in api.requests} == {"GET"}


def test_ostemplate_is_ignored_for_an_existing_ct():
    plan, api = build(alma_responses())

    assert "ostemplate is ignored: the CT already has a root filesystem" in plan.warnings
    assert not any("vztmpl" in str(params) for _, _, params in api.requests)
    assert all(change.path != "ostemplate" for change in plan.changes)


def test_the_firewall_is_only_read_when_the_config_has_one():
    config = parse(ALMA_HCL)

    _, without = build(alma_responses(), config)
    _, with_firewall = build(alma_responses())

    assert not any("firewall" in path for _, path, _ in without.requests)
    assert any(path.endswith("firewall/rules") for _, path, _ in with_firewall.requests)


def test_create_only_options_are_reported_as_ignored_for_an_existing_ct():
    config = parse(ALMA_HCL + 'pool = "prod"\npassword = "secret"\nstart = true\nnode = "pve"\n')

    plan, _ = build(alma_responses(), config)

    assert "only used when a CT is created, so ignored: pool, password, start" in plan.warnings
    assert plan.action == ACTION_NONE


# --- an existing CT that drifted -------------------------------------------------------


def test_a_drifted_ct_is_updated_in_place():
    plan, _ = build(drifted_responses())

    assert plan.action == ACTION_UPDATE
    assert plan.ok
    by_path = {change.path: change for change in plan.changes}
    assert by_path["memory.dedicated"].before == 256 and by_path["memory.dedicated"].after == 512
    assert by_path["memory.swap"].op == OP_CHANGE
    assert by_path["mount_point[/srv].size"].note == "grow"
    assert by_path["mount_point[/data]"].op == OP_REMOVE
    assert by_path["network[net1]"].op == OP_ADD
    assert by_path["network[net2]"].op == OP_REMOVE
    assert by_path["firewall.enable"].after is True
    assert by_path["firewall.rule[3]"].op == OP_CHANGE
    assert by_path["firewall.rule[4]"].op == OP_ADD


def test_a_drifted_ct_comes_with_the_steps_that_fix_it():
    plan, _ = build(drifted_responses())

    steps = [(step.method, step.path) for step in plan.steps]
    assert steps == [
        ("PUT", "nodes/pve/lxc/100/config"),
        ("PUT", "nodes/pve/lxc/100/resize"),
        ("PUT", "nodes/pve/lxc/100/firewall/options"),
        ("PUT", "nodes/pve/lxc/100/firewall/rules/3"),
        ("POST", "nodes/pve/lxc/100/firewall/rules"),
        ("POST", "nodes/pve/lxc/100/firewall/rules"),
    ]
    config = plan.steps[0].params
    assert config["digest"] == "cfg-digest-1"
    assert config["delete"] == "mp1,net2"


def test_a_failed_check_makes_the_plan_not_ok():
    responses = drifted_responses()
    responses["nodes/pve/network"] = [{"iface": "vmbr0", "type": "bridge"}]  # vmbr1 is gone

    plan, _ = build(responses)

    assert not plan.ok
    failed = [check for check in plan.checks if check.status == CHECK_FAILED]
    assert [check.subject for check in failed] == ["network[net1].bridge"]


# --- a CT that does not exist yet ------------------------------------------------------


def test_a_missing_ct_is_created():
    plan, api = build(new_ct_responses())

    assert plan.action == ACTION_CREATE
    assert (plan.node, plan.vmid, plan.hostname) == ("pve", None, "alma")
    assert plan.prior is None and plan.prior_digest is None and plan.api_digest is None
    assert plan.ok and plan.has_changes
    assert all(change.op == OP_ADD for change in plan.changes)
    assert {method for method, _, _ in api.requests} == {"GET"}


def test_a_new_ct_gets_its_id_when_the_plan_is_applied():
    plan, _ = build(new_ct_responses())

    create, *firewall = plan.steps
    assert (create.method, create.path) == ("POST", "nodes/pve/lxc")
    assert create.params["vmid"] == VMID_PLACEHOLDER
    assert all(VMID_PLACEHOLDER in step.path for step in firewall)


def test_the_template_is_checked_against_the_storage():
    plan, _ = build(new_ct_responses())

    checks = {check.subject: check for check in plan.checks}
    assert checks["ostemplate"].status == "ok"
    assert checks["device[/dev/net/tun]"].status == "unchecked"


def test_a_missing_template_fails_the_plan():
    responses = new_ct_responses()
    responses["nodes/pve/storage/local/content"] = []

    plan, _ = build(responses)

    assert not plan.ok
    assert [c.subject for c in plan.checks if c.status == CHECK_FAILED] == ["ostemplate"]


def test_a_new_ct_without_a_template_cannot_be_planned_as_ok():
    config = parse(ALMA_HCL)

    plan, _ = build(new_ct_responses(), config)

    assert not plan.ok
    assert plan.checks[0].subject == "ostemplate"


def test_a_configured_vmid_is_used_for_a_new_ct():
    config = parse(ALMA_HCL + 'vmid = 205\nostemplate = "local:vztmpl/almalinux-10-default_20250930_amd64.tar.xz"\n')

    plan, _ = build(new_ct_responses(), config)

    assert plan.vmid == 205
    assert plan.steps[0].params["vmid"] == 205
    assert plan.warnings == []


def test_a_new_ct_with_a_free_id_warns_about_another_ct_with_the_same_hostname():
    responses = new_ct_responses()
    responses["cluster/resources"] = guests((100, "alma", "lxc"))
    config = parse(ALMA_HCL + "vmid = 205\n")

    plan, _ = build(responses, config)

    assert plan.action == ACTION_CREATE
    assert plan.warnings == ["a CT named 'alma' already exists (ID 100); the new one has ID 205"]


# --- which CT is meant -----------------------------------------------------------------


def never(_guest):
    raise AssertionError("must not be asked")


def test_a_vmid_names_the_ct_without_asking():
    config = parse(ALMA_HCL + "vmid = 100\n")

    plan, _ = build(alma_responses(), config, confirm=never)

    assert (plan.action, plan.vmid) == (ACTION_NONE, 100)


def test_a_vmid_that_belongs_to_a_virtual_machine_is_an_error():
    responses = new_ct_responses()
    responses["cluster/resources"] = guests((100, "database", "qemu"))
    config = parse(ALMA_HCL + "vmid = 100\n")

    with pytest.raises(PlanError, match="ID 100 belongs to a virtual machine \\(database\\)"):
        build(responses, config)


def test_an_existing_hostname_is_confirmed_with_the_user():
    asked = []

    def confirm(guest):
        asked.append(guest)
        return True

    plan, _ = build(alma_responses(), confirm=confirm)

    assert plan.vmid == 100
    assert [(g.vmid, g.name, g.node) for g in asked] == [(100, "alma", "pve")]


def test_an_unconfirmed_hostname_stops_the_plan():
    with pytest.raises(PlanError, match="CT 100 - alma was not confirmed; set vmid"):
        build(alma_responses(), confirm=lambda guest: False)


def test_several_cts_with_the_same_hostname_need_a_vmid():
    responses = alma_responses()
    responses["cluster/resources"] += guests((101, "alma", "lxc"))

    with pytest.raises(PlanError, match="several CTs are named 'alma' \\(IDs 100, 101\\)"):
        build(responses, confirm=never)


def test_a_virtual_machine_with_the_same_name_is_not_the_ct():
    responses = new_ct_responses()
    responses["cluster/resources"] = guests((100, "alma", "qemu"))

    plan, _ = build(responses, confirm=never)

    assert plan.action == ACTION_CREATE


def test_the_configured_node_must_match_the_cts_node():
    config = parse(ALMA_HCL + 'node = "pve2"\n')

    with pytest.raises(PlanError, match="CT 100 is on node 'pve', but the configuration says 'pve2'"):
        build(alma_responses(), config)


# --- which node ------------------------------------------------------------------------


def two_nodes() -> dict:
    responses = new_ct_responses()
    responses["nodes"] = [{"node": "pve"}, {"node": "pve2"}]
    responses["nodes/pve2/storage"] = responses["nodes/pve/storage"]
    responses["nodes/pve2/storage/local/content"] = responses["nodes/pve/storage/local/content"]
    responses["nodes/pve2/storage/ct/content"] = responses["nodes/pve/storage/ct/content"]
    responses["nodes/pve2/network"] = responses["nodes/pve/network"]
    return responses


def test_a_cluster_needs_a_node_for_a_new_ct():
    with pytest.raises(PlanError, match="several nodes \\(pve, pve2\\); set node"):
        build(two_nodes())


def test_a_configured_node_is_used():
    config = parse(ALMA_HCL + 'node = "pve2"\nostemplate = "local:vztmpl/almalinux-10-default_20250930_amd64.tar.xz"\n')

    plan, api = build(two_nodes(), config)

    assert plan.node == "pve2"
    assert plan.steps[0].path == "nodes/pve2/lxc"
    assert any(path == "nodes/pve2/storage" for _, path, _ in api.requests)


def test_a_configured_node_must_exist():
    config = parse(ALMA_HCL + 'node = "nowhere"\n')

    with pytest.raises(PlanError, match="node 'nowhere' does not exist \\(nodes: pve, pve2\\)"):
        build(two_nodes(), config)


# --- errors from the API ---------------------------------------------------------------


def test_an_unreadable_ct_is_an_error_not_an_empty_plan():
    responses = alma_responses()
    responses["nodes/pve/lxc/100/config"] = forbidden("config")

    with pytest.raises(Exception, match="403 Forbidden"):
        build(responses)


def test_the_default_clock_is_used_when_none_is_given():
    from proxmox.ct_state import PveReader
    from proxmox.plan import build_plan

    plan = build_plan(
        alma_config(),
        PveReader(FakeApi(alma_responses())),
        config_path="x",
        config_sha256="y",
        confirm=lambda guest: True,
    )

    assert plan.created.endswith("Z") and plan.created.startswith("20")
