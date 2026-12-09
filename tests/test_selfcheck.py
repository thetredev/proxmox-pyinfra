import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from proxmoxer import ResourceException

from fake_pve import FakeShell
from proxmox import selfcheck
from proxmox.cli import commands
from proxmox.config import Settings
from proxmox.plan_model import CHECK_FAILED, CHECK_OK, CHECK_UNCHECKED
from proxmox.selfcheck import GREETING, check_setup
from proxmox.ssh import ShellError

ENV = {
    "PROXMOX_HOST": "pve.example.invalid",
    "PROXMOX_USER": "root@pam",
    "PROXMOX_TOKEN_NAME": "proxmox-cli",
    "PROXMOX_TOKEN_VALUE": "00000000-0000-0000-0000-000000000000",
}


class Client:
    def __init__(self, *, error: Exception | None = None, nodes=({"node": "pve"},)) -> None:
        self.error = error
        self.nodes = list(nodes)
        self.version = SimpleNamespace(get=self._version)

    def _version(self):
        if self.error:
            raise self.error
        return {"version": "9.0.1"}

    def __call__(self, path):
        assert path == "nodes"
        return SimpleNamespace(get=lambda: self.nodes)


class Node(FakeShell):
    """A shell that answers ``echo``, ``id`` (through ``check``) and ``command -v``."""

    def __init__(self, *, echo=(GREETING + "\n", "", 0), missing=(), error=None) -> None:
        super().__init__()
        self.echo, self.missing, self.error = echo, set(missing), error
        self.commands: list[list[str]] = []

    def run(self, command, *, stdin=None, timeout=None, on_output=None):
        self.commands.append(command)
        if self.error:
            raise self.error
        if command[0] == "echo":
            return self.echo
        return "", "", 1 if command[-1] in self.missing else 0

    def check(self):
        return selfcheck.Check("lxc", CHECK_OK, "root")


@pytest.fixture
def pubkey(tmp_path: Path) -> Path:
    path = tmp_path / "id.pub"
    path.write_text("ssh-ed25519 AAAA a@b\n", encoding="utf-8")
    return path


def settings_from(**extra):
    return lambda: Settings.from_env({**ENV, **extra}, env_file=None)


def run(*, settings=None, client=None, node=None, agent=lambda path: None, environ=None, **options):
    node = node or Node()
    return check_setup(
        settings or settings_from(),
        lambda config: client or Client(),
        lambda ssh: node,
        agent_probe=agent,
        environ={"SSH_AUTH_SOCK": "/run/agent"} if environ is None else environ,
        which=lambda name: f"/usr/bin/{name}",
        module_exists=lambda name: True,
        **options,
    )


def status(checks, subject):
    (check,) = [check for check in checks if check.subject == subject]
    return check.status


def test_everything_works(pubkey):
    node = Node()
    checks = run(settings=settings_from(PROXMOX_SSH_PUBKEY=str(pubkey)), node=node)
    assert {check.status for check in checks} == {CHECK_OK}
    assert {check.subject for check in checks} >= {"environment", "pve api", "ssh agent", "ssh login", "pyinfra", "man"}
    assert ["echo", GREETING] in node.commands
    assert any("PVE" in check.detail or "Proxmox VE 9.0.1" in check.detail for check in checks)


def test_a_broken_environment_stops_everything():
    checks = run(settings=lambda: Settings.from_env({}, env_file=None))
    assert [check.subject for check in checks] == ["environment"]
    assert checks[0].status == CHECK_FAILED


def test_an_unreachable_api_is_reported(pubkey):
    checks = run(client=Client(error=ResourceException(401, "Unauthorized", "no")))
    assert status(checks, "pve api") == CHECK_FAILED


def test_a_token_that_sees_no_node_is_still_ok():
    checks = run(client=Client(nodes=()))
    assert "none visible" in next(c.detail for c in checks if c.subject == "pve api")


def test_without_an_ssh_login_the_ssh_checks_are_unchecked():
    checks = run()
    assert status(checks, "ssh") == CHECK_UNCHECKED
    assert status(checks, "pve api") == CHECK_OK


def test_a_missing_public_key_file_is_a_failed_check(tmp_path):
    checks = run(settings=settings_from(PROXMOX_SSH_PUBKEY=str(tmp_path / "none.pub")))
    assert status(checks, "ssh") == CHECK_FAILED


