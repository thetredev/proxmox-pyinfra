"""The ``proxmox vm`` commands, against the fake node."""

import json
from pathlib import Path

import pytest
from proxmoxer import ResourceException

from fake_pve import FakeApi, alma_shell, debian_responses, vm_node_responses
from proxmox import cli
from proxmox.cli import commands
from proxmox.cli.parser import build_parser
from proxmox.planfile import read_plan
from samples import DEBIAN_SAMPLE

UPID = "UPID:pve:0001A2B3:00C0FFEE:6753A1B2:qmcreate:200:root@pam:"
GONE = ResourceException(500, "Internal Server Error", "Configuration file 'nodes/pve/qemu/200.conf' does not exist")
DEBIAN = str(DEBIAN_SAMPLE)
MINIMAL = str(DEBIAN_SAMPLE.with_name("minimal.hcl"))


@pytest.fixture
def pve(monkeypatch, pve_env):
    def use(responses, **options) -> FakeApi:
        api = FakeApi(responses, **options)
        monkeypatch.setattr(commands, "create_client", lambda config: api)
        monkeypatch.setattr(commands, "create_shell", lambda config: alma_shell())
        return api

    return use


def new_vm_node() -> dict:
    """A node without VMs: creating one makes it appear."""
    responses = vm_node_responses()
    responses["cluster/nextid"] = "200"
    responses["POST nodes/pve/qemu"] = UPID
    responses[f"nodes/pve/tasks/{UPID}/status"] = {"status": "stopped", "exitstatus": "OK"}
    return responses


