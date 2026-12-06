from types import SimpleNamespace

import pytest
from fake_pve import FakeApi, alma_responses, forbidden
from proxmoxer import ResourceException

from proxmox import cli
from proxmox.apply import ApplyError
from proxmox.config import ConfigError
from proxmox.ct_state import Guest
from proxmox.destroy import destroy_ct, destroy_params, referenced_disks
from proxmox.plan import PlanError

UPID = "UPID:pve:0001A2B3:00C0FFEE:6753A1B2:vzdestroy:100:root@pam:"
STATUS = f"nodes/pve/tasks/{UPID}/status"
CT = "nodes/pve/lxc/100"
STOPPED = Guest(vmid=100, name="alma", node="pve", kind="lxc", status="stopped")


def stopped_node(*, gone: bool = True):
    """A node with the stopped CT 100; destroying it removes it from the cluster resources."""
    responses = alma_responses()
    responses["cluster/resources"][0]["status"] = "stopped"
    responses[f"DELETE {CT}"] = UPID
    responses[STATUS] = {"status": "stopped", "exitstatus": "OK"}

    def after_write(method, path, params):
        if method == "DELETE" and gone:
            responses["cluster/resources"] = []

    return responses, FakeApi(responses, on_write=after_write)


def run(api, guest=STOPPED, *, prune=False):
    messages: list[str] = []
    destroy_ct(api, guest, prune=prune, progress=messages.append, sleep=lambda s: None)
    return messages


# --- the pieces ------------------------------------------------------------------------


def test_the_disks_a_config_references():
    config = {
        "rootfs": "ct:subvol-100-disk-0,size=8G",
        "mp0": "ct:subvol-100-disk-1,mp=/srv,size=1G",
        "mp1": "/srv/media,mp=/mnt/media",  # a bind mount: nothing to destroy
        "unused0": "ct:subvol-100-disk-5",
        "hostname": "alma",
        "net0": "name=eth0",
    }

    assert referenced_disks(config) == [
        ("rootfs", "ct:subvol-100-disk-0"),
        ("mp0", "ct:subvol-100-disk-1"),
        ("unused0", "ct:subvol-100-disk-5"),
    ]


def test_prune_purges_the_job_configurations_and_the_unreferenced_disks():
    assert destroy_params(False) == {"purge": 0, "destroy-unreferenced-disks": 0}
    assert destroy_params(True) == {"purge": 1, "destroy-unreferenced-disks": 1}


# --- destroying ------------------------------------------------------------------------


@pytest.mark.parametrize("prune", [False, True])
def test_a_stopped_ct_is_destroyed_and_the_task_awaited(prune):
    responses, api = stopped_node()
    states = iter([{"status": "running"}, {"status": "stopped", "exitstatus": "OK"}])
    responses[STATUS] = lambda **_: next(states)

    messages = run(api, prune=prune)

    assert api.writes == [("DELETE", CT, destroy_params(prune))]
    assert messages == ["Destroying CT 100 - alma on node pve ...", "CT 100 - alma is destroyed."]


def test_a_destroy_without_a_task_is_fine():
    responses, api = stopped_node()
    responses[f"DELETE {CT}"] = None

    run(api)

    assert len(api.writes) == 1


def test_a_running_ct_is_not_destroyed():
    _, api = stopped_node()
    running = Guest(100, "alma", "pve", "lxc", "running")

    with pytest.raises(ApplyError, match="is running; stop it first"):
        run(api, running)

    assert api.writes == []


def test_a_virtual_machine_is_never_destroyed():
    _, api = stopped_node()

    with pytest.raises(ApplyError, match="is a virtual machine"):
        run(api, Guest(100, "vm", "pve", "qemu", "stopped"))

    assert api.writes == []


def test_a_refused_destroy_is_an_error():
    responses, api = stopped_node()
    responses[f"DELETE {CT}"] = ResourceException(403, "Forbidden", "Permission check failed (/vms/100, VM.Allocate)")

    with pytest.raises(ApplyError, match="destroying CT 100 failed: 403 Forbidden"):
        run(api)


def test_a_failed_task_is_an_error():
    responses, api = stopped_node()
    responses[STATUS] = {"status": "stopped", "exitstatus": "CT is protected"}
    responses[f"nodes/pve/tasks/{UPID}/log"] = [{"t": "protected"}]

    with pytest.raises(ApplyError, match="task failed"):
        run(api)


def test_a_ct_that_is_still_there_afterwards_is_an_error():
    _, api = stopped_node(gone=False)

    with pytest.raises(ApplyError, match="still exists after the destroy task"):
        run(api)


# --- the command -----------------------------------------------------------------------


@pytest.fixture
def pve(monkeypatch, pve_env):
    def use(responses):
        api = FakeApi(responses, on_write=use.after_write)
        monkeypatch.setattr(cli, "create_client", lambda config: api)
        return api

    use.after_write = None
    return use


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "ct.hcl"
    path.write_text('hostname = "alma"\n', encoding="utf-8")
    return str(path)


def destroy_node(pve):
    responses, _ = stopped_node()
    responses["nodes/pve/lxc/100/config"]["unused0"] = "ct:subvol-100-disk-5"
    pve.after_write = lambda method, path, params: responses.update({"cluster/resources": []})
    return responses, pve(responses)


