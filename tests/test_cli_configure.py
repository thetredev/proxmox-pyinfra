from pathlib import Path

import pytest
from fake_pve import FakeApi

from proxmox import cli, configure
from proxmox.configure import DEFAULT_WAIT_TIMEOUT, NodeLogin

CT = "nodes/pve/lxc/100"
RUNNING = {
    "cluster/resources": [
        {"type": "lxc", "vmid": 100, "name": "alma", "node": "pve", "status": "running"}
    ],
    f"{CT}/config": {"hostname": "alma", "net0": "name=eth0,bridge=vmbr0,ip=dhcp,type=veth"},
    f"{CT}/interfaces": [{"name": "eth0", "inet": "192.0.2.10/24"}],
}


def parse(*arguments: str):
    return cli.parse_configure_arguments(list(arguments))


# --- the parser -------------------------------------------------------------------------


def test_defaults():
    args = parse("dir")
    assert args.infra_dir == Path("dir")
    assert args.id is None and args.hostname is None and args.address is None
    assert (args.ssh_user, args.ssh_port, args.wait_timeout) == ("root", 22, DEFAULT_WAIT_TIMEOUT)
    assert args.wait_timeout == 300
    assert args.pyinfra_args == []
    assert args.via == "auto"
    assert args.handler is cli.run_configure


def test_all_options():
    args = parse(
        "--hostname", "alma", "--address", "2001:db8::1", "--ssh-user", "admin",
        "--ssh-port", "2222", "--wait-timeout", "0", "dir",
    )
    assert (args.hostname, args.address, args.ssh_user, args.ssh_port, args.wait_timeout) == (
        "alma", "2001:db8::1", "admin", 2222, 0
    )


def test_id_and_hostname_are_mutually_exclusive(capsys):
    with pytest.raises(SystemExit) as exited:
        parse("--id", "100", "--hostname", "alma", "dir")
    assert exited.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--id", "abc", "dir"], "not an integer: 'abc'"),
        (["--id", "99", "dir"], "99 is out of range (100 - 999999999)"),
        (["--id", "1000000000", "dir"], "out of range"),
        (["--ssh-port", "0", "dir"], "0 is out of range (1 - 65535)"),
        (["--ssh-port", "65536", "dir"], "out of range"),
        (["--wait-timeout", "-1", "dir"], "-1 is out of range (>= 0)"),
        (["--wait-timeout", "1.5", "dir"], "not an integer: '1.5'"),
        ([], "the following arguments are required: INFRA_DIR"),
        (["--dry", "dir"], "unrecognized arguments: --dry"),
    ],
)
def test_invalid_arguments(capsys, arguments, message):
    with pytest.raises(SystemExit) as exited:
        parse(*arguments)
    assert exited.value.code == 2
    assert message in capsys.readouterr().err


def test_everything_after_the_first_double_dash_goes_to_pyinfra(monkeypatch):
    seen: list[list[str]] = []
    original = cli.build_configure_parser

    def recording_parser():
        parser = original()
        parse_args = parser.parse_args
        parser.parse_args = lambda arguments: seen.append(list(arguments)) or parse_args(arguments)
        return parser

    monkeypatch.setattr(cli, "build_configure_parser", recording_parser)

    args = parse("--id", "100", "dir", "--", "--dry", "-vv", "--limit", "x")

    assert args.pyinfra_args == ["--dry", "-vv", "--limit", "x"]
    assert seen == [["--id", "100", "dir"]]


def test_a_second_double_dash_stays_in_the_extras():
    assert parse("dir", "--", "-v", "--", "x").pyinfra_args == ["-v", "--", "x"]
    assert parse("dir", "--").pyinfra_args == []


# --- routing and running ----------------------------------------------------------------


@pytest.fixture
def infra(tmp_path: Path) -> Path:
    directory = tmp_path / "infra"
    directory.mkdir()
    (directory / "deploy.py").write_text("", encoding="utf-8")
    return directory


@pytest.fixture
def pve(monkeypatch, pve_env):
    api = FakeApi(RUNNING)
    monkeypatch.setattr(cli, "create_client", lambda config: api)
    return api


@pytest.fixture
def runner(monkeypatch):
    calls: list[tuple[list[str], Path, dict]] = []

    def run(argv, cwd, env):
        calls.append((argv, cwd, dict(env)))
        return run.status

    run.status = 0
    run.calls = calls
    original = configure.configure
    monkeypatch.setattr(
        cli, "configure", lambda **kwargs: original(
            **kwargs, runner=run, probe=no_inventory, ssh_probe=lambda address, port: True
        ),
    )
    return run


def no_inventory(argv, **kwargs):
    raise AssertionError("no inventory file, so no probe")


def test_ct_configure_reaches_run_configure(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "run_configure", lambda args: seen.append(args) or 0)
    assert cli.main(["ct", "configure", "--id", "100", "dir", "--", "--dry"]) == 0
    assert seen[0].pyinfra_args == ["--dry"]


