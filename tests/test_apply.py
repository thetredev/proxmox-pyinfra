from dataclasses import replace
from typing import Any

import pytest
import requests
from fake_pve import FakeApi, alma_responses, forbidden
from hcl_helpers import parse
from plan_samples import build, drifted_responses, new_ct_responses
from proxmoxer import ResourceException

from proxmox.apply import ApplyError, StateChangedError, apply_plan
from proxmox.plan import PlanError
from proxmox.plan_model import Check, Step

UPID = "UPID:pve:0001A2B3:00C0FFEE:6753A1B2:vzcreate:101:root@pam:"
STATUS = f"nodes/pve/tasks/{UPID}/status"
ALMA_HCL = (
    'hostname = "alma"\nostemplate = "local:vztmpl/almalinux-10-default_20250930_amd64.tar.xz"\n'
    'rootfs {\n  storage = "ct"\n  size = "8G"\n}\n'
)


def run(plan, api, *, force=False, confirm=lambda guest: True, **options):
    """Apply a plan without sleeping; returns the result, the messages and the sleeps."""
    messages: list[str] = []
    sleeps: list[float] = []
    result = apply_plan(
        plan,
        api,
        force=force,
        confirm=confirm,
        progress=messages.append,
        sleep=sleeps.append,
        **options,
    )
    return result, messages, sleeps


def converging(responses: dict[str, Any], final) -> FakeApi:
    """A node that looks like ``final()`` as soon as something has been written to it."""
    return FakeApi(responses, on_write=lambda *_: responses.update(final()))


def drifted_plan():
    return build(drifted_responses())[0]


def write_paths(api: FakeApi) -> list[str]:
    return [f"{method} {path}" for method, path, _ in api.writes]


# --- applying an unchanged node --------------------------------------------------------


def test_an_update_runs_every_step_in_order():
    api = converging(drifted_responses(), alma_responses)

    result, messages, _ = run(drifted_plan(), api)

    assert write_paths(api) == [
        "PUT nodes/pve/lxc/100/config",
        "PUT nodes/pve/lxc/100/resize",
        "PUT nodes/pve/lxc/100/firewall/options",
        "PUT nodes/pve/lxc/100/firewall/rules/3",
        "POST nodes/pve/lxc/100/firewall/rules",
        "POST nodes/pve/lxc/100/firewall/rules",
    ]
    assert (result.vmid, result.executed, result.replanned) == (100, 6, False)
    assert result.remaining == []
    assert "Applying 6 step(s) to CT 100 on node pve:" in messages[1]
    assert "[1/6] update the configuration" in messages
    assert "[6/6] add rule #5" in messages
    assert "Changes:" in messages[0]  # the plan is shown before anything runs


def test_nothing_is_written_before_the_node_was_checked():
    api = converging(drifted_responses(), alma_responses)

    run(drifted_plan(), api)

    assert [method for method, _, _ in api.requests[:3]] == ["GET", "GET", "GET"]
    first_write = next(i for i, (method, _, _) in enumerate(api.requests) if method != "GET")
    assert any(path.endswith("/config") for _, path, _ in api.requests[:first_write])


def test_the_current_config_digest_is_used_for_the_lock():
    responses = drifted_responses()
    plan = build(responses)[0]
    assert plan.steps[0].params["digest"] == "cfg-digest-1"
    responses["nodes/pve/lxc/100/config"]["digest"] = "cfg-digest-2"  # same config, new digest
    api = converging(responses, alma_responses)

    run(plan, api)

    assert api.writes[0][2]["digest"] == "cfg-digest-2"


def test_without_a_current_digest_the_planned_one_is_kept():
    responses = drifted_responses()
    plan = build(responses)[0]
    del responses["nodes/pve/lxc/100/config"]["digest"]

    run(plan, converging(responses, alma_responses))

    assert plan.steps[0].params["digest"] == "cfg-digest-1"


