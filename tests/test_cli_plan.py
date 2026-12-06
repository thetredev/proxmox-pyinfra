import json
from types import SimpleNamespace

import pytest
from fake_pve import FakeApi, alma_responses, forbidden
from plan_samples import drifted_responses, new_ct_responses
from samples import ALMALINUX_SAMPLE

from proxmox import cli
from proxmox.plan_model import ACTION_NONE, ACTION_UPDATE
from proxmox.planfile import read_plan

CONFIG = str(ALMALINUX_SAMPLE)


@pytest.fixture
def pve(monkeypatch, pve_env):
    """Make the CLI talk to a fake node; returns a function that sets what the node looks like."""

    def use(responses) -> FakeApi:
        api = FakeApi(dict(responses))
        monkeypatch.setattr(cli, "create_client", lambda config: api)
        return api

    return use


def interactive(monkeypatch, answer: str, questions: list[str] | None = None) -> None:
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))

    def fake_input(prompt: str) -> str:
        if questions is not None:
            questions.append(prompt)
        return answer

    monkeypatch.setattr("builtins.input", fake_input)


# --- the default: a dry-run plan -------------------------------------------------------


def test_plan_prints_the_diff_and_changes_nothing(pve, capsys):
    api = pve(drifted_responses())

    assert cli.main(["ct", CONFIG, "--yes"]) == 0

    out = capsys.readouterr().out
    assert "will be updated in place" in out
    assert "~ memory.dedicated: 256 -> 512" in out
    assert out.rstrip().endswith("Plan: 11 change(s) to apply.")
    assert {method for method, _, _ in api.requests} == {"GET"}


def test_plan_of_a_matching_ct_exits_zero(pve, capsys):
    pve(alma_responses())

    assert cli.main(["ct", CONFIG, "--yes"]) == 0

    assert "Plan: no changes needed." in capsys.readouterr().out


def test_plan_of_a_new_ct(pve, capsys):
    pve(new_ct_responses())

    assert cli.main(["ct", CONFIG]) == 0

    out = capsys.readouterr().out
    assert 'CT "alma" does not exist yet' in out
    assert "Plan: 1 CT to create" in out


def test_plan_with_a_failed_check_exits_with_an_error_status(pve, capsys):
    responses = new_ct_responses()
    responses["nodes/pve/storage/local/content"] = []
    pve(responses)

    assert cli.main(["ct", CONFIG]) == 1

    out = capsys.readouterr().out
    assert "[FAILED] ostemplate:" in out
    assert "Plan: cannot be applied" in out


