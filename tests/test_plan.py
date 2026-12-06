import pytest
from fake_pve import ALMA_CONF, FakeApi, FakeShell, alma_responses, alma_shell, forbidden
from hcl_helpers import parse
from plan_samples import alma_config, build, drifted_responses, new_ct_responses

from proxmox.plan import PlanError
from proxmox.ssh import ShellError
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
        PveReader(FakeApi(alma_responses()), alma_shell()),
        config_path="x",
        config_sha256="y",
        confirm=lambda guest: True,
    )

    assert plan.created.endswith("Z") and plan.created.startswith("20")


# --- raw LXC options (over SSH) --------------------------------------------------------

RAW_ALLOW = "lxc.cgroup2.devices.allow"
DRIFTED_CONF = ALMA_CONF.replace("c 10:200 rwm", "c 226:128 rw")


def test_a_matching_ct_has_its_raw_options_checked_over_ssh():
    plan, _ = build(alma_responses())

    assert plan.action == ACTION_NONE and plan.ok
    (check,) = [check for check in plan.checks if check.subject == "lxc"]
    assert "written over SSH as root@pve" in check.detail
    assert plan.prior["lxc"] == {
        "cgroup2": {"devices_allow": ["c 10:200 rwm"], "devices_deny": ["b *:* m"]}
    }


def test_raw_options_that_differ_are_changed_over_ssh():
    shell = FakeShell({("pve", 100): DRIFTED_CONF})

    plan, _ = build(alma_responses(), shell=shell)

    assert plan.action == ACTION_UPDATE
    assert [(c.path, c.op, c.before, c.after) for c in plan.changes] == [
        ("lxc.cgroup2.devices_allow", OP_CHANGE, ["c 226:128 rw"], ["c 10:200 rwm"])
    ]
    assert [(step.method, step.path) for step in plan.steps] == [("SSH", "nodes/pve/lxc/100/raw")]
    assert plan.steps[0].params == {RAW_ALLOW: ["c 10:200 rwm"]}
    assert shell.writes == []  # planning only reads


def test_a_new_ct_plans_its_raw_options_without_reading_anything():
    shell = alma_shell()

    plan, _ = build(new_ct_responses(), shell=shell)

    assert plan.action == ACTION_CREATE and plan.ok
    assert [step.method for step in plan.steps][:2] == ["POST", "SSH"]
    assert plan.steps[1].path == f"nodes/pve/lxc/{VMID_PLACEHOLDER}/raw"
    assert {"lxc.cgroup2.devices_allow", "lxc.cgroup2.devices_deny"} <= {c.path for c in plan.changes}
    assert any(check.subject == "lxc" for check in plan.checks)
    assert shell.reads == [] and shell.writes == []


def plan_without_ssh(responses, config=None):
    from proxmox.ct_state import PveReader
    from proxmox.plan import build_plan

    return build_plan(
        alma_config() if config is None else config,
        PveReader(FakeApi(responses)),
        config_path="x",
        config_sha256="y",
        confirm=lambda guest: True,
    )


def test_a_new_ct_with_raw_options_needs_an_ssh_login():
    config = {key: value for key, value in alma_config().items() if key not in ("devices",)}

    with pytest.raises(PlanError, match="raw LXC options, which are written over SSH: set PROXMOX_SSH_PUBKEY"):
        plan_without_ssh(new_ct_responses(), config)


def test_a_new_ct_with_devices_needs_an_ssh_login():
    with pytest.raises(PlanError, match="devices, which only root@pam may set through the API.*PROXMOX_SSH_PUBKEY"):
        plan_without_ssh(new_ct_responses())


def test_a_device_change_of_an_existing_ct_needs_an_ssh_login():
    config = parse('vmid = 100\ndevices = ["/dev/net/tun", "/dev/fuse"]\n')

    with pytest.raises(PlanError, match="devices, which only root@pam may set"):
        plan_without_ssh(alma_responses(), config)


def test_an_existing_ct_whose_devices_match_needs_no_ssh_login():
    plan = plan_without_ssh(alma_responses(), parse('vmid = 100\ndevices = ["/dev/net/tun"]\n'))

    assert plan.action == ACTION_NONE and all(check.subject != "lxc" for check in plan.checks)


def test_a_device_change_is_planned_as_an_ssh_step_and_the_login_is_checked():
    config = parse('vmid = 100\ndevices = ["/dev/net/tun", "/dev/fuse"]\n')

    plan, _ = build(alma_responses(), config)

    assert [(c.path, c.op) for c in plan.changes] == [("device[/dev/fuse]", OP_ADD)]
    assert [(s.method, s.params) for s in plan.steps] == [
        ("SSH", {"devices": ["/dev/net/tun", "/dev/fuse"]})
    ]
    assert any(check.subject == "lxc" and check.status == "ok" for check in plan.checks)


def test_a_new_ct_with_only_empty_raw_options_needs_no_ssh_login():
    block = "lxc {\n  cgroup2 {\n    devices_allow = []\n  }\n}\n"

    plan = plan_without_ssh(new_ct_responses(), parse(ALMA_HCL + block))

    assert [step.method for step in plan.steps] == ["POST"]


def test_an_existing_ct_without_an_ssh_login_leaves_raw_options_uncompared():
    plan = plan_without_ssh(alma_responses())

    assert plan.action == ACTION_NONE and plan.ok
    assert [c.path for c in plan.changes if c.path.startswith("lxc")] == []
    assert "lxc" not in plan.prior
    (check,) = [c for c in plan.checks if c.subject == "lxc"]
    assert check.status == "unchecked" and "PROXMOX_SSH_PUBKEY is not set" in check.detail