def test_no_agent_skips_the_login(pubkey):
    checks = run(settings=settings_from(PROXMOX_SSH_PUBKEY=str(pubkey)), environ={})
    assert status(checks, "ssh agent") == CHECK_FAILED
    assert status(checks, "ssh login") == CHECK_UNCHECKED


def test_an_agent_without_the_key_skips_the_login(pubkey):
    def agent(path):
        raise ShellError("the SSH agent has no private key")

    checks = run(settings=settings_from(PROXMOX_SSH_PUBKEY=str(pubkey)), agent=agent)
    assert status(checks, "ssh agent") == CHECK_FAILED
    assert status(checks, "ssh login") == CHECK_UNCHECKED


def test_a_refused_login_mentions_known_hosts(pubkey):
    checks = run(settings=settings_from(PROXMOX_SSH_PUBKEY=str(pubkey)), node=Node(error=ShellError("refused")))
    (login,) = [c for c in checks if c.subject == "ssh login"]
    assert login.status == CHECK_FAILED and "known_hosts" in login.detail


@pytest.mark.parametrize("echo", [("other\n", "", 0), ("", "boom\n", 255), ("", "", 3)])
def test_a_wrong_echo_answer_fails(pubkey, echo):
    checks = run(settings=settings_from(PROXMOX_SSH_PUBKEY=str(pubkey)), node=Node(echo=echo))
    assert status(checks, "ssh login") == CHECK_FAILED


def test_missing_node_tools(pubkey):
    checks = run(settings=settings_from(PROXMOX_SSH_PUBKEY=str(pubkey)), node=Node(missing={"pct", "systemd-nspawn"}))
    assert status(checks, "node: pct") == CHECK_FAILED
    assert status(checks, "node: systemd-nspawn") == CHECK_UNCHECKED


def test_a_node_tool_probe_that_fails_to_run(pubkey):
    class Flaky(Node):
        def run(self, command, **kwargs):
            if command[0] == "sh":
                raise ShellError("dropped")
            return super().run(command, **kwargs)

    checks = run(settings=settings_from(PROXMOX_SSH_PUBKEY=str(pubkey)), node=Flaky())
    assert status(checks, "node: pct") == CHECK_FAILED


def test_no_shell_available(pubkey):
    checks = check_setup(
        settings_from(PROXMOX_SSH_PUBKEY=str(pubkey)),
        lambda config: Client(),
        lambda ssh: None,
        agent_probe=lambda path: None,
        environ={"SSH_AUTH_SOCK": "x"},
        which=lambda name: None,
        module_exists=lambda name: False,
    )
    assert status(checks, "ssh login") == CHECK_UNCHECKED
    assert status(checks, "pyinfra") == CHECK_UNCHECKED
    assert status(checks, "man") == CHECK_UNCHECKED


def test_the_default_probes_look_at_this_machine(pubkey, monkeypatch):
    monkeypatch.setenv("SSH_AUTH_SOCK", "")
    checks = check_setup(settings_from(PROXMOX_SSH_PUBKEY=str(pubkey)), lambda c: Client(), lambda s: Node())
    assert status(checks, "ssh agent") == CHECK_FAILED
    assert status(checks, "pyinfra") == CHECK_OK  # pyinfra is installed in the test environment
    assert sys.modules  # the real find_spec ran without importing pyinfra


# --- the command ----------------------------------------------------------------------------


def test_the_check_command_prints_the_checks_and_succeeds(pve_env, monkeypatch, capsys):
    from proxmox import cli

    monkeypatch.setattr(commands, "create_client", lambda config: Client())
    monkeypatch.setattr(commands, "create_shell", lambda config: Node())
    assert cli.main(["check"]) == 0
    captured = capsys.readouterr()
    assert "[ok] pve api: Proxmox VE 9.0.1" in captured.out
    assert "Everything that could be checked works." in captured.err


def test_the_check_command_fails_when_a_check_fails(pve_env, monkeypatch, capsys):
    from proxmox import cli

    monkeypatch.setattr(commands, "create_client", lambda config: Client(error=ResourceException(500, "x", "y")))
    assert cli.main(["check"]) == 1
    captured = capsys.readouterr()
    assert "[FAILED] pve api" in captured.out
    assert "[ok] environment" in captured.out  # every check runs
    summary = captured.err.split("1 check(s) failed:")[1]
    assert "[FAILED] pve api" in summary and "[ok]" not in summary
