"""The command line against the Proxmox lab VM (``pytest --end-to-end``; see AGENTS.md: developers only)."""

import json
import re

import pytest

from e2e_cts import ct_definition
from proxmox import cli

# TLS is never verified in these tests (like curl -k), so urllib3 warns on every request
pytestmark = pytest.mark.filterwarnings("ignore::urllib3.exceptions.InsecureRequestWarning")

VMID = 9100


def test_the_lab_reports_its_version(lab_env, capsys):
    assert cli.main(["pve", "version"]) == 0

    assert re.fullmatch(r"\d+\.\d+.*", capsys.readouterr().out.strip())


def test_the_containers_of_the_lab_are_listed_as_json(lab_env, capsys):
    assert cli.main(["ct", "list", "--json"]) == 0

    assert isinstance(json.loads(capsys.readouterr().out), list)


def test_check_passes_with_the_api_and_ssh_login(lab_ssh_env, capsys):
    assert cli.main(["check"]) == 0


def test_a_plan_with_a_missing_template_fails_its_check(lab_env, tmp_path, capsys):
    config = ct_definition(tmp_path / "missing.hcl", "local:vztmpl/does-not-exist.tar.xz", "local")

    assert cli.main(["ct", "plan", str(config), "--yes"]) == 1  # the plan was made from the live node

    assert "[FAILED]" in capsys.readouterr().out


def test_a_container_is_created_listed_and_destroyed(cts, capsys, software):
    if software:  # every CT takes minutes there; test_lab_command_paths creates, lists and plans one again too
        pytest.skip("without KVM: test_lab_command_paths covers creating, listing and planning a CT")
    status, config = cts.create(VMID)
    assert status == 0
    capsys.readouterr()

    assert cli.main(["ct", "list", "--json"]) == 0
    assert VMID in [row["id"] for row in json.loads(capsys.readouterr().out)]
    assert cli.main(["ct", "plan", str(config), "--yes"]) == 0  # nothing left to change
