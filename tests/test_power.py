import pytest
from fake_pve import FakeApi, alma_responses, forbidden
from proxmoxer import ResourceException

from proxmox import cli
from proxmox.apply import ApplyError
from proxmox.ct_state import Guest
from proxmox.power import power_ct

CT = "nodes/pve/lxc/100"
UPID = "UPID:pve:0001A2B3:00C0FFEE:6753A1B2:vzstart:100:root@pam:"


def guest(status="running", kind="lxc"):
    return Guest(vmid=100, name="alma", node="pve", kind=kind, status=status)


def node(status="running", *, lag=0):
    """CT 100; every power task ends at once; the CT needs ``lag`` more reads to settle."""
    responses = alma_responses()
    responses["cluster/resources"][0]["status"] = status
    for action in ("start", "shutdown", "stop", "reboot"):
        responses[f"POST {CT}/status/{action}"] = UPID
    responses[f"nodes/pve/tasks/{UPID}/status"] = {"status": "stopped", "exitstatus": "OK"}
    state = {"now": status, "reads": 0, "pending": None}

    def current(**_):
        if state["pending"] is not None:
            state["reads"] += 1
            if state["reads"] > lag:
                state["now"], state["pending"] = state["pending"], None
                responses["cluster/resources"][0]["status"] = state["now"]
        return {"status": state["now"]}

    responses[f"{CT}/status/current"] = current

    def written(method, path, params):
        target = {"start": "running", "shutdown": "stopped", "stop": "stopped", "reboot": "running"}
        state["pending"] = target[path.rsplit("/", 1)[1]]
        state["reads"] = 0
        if path.endswith("/start"):
            responses["cluster/resources"][0]["status"] = "running"

    return responses, FakeApi(responses, on_write=written)


def run(api, action, current, **options):
    messages: list[str] = []
    power_ct(api, current, action, progress=messages.append, sleep=lambda s: None, **options)
    return messages


@pytest.mark.parametrize(
    ("action", "status", "path"),
    [("shutdown", "running", "shutdown"), ("stop", "running", "stop"), ("start", "stopped", "start")],
)
def test_the_action_is_requested(action, status, path):
    _, api = node(status)
    run(api, action, guest(status))
    assert [(m, p) for m, p, _ in api.writes] == [("POST", f"{CT}/status/{path}")]


def test_restart_reboots_and_waits_until_the_ct_runs_again():
    _, api = node("running", lag=2)
    messages = run(api, "restart", guest())

    assert [(m, p) for m, p, _ in api.writes] == [("POST", f"{CT}/status/reboot")]
    assert messages == ["Restarting CT 100 - alma ...", "CT 100 - alma is running again."]


def test_restart_without_a_task_is_fine():
    responses, api = node("running")
    responses[f"POST {CT}/status/reboot"] = None
    assert run(api, "restart", guest())[-1] == "CT 100 - alma is running again."


def test_restart_needs_a_running_ct():
    _, api = node("stopped")
    with pytest.raises(ApplyError, match="is stopped, not running; start it with: proxmox ct start 100"):
        run(api, "restart", guest("stopped"))
    assert api.writes == []


def test_restart_gives_up_if_the_ct_does_not_run_again():
    responses, api = node("running")
    responses[f"{CT}/status/current"] = {"status": "stopped"}
    clock = iter(range(0, 10000, 50))
    with pytest.raises(ApplyError, match="is stopped 120 seconds after the restart task finished"):
        power_ct(api, guest(), "restart", progress=print, sleep=lambda s: None, monotonic=lambda: next(clock))


def test_restart_reports_an_empty_state():
    responses, api = node("running")
    responses[f"{CT}/status/current"] = None
    clock = iter(range(0, 10000, 50))
    with pytest.raises(ApplyError, match="is not running 120 seconds"):
        power_ct(api, guest(), "restart", progress=print, sleep=lambda s: None, monotonic=lambda: next(clock))


def test_restart_reports_api_errors():
    responses, api = node("running")
    responses[f"POST {CT}/status/reboot"] = ResourceException(500, "Internal Server Error", "busy")
    with pytest.raises(ApplyError, match="restart of CT 100 failed"):
        run(api, "restart", guest())

    responses, api = node("running")
    responses[f"{CT}/status/current"] = forbidden()
    with pytest.raises(ApplyError, match="cannot read the state of CT 100"):
        run(api, "restart", guest())


@pytest.mark.parametrize("action", ["shutdown", "stop"])
def test_a_stopped_ct_is_already_stopped(action):
    _, api = node("stopped")
    assert run(api, action, guest("stopped")) == ["CT 100 - alma is already stopped."]
    assert api.writes == []


def test_a_running_ct_is_already_started():
    _, api = node("running")
    assert run(api, "start", guest()) == ["CT 100 - alma is already running."]
    assert api.writes == []


def test_a_vm_is_never_touched():
    _, api = node()
    with pytest.raises(ApplyError, match="virtual machine"):
        run(api, "stop", guest(kind="qemu"))
    assert api.writes == []


def test_an_unknown_action():
    with pytest.raises(ValueError):
        run(FakeApi({}), "pause", guest())


# --- the commands -------------------------------------------------------------------------


@pytest.fixture
def pve(monkeypatch, pve_env):
    def use(responses_and_api):
        responses, api = responses_and_api
        monkeypatch.setattr(cli, "create_client", lambda config: api)
        return api

    return use


@pytest.mark.parametrize(
    ("command", "status", "path", "expected"),
    [
        ("shutdown", "running", "shutdown", "CT 100 - alma is stopped."),
        ("stop", "running", "stop", "CT 100 - alma is stopped."),
        ("start", "stopped", "start", "CT 100 - alma is running."),
        ("restart", "running", "reboot", "CT 100 - alma is running again."),
    ],
)
def test_the_commands(pve, capsys, command, status, path, expected):
    api = pve(node(status))

    assert cli.main(["ct", command, "100"]) == 0

    assert [p for _, p, _ in api.writes] == [f"{CT}/status/{path}"]
    assert expected in capsys.readouterr().out


def test_an_unknown_ct_is_an_error(pve, capsys):
    pve(node())
    assert cli.main(["ct", "stop", "999"]) == 1
    assert "error: CT 999 does not exist" in capsys.readouterr().err


@pytest.mark.parametrize("argument", ["abc", "99", ""])
def test_the_id_must_be_valid(capsys, argument):
    with pytest.raises(SystemExit):
        cli.main(["ct", "start", argument])
    assert "error" in capsys.readouterr().err


def test_the_id_is_required(capsys):
    with pytest.raises(SystemExit):
        cli.main(["ct", "restart"])
    assert "required: ID" in capsys.readouterr().err


def test_a_config_file_named_like_a_command_is_still_a_file(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "start").write_text('hostname = "app"\nostype = "centos"\n', encoding="utf-8")
    assert cli.main(["ct", "./start", "--json"]) == 0
    assert '"hostname": "app"' in capsys.readouterr().out