def test_other_changes_are_still_planned_without_an_ssh_login():
    plan = plan_without_ssh(drifted_responses())

    assert plan.has_changes and all(step.method != "SSH" for step in plan.steps)


def test_an_lxc_block_without_options_needs_no_ssh_login():
    from proxmox.ct_state import PveReader
    from proxmox.plan import build_plan

    for block in ("lxc {\n}\n", "lxc {\n  cgroup2 {\n  }\n}\n"):
        plan = build_plan(
            parse(ALMA_HCL + block),
            PveReader(FakeApi(new_ct_responses())),
            config_path="x",
            config_sha256="y",
            confirm=lambda guest: True,
        )

        assert all(check.subject != "lxc" for check in plan.checks)
        assert [step.method for step in plan.steps] == ["POST"]


def test_a_config_without_an_lxc_block_never_uses_ssh():
    shell = alma_shell()
    config = {key: value for key, value in alma_config().items() if key != "lxc"}

    plan, _ = build(alma_responses(), config, shell=shell)

    assert plan.action == ACTION_NONE
    assert shell.reads == [] and all(check.subject != "lxc" for check in plan.checks)


def test_a_node_that_cannot_be_reached_over_ssh_fails_the_plan():
    shell = FakeShell({("pve", 100): ALMA_CONF}, error=ShellError("SSH to root@pve:22 failed: refused"))

    with pytest.raises(ShellError, match="refused"):
        build(alma_responses(), shell=shell)

    plan, _ = build(new_ct_responses(), shell=shell)  # a new CT is not read, only checked
    assert not plan.ok
    assert any(c.subject == "lxc" and c.status == CHECK_FAILED for c in plan.checks)


# --- what is required depends on whether the CT exists ----------------------------------


def test_an_existing_ct_is_found_by_its_id_alone_and_needs_nothing_else():
    plan, _ = build(alma_responses(), parse("vmid = 100\n"))

    assert plan.action == ACTION_NONE and plan.changes == [] and plan.steps == []
    assert (plan.hostname, plan.vmid, plan.node) == ("alma", 100, "pve")


def test_an_existing_ct_is_found_by_its_hostname_alone():
    plan, _ = build(alma_responses(), parse('hostname = "alma"\n'))

    assert plan.action == ACTION_NONE and plan.vmid == 100


def test_an_existing_ct_does_not_need_a_complete_rootfs():
    plan, _ = build(alma_responses(), parse("vmid = 100\nrootfs {\n  quota = true\n}\n"))

    assert [(c.path, c.op) for c in plan.changes] == [("rootfs.quota", OP_CHANGE)]
    assert plan.ok and plan.steps[0].params["rootfs"].startswith("ct:subvol-100-disk-0")


def test_a_configuration_that_names_no_ct_is_an_error():
    with pytest.raises(PlanError, match="nothing says which CT is meant: set vmid or hostname"):
        build(alma_responses(), parse(""))


@pytest.mark.parametrize(
    ("hcl", "missing"),
    [
        ('rootfs {\n  storage = "ct"\n  size = "8G"\n}\n', "hostname"),
        ('hostname = "new"\n', "rootfs"),
        ('hostname = "new"\nrootfs {\n  size = "8G"\n}\n', "rootfs.storage and rootfs.size (or rootfs.volume)"),
        ('hostname = "new"\nrootfs {\n  storage = "ct"\n}\n', "rootfs.storage and rootfs.size"),
        (
            'hostname = "new"\nrootfs {\n  storage = "ct"\n  size = "8G"\n}\nmount_point "/srv" {\n  size = "1G"\n}\n',
            'mount_point[/srv].storage and size (or volume)',
        ),
    ],
)
def test_a_new_ct_needs_hostname_and_a_complete_rootfs(hcl, missing):
    config = parse('vmid = 300\n' + hcl)

    with pytest.raises(PlanError, match="does not exist yet, so the configuration must set: .*" + missing.replace("[", r"\[").replace("(", r"\(").replace(")", r"\)")):
        build(new_ct_responses(), config)


def test_a_new_ct_may_use_an_existing_volume_for_its_rootfs():
    config = parse('hostname = "new"\nrootfs {\n  volume = "ct:subvol-300-disk-0"\n}\nostemplate = "local:vztmpl/almalinux-10-default_20250930_amd64.tar.xz"\n')

    plan, _ = build(new_ct_responses(), config)

    assert plan.action == ACTION_CREATE


def test_a_mount_point_added_to_an_existing_ct_needs_a_volume():
    config = parse('vmid = 100\nmount_point "/data" {\n  read_only = true\n}\n')

    with pytest.raises(PlanError, match=r"a new mount point needs a volume.*mount_point\[/data\]"):
        build(alma_responses(), config)


def test_a_mount_point_added_with_a_volume_is_fine_and_an_existing_one_needs_nothing_more():
    added = parse('vmid = 100\nmount_point "/data" {\n  volume = "/srv/data"\n}\n')
    existing = parse('vmid = 100\nmount_point "/srv" {\n  quota = true\n}\n')

    assert any(c.path == "mount_point[/data]" for c in build(alma_responses(), added)[0].changes)
    assert [c.path for c in build(alma_responses(), existing)[0].changes] == ["mount_point[/srv].quota"]