def test_remaining_differences_are_reported():
    api = FakeApi(drifted_responses())  # the node never changes, so it never converges

    result, _, _ = run(drifted_plan(), api)

    assert result.executed == 6
    assert {change.path for change in result.remaining} >= {"memory.dedicated", "network[net1]"}


def test_a_plan_without_steps_does_nothing():
    plan = build(alma_responses())[0]
    api = FakeApi(alma_responses())

    result, messages, _ = run(plan, api)

    assert result.executed == 0
    assert messages == ["Nothing to apply: the plan has no steps."]
    assert api.requests == []


def test_a_plan_with_failed_checks_is_refused():
    plan = replace(drifted_plan(), checks=[Check("ostemplate", "failed", "missing")])
    api = FakeApi(drifted_responses())

    with pytest.raises(ApplyError, match="failed checks"):
        run(plan, api)

    assert api.requests == []


# --- the node changed since the plan ---------------------------------------------------


def changed_memory() -> dict[str, Any]:
    responses = drifted_responses()
    responses["nodes/pve/lxc/100/config"]["memory"] = 1024
    return responses


def test_a_changed_node_stops_the_apply_without_force():
    api = FakeApi(changed_memory())

    with pytest.raises(StateChangedError) as raised:
        run(drifted_plan(), api)

    assert raised.value.lines == ["memory.dedicated: was 256 when planned, now 1024"]
    assert "nothing was applied" in str(raised.value)
    assert "--force" in str(raised.value)
    assert api.writes == []


def test_force_plans_the_configuration_again_and_applies_that():
    responses = changed_memory()
    api = converging(responses, alma_responses)

    result, messages, _ = run(drifted_plan(), api, force=True)

    assert result.replanned is True
    assert any("(--force)" in message for message in messages)
    assert any("memory.dedicated: was 256 when planned, now 1024" in m for m in messages)
    memory_step = api.writes[0]
    assert memory_step[2]["memory"] == 512  # the configuration wins over the node and the plan
    assert memory_step[2]["digest"] == "cfg-digest-1"


def test_force_applies_nothing_if_the_node_already_matches_the_configuration():
    api = FakeApi(alma_responses())  # not what the plan expected, but what the file asks for

    result, messages, _ = run(drifted_plan(), api, force=True)

    assert (result.executed, result.replanned) == (0, True)
    assert messages[-1] == "Nothing to apply: the node already matches the configuration."
    assert api.writes == []


def test_added_and_removed_things_are_described():
    responses = drifted_responses()
    config = responses["nodes/pve/lxc/100/config"]
    del config["mp0"]  # a mount point disappeared
    config["net3"] = "name=eth3,bridge=vmbr0,type=veth"  # one appeared

    with pytest.raises(StateChangedError) as raised:
        run(drifted_plan(), FakeApi(responses))

    assert any(line.startswith("mount_point[/srv]: was {") and line.endswith("now (unset)") for line in raised.value.lines)
    assert any(line.startswith("network[net3]: was (unset) when planned, now {") for line in raised.value.lines)


def test_a_changed_digest_without_a_visible_difference_is_still_a_change():
    plan = replace(drifted_plan(), prior_digest="something else")

    with pytest.raises(StateChangedError) as raised:
        run(plan, FakeApi(drifted_responses()))

    assert raised.value.lines == ["the state of the CT changed"]


def test_a_ct_that_disappeared_is_a_change_and_force_creates_it_again():
    plan = drifted_plan()
    responses = new_ct_responses()
    responses["POST nodes/pve/lxc"] = UPID
    responses[STATUS] = {"status": "stopped", "exitstatus": "OK"}
    with pytest.raises(StateChangedError, match="CT 100 no longer exists"):
        run(plan, FakeApi(dict(responses)))

    api = converging(responses, alma_responses)
    result, _, _ = run(plan, api, force=True)

    create = api.writes[0]
    assert (create[0], create[1], create[2]["vmid"]) == ("POST", "nodes/pve/lxc", 100)
    assert result.vmid == 100 and result.replanned