def test_plan_reports_api_errors(pve, capsys):
    responses = alma_responses()
    responses["cluster/resources"] = forbidden("resources")
    pve(responses)

    assert cli.main(["ct", CONFIG]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: 403 Forbidden" in captured.err


def test_plan_needs_the_pve_credentials(monkeypatch, capsys):
    for name in ("PROXMOX_HOST", "PROXMOX_USER", "PROXMOX_TOKEN_NAME", "PROXMOX_TOKEN_VALUE"):
        monkeypatch.delenv(name, raising=False)

    assert cli.main(["ct", CONFIG]) == 1

    assert "missing required environment variables" in capsys.readouterr().err


def test_the_json_flag_does_not_talk_to_the_node(pve, capsys):
    api = pve(alma_responses())

    assert cli.main(["ct", CONFIG, "--json"]) == 0

    assert json.loads(capsys.readouterr().out)["hostname"] == "alma"
    assert api.requests == []


# --- which CT is meant -----------------------------------------------------------------


def test_the_user_is_asked_whether_the_existing_ct_is_meant(pve, monkeypatch, capsys):
    pve(alma_responses())
    questions: list[str] = []
    interactive(monkeypatch, "y", questions)

    assert cli.main(["ct", CONFIG]) == 0

    assert questions == [
        "A CT named 'alma' already exists: CT 100 - alma (node pve). Is this the CT you mean? [y/N] "
    ]
    assert "matches the configuration" in capsys.readouterr().out


@pytest.mark.parametrize("answer", ["n", "N", "", "no", "maybe"])
def test_declining_stops_the_plan(pve, monkeypatch, capsys, answer):
    pve(alma_responses())
    interactive(monkeypatch, answer)

    assert cli.main(["ct", CONFIG]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "CT 100 - alma was not confirmed" in captured.err


def test_yes_confirms_without_asking(pve, capsys):
    pve(alma_responses())

    assert cli.main(["ct", CONFIG, "--yes"]) == 0

    assert "Is this the CT you mean? yes (--yes)" in capsys.readouterr().out


def test_without_a_terminal_the_user_must_pass_yes(pve, capsys):
    pve(alma_responses())

    assert cli.main(["ct", CONFIG]) == 1

    err = capsys.readouterr().err
    assert "Cannot ask here; pass --yes to confirm, or set vmid in the configuration" in err


def test_a_new_ct_asks_nothing(pve, monkeypatch, capsys):
    pve(new_ct_responses())
    interactive(monkeypatch, "n")

    assert cli.main(["ct", CONFIG]) == 0


# --- --store ---------------------------------------------------------------------------


def test_store_saves_the_plan_instead_of_printing_the_diff(pve, tmp_path, capsys):
    pve(drifted_responses())
    path = tmp_path / "plan.bin"

    assert cli.main(["ct", CONFIG, "--yes", "--store", str(path)]) == 0

    out = capsys.readouterr().out
    assert "Changes:" not in out and "~ memory" not in out
    assert "CT 100 - alma on node pve will be updated in place." in out
    assert "Plan: 11 change(s) to apply." in out
    assert out.rstrip().endswith(f"Plan saved to {path}")

    plan = read_plan(path)
    assert plan.action == ACTION_UPDATE
    assert (plan.vmid, plan.node, plan.hostname) == (100, "pve", "alma")
    assert plan.config_file == CONFIG
    assert len(plan.changes) == 11
    assert [step.method for step in plan.steps][0] == "PUT"


def test_store_of_a_matching_ct_stores_an_empty_plan(pve, tmp_path, capsys):
    pve(alma_responses())
    path = tmp_path / "plan.bin"

    assert cli.main(["ct", CONFIG, "--yes", "--store", str(path)]) == 0

    plan = read_plan(path)
    assert plan.action == ACTION_NONE and plan.steps == []
    assert "Plan: no changes needed." in capsys.readouterr().out


def test_store_contains_everything_needed_to_apply_later(pve, tmp_path):
    pve(drifted_responses())
    path = tmp_path / "plan.bin"
    cli.main(["ct", CONFIG, "--yes", "--store", str(path)])

    plan = read_plan(path)

    assert plan.desired["hostname"] == "alma"
    assert plan.prior is not None and plan.prior_digest and plan.api_digest == "cfg-digest-1"
    assert plan.steps[0].params["digest"] == "cfg-digest-1"
    assert plan.config_sha256 and len(plan.config_sha256) == 64


def test_a_plan_that_cannot_be_applied_is_not_stored(pve, tmp_path, capsys):
    responses = new_ct_responses()
    responses["nodes/pve/storage/local/content"] = []
    pve(responses)
    path = tmp_path / "plan.bin"

    assert cli.main(["ct", CONFIG, "--store", str(path)]) == 1

    captured = capsys.readouterr()
    assert "[FAILED] ostemplate:" in captured.out  # the diff is shown so the problem is visible
    assert "not storing a plan that cannot be applied" in captured.err
    assert not path.exists()


def test_store_reports_an_unwritable_location(pve, tmp_path, capsys):
    pve(alma_responses())

    assert cli.main(["ct", CONFIG, "--yes", "--store", str(tmp_path / "missing" / "plan.bin")]) == 1

    assert "cannot write plan file" in capsys.readouterr().err


# --- --apply and --force ---------------------------------------------------------------


def stored_plan(pve, tmp_path):
    pve(drifted_responses())
    path = tmp_path / "plan.bin"
    cli.main(["ct", CONFIG, "--yes", "--store", str(path)])
    return path


def test_apply_reads_the_plan_but_is_not_implemented_yet(pve, tmp_path, capsys):
    path = stored_plan(pve, tmp_path)
    capsys.readouterr()

    assert cli.main(["ct", "--apply", str(path)]) == 1

    err = capsys.readouterr().err
    assert "is a valid plan for CT 'alma' (6 step(s))" in err
    assert "not implemented yet" in err


def test_apply_rejects_a_missing_or_foreign_plan_file(tmp_path, capsys):
    assert cli.main(["ct", "--apply", str(tmp_path / "missing.bin")]) == 1
    assert "cannot read plan file" in capsys.readouterr().err

    (tmp_path / "other").write_text("not a plan")
    assert cli.main(["ct", "--apply", str(tmp_path / "other")]) == 1
    assert "not a plan file" in capsys.readouterr().err


def test_apply_takes_a_plan_not_a_configuration(tmp_path, capsys):
    assert cli.main(["ct", CONFIG, "--apply", str(tmp_path / "plan.bin")]) == 1

    assert "--apply takes a plan file, not a configuration file" in capsys.readouterr().err


def test_apply_cannot_be_combined_with_store(tmp_path, capsys):
    argv = ["ct", "--apply", str(tmp_path / "a.bin"), "--store", str(tmp_path / "b.bin")]

    assert cli.main(argv) == 1

    assert "--store cannot be combined with --apply" in capsys.readouterr().err


def test_force_only_makes_sense_with_apply(capsys):
    assert cli.main(["ct", CONFIG, "--force"]) == 1

    assert "--force only works together with --apply" in capsys.readouterr().err


def test_plan_prints_no_color_into_a_pipe(pve, capsys):
    pve(drifted_responses())

    assert cli.main(["ct", CONFIG, "--yes"]) == 0

    out = capsys.readouterr().out
    assert "requires reboot" in out
    assert "\033[" not in out


@pytest.mark.parametrize(("tty", "no_color", "expected"), [(True, None, True), (True, "1", False), (False, None, False)])
def test_use_color(monkeypatch, tty, no_color, expected):
    monkeypatch.setattr(cli.sys, "stdout", SimpleNamespace(isatty=lambda: tty))
    if no_color is None:
        monkeypatch.delenv("NO_COLOR", raising=False)
    else:
        monkeypatch.setenv("NO_COLOR", no_color)

    assert cli.use_color() is expected


def test_plan_colors_the_reboot_note_when_color_is_on(pve, monkeypatch, capsys):
    pve(drifted_responses())
    monkeypatch.setattr(cli, "use_color", lambda: True)

    assert cli.main(["ct", CONFIG, "--yes"]) == 0

    assert "\033[38;5;208m[requires reboot]\033[0m" in capsys.readouterr().out