@pytest.mark.parametrize("status", [0, 1, 7])
def test_pyinfra_exit_status_is_returned(pve, runner, infra, status, capsys):
    runner.status = status
    assert cli.main(["ct", "configure", "--id", "100", str(infra), "--", "--dry", "-vv"]) == status

    argv, cwd, env = runner.calls[0]
    assert argv[-2:] == ["--dry", "-vv"]
    assert cwd == infra.resolve()
    assert "PROXMOX_TOKEN_VALUE" not in env
    out = capsys.readouterr().out
    assert "CT 100 - alma is running and online (eth0 192.0.2.10)" in out
    assert "Configuring CT 100 - alma on node pve via 192.0.2.10" in out
    assert pve.writes == []


def test_errors_are_printed_with_their_location(pve, runner, tmp_path, capsys):
    assert cli.main(["ct", "configure", "--id", "100", str(tmp_path / "missing")]) == 1
    err = capsys.readouterr().err
    assert f"error: {tmp_path / 'missing'} is not a directory" in err
    assert "configure.py:" in err
    assert runner.calls == []


def test_plan_errors_are_printed(pve, runner, infra, capsys):
    assert cli.main(["ct", "configure", "--id", "999", str(infra)]) == 1
    err = capsys.readouterr().err
    assert "error: CT 999 does not exist" in err
    assert "  at " in err


def test_run_configure_never_opens_an_ssh_session(pve, runner, infra, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("configure must not use SSH to the node")

    monkeypatch.setattr(cli, "create_shell", refuse)
    assert cli.main(["ct", "configure", "--hostname", "alma", str(infra)]) == 0


def test_run_configure_uses_the_real_configure_function(pve, infra, monkeypatch):
    calls = []
    monkeypatch.setattr(
        cli, "configure", lambda **kwargs: calls.append(kwargs) or 5
    )
    assert cli.main(["ct", "configure", "--id", "100", "--address", "h", str(infra)]) == 5
    kwargs = calls[0]
    assert kwargs["vmid"] == 100 and kwargs["address"] == "h" and kwargs["extra"] == []
    assert kwargs["wait_timeout"] == 300
    kwargs["progress"]("hello")  # prints (flushed) before pyinfra's own output


def test_missing_credentials_are_reported(infra, monkeypatch, capsys):
    for name in ("PROXMOX_HOST", "PROXMOX_USER", "PROXMOX_TOKEN_NAME", "PROXMOX_TOKEN_VALUE"):
        monkeypatch.delenv(name, raising=False)
    assert cli.main(["ct", "configure", "--id", "100", str(infra)]) == 1
    assert "missing required environment variables" in capsys.readouterr().err


def test_a_config_file_named_configure_still_plans(monkeypatch, capsys):
    Path("configure").write_text('hostname = "app"\nostype = "centos"\n', encoding="utf-8")
    assert cli.main(["ct", "./configure", "--json"]) == 0
    assert '"hostname": "app"' in capsys.readouterr().out


def test_the_ct_help_mentions_configure():
    assert "proxmox ct configure" in cli.build_parser()._subparsers._group_actions[0].choices[
        "ct"
    ].description


# --- --via and the node login (pct exec) -------------------------------------------------


def test_via_choices(capsys):
    assert parse("--via", "pct", "dir").via == "pct"
    assert parse("--via", "ssh", "dir").via == "ssh"
    with pytest.raises(SystemExit):
        parse("--via", "telnet", "dir")
    assert "invalid choice: 'telnet'" in capsys.readouterr().err


def test_address_has_no_meaning_with_pct(pve, infra, capsys):
    assert cli.main(["ct", "configure", "--via", "pct", "--address", "h", "--id", "100", str(infra)]) == 1
    assert "error: --address has no meaning with --via pct" in capsys.readouterr().err


def recorded_configure(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "configure", lambda **kwargs: calls.append(kwargs) or 0)
    return calls


def test_the_node_login_comes_from_the_ssh_settings(pve, infra, monkeypatch, tmp_path):
    key = tmp_path / "id.pub"
    key.write_text("ssh-ed25519 AAAA test\n", encoding="utf-8")
    monkeypatch.setenv("PROXMOX_SSH_PUBKEY", str(key))
    monkeypatch.setenv("PROXMOX_SSH_USER", "admin")
    monkeypatch.setenv("PROXMOX_SSH_PORT", "2222")
    calls = recorded_configure(monkeypatch)

    assert cli.main(["ct", "configure", "--via", "pct", "--id", "100", str(infra)]) == 0

    assert calls[0]["via"] == "pct"
    assert calls[0]["node_login"] == NodeLogin("pve.example.invalid", "admin", 2222)


def test_without_ssh_settings_there_is_no_node_login(pve, infra, monkeypatch):
    calls = recorded_configure(monkeypatch)
    assert cli.main(["ct", "configure", "--id", "100", str(infra)]) == 0
    assert calls[0]["via"] == "auto"
    assert calls[0]["node_login"] is None


def test_pct_fallback_without_ssh_settings_is_an_error(pve, infra, monkeypatch, capsys):
    original = configure.configure
    monkeypatch.setattr(
        cli, "configure",
        lambda **kwargs: original(**kwargs, probe=no_inventory, ssh_probe=lambda a, p: False),
    )
    assert cli.main(["ct", "configure", "--id", "100", str(infra)]) == 1
    err = capsys.readouterr().err
    assert "error: pct exec needs an SSH login (as root) to the PVE node" in err