def test_an_id_that_now_belongs_to_a_virtual_machine_is_never_forced():
    responses = drifted_responses()
    responses["cluster/resources"] = [
        {"type": "qemu", "vmid": 100, "name": "database", "node": "pve"}
    ]

    for force in (False, True):
        with pytest.raises(ApplyError, match="ID 100 now belongs to a virtual machine"):
            run(drifted_plan(), FakeApi(dict(responses)), force=force)


def test_a_ct_that_moved_to_another_node_is_a_change():
    responses = drifted_responses()
    responses["cluster/resources"][0]["node"] = "pve2"

    with pytest.raises(StateChangedError, match="CT 100 moved from node pve to pve2"):
        run(drifted_plan(), FakeApi(responses))


def test_a_forced_apply_that_cannot_work_is_refused():
    responses = changed_memory()
    responses["nodes/pve/network"] = [{"iface": "vmbr0", "type": "bridge"}]  # vmbr1 is gone
    api = FakeApi(responses)

    with pytest.raises(ApplyError, match="cannot be applied to the node as it is now"):
        run(drifted_plan(), api, force=True)

    assert api.writes == []


# --- creating a CT ---------------------------------------------------------------------


def creation_node(vmid: int = 101) -> tuple[dict[str, Any], FakeApi]:
    responses = new_ct_responses()
    responses["cluster/nextid"] = str(vmid)
    responses["POST nodes/pve/lxc"] = UPID
    states = iter([{"status": "running"}, {"status": "stopped", "exitstatus": "OK"}])
    responses[STATUS] = lambda **_: next(states)

    def after_write(method, path, params):
        if (method, path) == ("POST", "nodes/pve/lxc"):
            responses.update(alma_responses(vmid=vmid))

    return responses, FakeApi(responses, on_write=after_write)


def test_a_new_ct_gets_a_free_id_and_the_task_is_awaited():
    plan = build(new_ct_responses())[0]
    responses, api = creation_node()

    result, messages, sleeps = run(plan, api, poll_interval=3.0)

    create, *firewall = api.writes
    assert create[:2] == ("POST", "nodes/pve/lxc")
    assert create[2]["vmid"] == 101 and isinstance(create[2]["vmid"], int)
    assert all(path.startswith("nodes/pve/lxc/101/firewall") for _, path, _ in firewall)
    assert sleeps == [3.0]  # the task was still running once
    assert result.vmid == 101 and result.remaining == []
    assert "Applying 8 step(s) to CT 101 on node pve:" in messages[1]


def test_a_configured_id_is_used_without_asking_for_one():
    config = parse(ALMA_HCL + "vmid = 205\n")
    plan = build(new_ct_responses(), config)[0]
    responses, api = creation_node(205)
    responses["cluster/nextid"] = forbidden("nextid")  # must not be needed

    result, _, _ = run(plan, api)

    assert api.writes[0][2]["vmid"] == 205 and result.vmid == 205
    assert not any(path == "cluster/nextid" for _, path, _ in api.requests)


def test_failing_to_get_an_id_stops_before_anything_is_written():
    plan = build(new_ct_responses())[0]
    responses = new_ct_responses()
    responses["cluster/nextid"] = forbidden("nextid")
    api = FakeApi(responses)

    with pytest.raises(ApplyError, match="cannot get a free CT ID"):
        run(plan, api)

    assert api.writes == []


def test_an_id_taken_since_the_plan_is_never_overwritten():
    config = parse(ALMA_HCL + "vmid = 205\n")
    plan = build(new_ct_responses(), config)[0]
    responses = new_ct_responses()
    responses["cluster/resources"] = [{"type": "lxc", "vmid": 205, "name": "other", "node": "pve"}]

    for force in (False, True):
        api = FakeApi(dict(responses))
        with pytest.raises(ApplyError, match="ID 205 is now used by lxc 'other'; cannot create"):
            run(plan, api, force=force)
        assert api.writes == []