def test_destroy_names_the_disks_and_destroys_the_ct(pve, config, capsys):
    _, api = destroy_node(pve)

    assert cli.main(["ct", "destroy", config, "--yes"]) == 0

    out = capsys.readouterr().out
    assert "CT 100 - alma on node pve (stopped) will be DESTROYED." in out
    for line in ("  rootfs: ct:subvol-100-disk-0", "  mp0: ct:subvol-100-disk-1", "  unused0: ct:subvol-100-disk-5"):
        assert line in out.splitlines()
    assert "left alone (--prune includes them)" in out
    assert api.writes == [("DELETE", CT, {"purge": 0, "destroy-unreferenced-disks": 0})]
    assert "CT 100 - alma is destroyed." in out


def test_prune_is_passed_on(pve, config, capsys):
    _, api = destroy_node(pve)

    assert cli.main(["ct", "destroy", config, "--yes", "--prune"]) == 0

    assert api.writes[0][2] == {"purge": 1, "destroy-unreferenced-disks": 1}
    assert "purged from job configurations" in capsys.readouterr().out


def test_the_id_has_to_be_typed_to_confirm(pve, config, monkeypatch, capsys):
    _, api = destroy_node(pve)
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    answers = iter(["y", "100"])  # the first is for "is this the CT you mean?"
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts.append(prompt) or next(answers))

    assert cli.main(["ct", "destroy", config]) == 0

    assert prompts[-1] == "Type the ID of the CT to confirm (100): "
    assert len(api.writes) == 1


@pytest.mark.parametrize("answer", ["", "106", "alma", "yes"])
def test_a_wrong_id_destroys_nothing(pve, config, monkeypatch, capsys, answer):
    _, api = destroy_node(pve)
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    answers = iter(["y", answer])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    assert cli.main(["ct", "destroy", config]) == 1

    assert "Not confirmed; nothing was destroyed." in capsys.readouterr().err
    assert api.writes == []


def test_without_a_terminal_destroying_needs_yes(pve, config, tmp_path, monkeypatch, capsys):
    _, api = destroy_node(pve)
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: False))

    assert cli.main(["ct", "destroy", config]) == 1  # not even the CT is confirmed
    assert "Cannot ask here; pass --yes" in capsys.readouterr().err

    by_id = tmp_path / "id.hcl"
    by_id.write_text("vmid = 100\n", encoding="utf-8")
    assert cli.main(["ct", "destroy", str(by_id)]) == 1  # the ID is known, but destroying is not confirmed
    assert "cannot ask for the ID here; pass --yes" in capsys.readouterr().err
    assert api.writes == []


def test_a_ct_that_does_not_exist_is_nothing_to_destroy(pve, config, capsys):
    responses = alma_responses()
    responses["cluster/resources"] = []
    api = pve(responses)

    assert cli.main(["ct", "destroy", config, "--yes"]) == 0

    assert "nothing to destroy" in capsys.readouterr().out
    assert api.writes == []


def test_the_vmid_of_the_config_picks_the_ct(pve, tmp_path, capsys):
    _, api = destroy_node(pve)
    path = tmp_path / "id.hcl"
    path.write_text("vmid = 100\n", encoding="utf-8")

    assert cli.main(["ct", "destroy", str(path), "--yes"]) == 0

    assert api.writes[0][1] == CT


def test_a_config_that_names_no_ct_is_an_error(pve, tmp_path, capsys):
    destroy_node(pve)
    path = tmp_path / "empty.hcl"
    path.write_text("", encoding="utf-8")

    assert cli.main(["ct", "destroy", str(path), "--yes"]) == 1

    assert "nothing says which CT is meant" in capsys.readouterr().err


def test_a_ct_on_another_node_than_the_config_says_is_not_destroyed(pve, tmp_path, capsys):
    _, api = destroy_node(pve)
    path = tmp_path / "node.hcl"
    path.write_text('hostname = "alma"\nnode = "elsewhere"\n', encoding="utf-8")

    assert cli.main(["ct", "destroy", str(path), "--yes"]) == 1

    assert "but the configuration says 'elsewhere'" in capsys.readouterr().err
    assert api.writes == []


def test_a_missing_config_file_is_an_error(pve, tmp_path, capsys):
    destroy_node(pve)

    assert cli.main(["ct", "destroy", str(tmp_path / "missing.hcl")]) == 1

    assert "cannot read config file" in capsys.readouterr().err


def test_a_running_ct_is_refused_before_anything_is_asked(pve, config, capsys):
    responses, _ = stopped_node()
    responses["cluster/resources"][0]["status"] = "running"
    api = pve(responses)

    assert cli.main(["ct", "destroy", config, "--yes"]) == 1

    assert "is running; stop it first" in capsys.readouterr().err
    assert api.writes == []


def test_a_config_file_named_destroy_is_still_a_plan(pve, tmp_path, capsys, monkeypatch):
    pve(alma_responses())
    (tmp_path / "destroy").write_text('hostname = "alma"\n', encoding="utf-8")

    assert cli.main(["ct", "./destroy", "--yes"]) in (0, 1)

    assert "Is this the CT you mean?" in capsys.readouterr().out