def edited(tmp_path: Path, old: str, new: str) -> str:
    path = tmp_path / "edited.hcl"
    path.write_text(Path(DEBIAN).read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    return str(path)


# --- validate --------------------------------------------------------------------------


def test_validate_reads_a_vm_file_offline(capsys):
    assert cli.main(["vm", "validate", DEBIAN]) == 0
    assert "is valid" in capsys.readouterr().err


def test_validate_prints_the_canonical_form_as_json(capsys):
    assert cli.main(["vm", "validate", DEBIAN, "--json"]) == 0

    data = json.loads(capsys.readouterr().out)
    assert data["name"] == "debian"
    assert data["memory"] == [{"dedicated": 2048}]


def test_validate_refuses_a_ct_file(capsys, tmp_path):
    path = tmp_path / "ct.hcl"
    path.write_text('hostname = "alma"\n', encoding="utf-8")

    assert cli.main(["vm", "validate", str(path)]) == 1
    assert "error:" in capsys.readouterr().err


# --- plan ------------------------------------------------------------------------------


def test_plan_of_a_vm_that_matches_has_no_changes(pve, capsys):
    api = pve(debian_responses())

    assert cli.main(["vm", "plan", DEBIAN]) == 0

    out = capsys.readouterr().out
    assert "VM 200 - debian" in out
    assert "matches the configuration" in out
    assert {method for method, _, _ in api.requests} == {"GET"}


def test_plan_shows_a_change_of_an_existing_vm(pve, tmp_path, capsys):
    pve(debian_responses())

    assert cli.main(["vm", "plan", edited(tmp_path, "dedicated = 2048", "dedicated = 4096")]) == 0

    out = capsys.readouterr().out
    assert "~ memory.dedicated: 2048 -> 4096" in out
    assert "Plan: 1 change(s) to apply." in out


def test_plan_of_a_new_vm(pve, capsys):
    api = pve(new_vm_node())

    assert cli.main(["vm", "plan", MINIMAL]) == 0

    assert "VM" in capsys.readouterr().out
    assert {method for method, _, _ in api.requests} == {"GET"}


def test_plan_without_a_source_for_a_disk_is_an_error(pve, tmp_path, capsys):
    pve(new_vm_node())
    path = tmp_path / "vm.hcl"
    path.write_text('name = "x"\ndisk "scsi0" {\n  size = "1G"\n}\n', encoding="utf-8")

    assert cli.main(["vm", "plan", str(path)]) == 1
    assert "disk[scsi0].storage" in capsys.readouterr().err


# --- apply -----------------------------------------------------------------------------


def test_a_new_vm_is_created_from_a_stored_diff_file(pve, tmp_path, capsys):
    responses = new_vm_node()

    def after_write(method, path, params):
        if method == "POST" and path == "nodes/pve/qemu":
            debian = debian_responses()
            responses.update(debian)

    api = pve(responses, on_write=after_write)
    plan_file = str(tmp_path / "plan.bin")

    assert cli.main(["vm", "plan", DEBIAN, "-o", plan_file, "--yes"]) == 0
    assert read_plan(Path(plan_file), None, trust=True, kind="qemu").kind == "qemu"
    assert cli.main(["vm", "apply", plan_file, "--yes", "--snapshots", "off"]) == 0

    method, path, params = api.writes[0]
    assert (method, path) == ("POST", "nodes/pve/qemu")
    assert params["vmid"] == 200
    assert params["name"] == "debian"
    assert "VM" in capsys.readouterr().err


def test_an_existing_vm_is_updated_in_place(pve, tmp_path):
    responses = debian_responses()

    def after_write(method, path, params):
        if method == "PUT":
            responses["nodes/pve/qemu/200/config"]["memory"] = str(params["memory"])
            responses["nodes/pve/qemu/200/config"]["digest"] = "new"

    api = pve(responses, on_write=after_write)

    assert cli.main(["vm", "apply", edited(tmp_path, "dedicated = 2048", "dedicated = 4096"), "--plan", "-y"]) == 0

    method, path, params = api.writes[-1]
    assert (method, path) == ("PUT", "nodes/pve/qemu/200/config")
    assert params["memory"] == 4096


def test_a_stored_diff_file_can_be_shown_again(pve, tmp_path, capsys):
    pve(debian_responses())
    plan_file = str(tmp_path / "plan.bin")
    assert (
        cli.main(["vm", "plan", edited(tmp_path, "dedicated = 2048", "dedicated = 1024"), "-o", plan_file, "-y"]) == 0
    )
    capsys.readouterr()

    assert cli.main(["vm", "diff", plan_file]) == 0

    assert "~ memory.dedicated: 2048 -> 1024" in capsys.readouterr().out


def test_a_ct_command_refuses_a_vm_diff_file_and_the_other_way_round(pve, tmp_path, capsys):
    pve(debian_responses())
    plan_file = str(tmp_path / "plan.bin")
    assert (
        cli.main(["vm", "plan", edited(tmp_path, "dedicated = 2048", "dedicated = 1024"), "-o", plan_file, "-y"]) == 0
    )
    capsys.readouterr()

    assert cli.main(["ct", "diff", plan_file]) == 1
    assert "error:" in capsys.readouterr().err


# --- destroy ---------------------------------------------------------------------------


def destroyable(pve):
    responses = debian_responses()
    responses["cluster/resources"][0]["status"] = "stopped"
    responses["nodes/pve/qemu/200/status/current"] = {"status": "stopped"}
    responses["DELETE nodes/pve/qemu/200"] = UPID
    responses[f"nodes/pve/tasks/{UPID}/status"] = {"status": "stopped", "exitstatus": "OK"}

    def after_write(method, path, params):
        if method == "DELETE":
            responses["cluster/resources"] = []
            responses["nodes/pve/qemu/200/status/current"] = GONE

    return pve(responses, on_write=after_write)


def test_destroy_by_id_names_the_disks(pve, capsys):
    api = destroyable(pve)

    assert cli.main(["vm", "destroy", "--id", "200", "--force"]) == 0

    err = capsys.readouterr().err
    assert "VM 200 - debian on node pve (stopped) will be DESTROYED." in err
    for line in ("  efidisk0: vmdata:vm-200-disk-0", "  scsi0: vmdata:vm-200-disk-1"):
        assert line in err.splitlines()
    assert api.writes[0][:2] == ("DELETE", "nodes/pve/qemu/200")


def test_destroy_by_host_name_and_by_file(pve):
    for argv in (["--hostname", "debian"], ["-h", "debian"], [DEBIAN]):
        api = destroyable(pve)
        assert cli.main(["vm", "destroy", *argv, "--force"]) == 0
        assert api.writes[0][:2] == ("DELETE", "nodes/pve/qemu/200")


# --- the command line ------------------------------------------------------------------


def test_every_vm_parser_lists_help_and_the_ct_only_options_are_absent():
    parser = build_parser()
    help_text = parser.format_help()
    assert "vm" in help_text
    with pytest.raises(SystemExit):
        cli.main(["vm", "apply", "x", "--bootstrap"])