def test_a_free_id_that_a_virtual_machine_did_not_take_is_fine():
    config = parse(ALMA_HCL + "vmid = 205\n")
    plan = build(new_ct_responses(), config)[0]
    _, api = creation_node(205)

    run(plan, api)

    assert api.writes[0][2]["vmid"] == 205


def test_a_hostname_that_appeared_since_the_plan_is_a_change():
    plan = build(new_ct_responses())[0]
    api = FakeApi(alma_responses())

    with pytest.raises(StateChangedError) as raised:
        run(plan, api)

    assert raised.value.lines == [
        "CT 100 - alma now exists (the plan assumed no CT is named 'alma')"
    ]
    assert api.writes == []


def test_force_asks_which_ct_is_meant_when_the_hostname_appeared():
    plan = build(new_ct_responses())[0]
    asked = []

    def confirm(guest):
        asked.append(guest.vmid)
        return True

    result, _, _ = run(plan, FakeApi(alma_responses()), force=True, confirm=confirm)

    assert asked == [100]
    assert result.replanned and result.executed == 0  # it already matches the configuration


def test_force_stops_if_the_existing_ct_is_not_the_one_meant():
    plan = build(new_ct_responses())[0]

    with pytest.raises(PlanError, match="CT 100 - alma was not confirmed"):
        run(plan, FakeApi(alma_responses()), force=True, confirm=lambda guest: False)


# --- tasks -----------------------------------------------------------------------------


def failing_task(exitstatus: str, log: Any) -> tuple[dict[str, Any], FakeApi]:
    responses, _ = creation_node()
    responses[STATUS] = {"status": "stopped", "exitstatus": exitstatus}
    responses[f"nodes/pve/tasks/{UPID}/log"] = log
    return responses, FakeApi(responses)


def test_a_failed_task_stops_the_apply_and_shows_the_log():
    plan = build(new_ct_responses())[0]
    _, api = failing_task(
        "unable to create CT 101 - boom",
        [{"n": 1, "t": "extracting archive"}, {"n": 2, "t": "tar: error"}],
    )

    with pytest.raises(ApplyError) as raised:
        run(plan, api)

    message = str(raised.value)
    assert "step 1/8 (create the container) failed" in message
    assert "task failed (unable to create CT 101 - boom); last log lines:" in message
    assert "    tar: error" in message
    assert "0 earlier step(s) were applied and are not rolled back" in message
    assert len(api.writes) == 1


def test_a_failed_task_without_a_readable_log():
    plan = build(new_ct_responses())[0]
    _, api = failing_task("failed", forbidden("log"))

    with pytest.raises(ApplyError, match="the task log is not available: 403 Forbidden"):
        run(plan, api)


def test_a_failed_task_with_an_empty_log():
    plan = build(new_ct_responses())[0]
    _, api = failing_task("failed", [])

    with pytest.raises(ApplyError) as raised:
        run(plan, api)

    assert str(raised.value).split("failed:")[1].startswith(" task failed (failed);")
    assert "last log lines" not in str(raised.value)


def test_a_task_that_finishes_with_warnings_succeeded():
    plan = build(new_ct_responses())[0]
    responses, api = creation_node()
    responses[STATUS] = {"status": "stopped", "exitstatus": "WARNINGS: 1"}

    result, _, _ = run(plan, api)

    assert result.executed == 8


def test_a_task_that_never_finishes_times_out():
    plan = build(new_ct_responses())[0]
    responses, api = creation_node()
    responses[STATUS] = {"status": "running"}
    clock = iter(range(0, 10_000, 100))

    with pytest.raises(ApplyError, match="did not finish within 5 seconds"):
        run(plan, api, task_timeout=5, monotonic=lambda: next(clock))


def test_a_task_whose_state_cannot_be_read():
    plan = build(new_ct_responses())[0]
    responses, api = creation_node()
    responses[STATUS] = forbidden("status")

    with pytest.raises(ApplyError, match="cannot read the state of task"):
        run(plan, api)


# --- steps that fail -------------------------------------------------------------------


def test_the_first_failing_step_stops_everything():
    responses = drifted_responses()
    responses["PUT nodes/pve/lxc/100/config"] = ResourceException(500, "Internal Server Error", "boom")
    api = FakeApi(responses)

    with pytest.raises(ApplyError) as raised:
        run(drifted_plan(), api)

    assert "step 1/6 (update the configuration) failed: 500 Internal Server Error: boom" in str(raised.value)
    assert "0 earlier step(s)" in str(raised.value)
    assert len(api.writes) == 1


def test_steps_before_the_failure_are_reported_as_applied():
    responses = drifted_responses()
    responses["PUT nodes/pve/lxc/100/resize"] = requests.ConnectionError("link down")
    api = FakeApi(responses)

    with pytest.raises(ApplyError) as raised:
        run(drifted_plan(), api)

    assert "step 2/6 (grow mp0 to 1G) failed: link down" in str(raised.value)
    assert "1 earlier step(s) were applied and are not rolled back" in str(raised.value)
    assert len(api.writes) == 2


def test_every_http_method_is_used_for_its_step():
    plan = drifted_plan()
    plan = replace(
        plan,
        steps=[
            Step("DELETE", "nodes/pve/lxc/100/firewall/rules/3", {"x": 1}, "delete"),
            Step("POST", "nodes/pve/lxc/100/firewall/rules", {"y": 2}, "post"),
            Step("PUT", "nodes/pve/lxc/100/config", {"z": 3}, "put"),
        ],
    )
    api = converging(drifted_responses(), alma_responses)

    run(plan, api)

    assert api.writes == [
        ("DELETE", "nodes/pve/lxc/100/firewall/rules/3", {"x": 1}),
        ("POST", "nodes/pve/lxc/100/firewall/rules", {"y": 2}),
        ("PUT", "nodes/pve/lxc/100/config", {"z": 3}),
    ]


# --- a plan file is executable data: only this CT may be touched ------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("PUT", "nodes/pve/lxc/999/config"),  # another CT
        ("PUT", "nodes/pve2/lxc/100/config"),  # another node
        ("PUT", "nodes/pve/lxc/100/../999/config"),
        ("POST", "nodes/pve/lxc/100/status/stop"),  # not something a plan does
        ("DELETE", "nodes/pve/lxc/100"),  # destroying the CT
        ("DELETE", "nodes/pve/lxc"),
        ("PUT", "access/users/root@pam"),
        ("PUT", "nodes/pve/lxc/100/config/extra"),
        ("PUT", "/nodes/pve/lxc/100/config"),
    ],
)
def test_steps_outside_the_ct_are_refused_before_anything_runs(method, path):
    plan = replace(
        drifted_plan(),
        steps=[Step("PUT", "nodes/pve/lxc/100/config", {"memory": 1}, "ok"), Step(method, path, {}, "evil")],
    )
    api = FakeApi(drifted_responses())

    with pytest.raises(ApplyError, match="refusing step with an unexpected API path"):
        run(plan, api)

    assert api.writes == []


def test_an_unsupported_method_is_refused():
    plan = replace(drifted_plan(), steps=[Step("GET", "nodes/pve/lxc/100/config", {}, "read")])
    api = FakeApi(drifted_responses())

    with pytest.raises(ApplyError, match="unsupported method 'GET'"):
        run(plan, api)

    assert api.writes == []


def test_a_create_step_for_another_id_is_refused():
    config = parse(ALMA_HCL + "vmid = 205\n")
    plan = build(new_ct_responses(), config)[0]
    steps = [replace(plan.steps[0], params={**plan.steps[0].params, "vmid": 999}), *plan.steps[1:]]
    api = FakeApi(new_ct_responses())

    with pytest.raises(ApplyError, match="would create a different CT ID"):
        run(replace(plan, steps=steps), api)

    assert api.writes == []
