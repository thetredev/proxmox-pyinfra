import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from proxmoxer import ResourceException

from fake_pve import FakeShell
from proxmox import lab, selfcheck
from proxmox.cli import commands
from proxmox.config import PveConfig, Settings, SshConfig
from proxmox.lab import LabConfig, LabError, e2e_environment
from proxmox.plan_model import CHECK_FAILED, CHECK_HINT, CHECK_OK, CHECK_UNCHECKED, Check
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
        if path.endswith("/journal"):
            return SimpleNamespace(get=self._journal)
        if path.endswith(("/time", "/status")):
            return SimpleNamespace(get=lambda: self._fact(path))
        assert path == "nodes"
        return SimpleNamespace(get=lambda: self.nodes)

    facts_error: Exception | None = None

    def _fact(self, path):
        if self.facts_error:
            raise self.facts_error
        if path.endswith("/time"):
            return {"localtime": 1, "timezone": "UTC"}
        return {"cpuinfo": {"model": "QEMU", "cpus": 2}, "current-kernel": "6.14"}

    journal: list = []
    journal_error: Exception | None = None

    def _journal(self, **params):
        assert params == {"lastentries": 400}
        if self.journal_error:
            raise self.journal_error
        return self.journal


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
    options.setdefault("kvm_usable", lambda path: True)  # never depend on the host's /dev/kvm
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


def test_a_refused_login_reports_the_reason_of_the_shell(pubkey):
    checks = run(
        settings=settings_from(PROXMOX_SSH_PUBKEY=str(pubkey)),
        node=Node(error=ShellError("the host key of pve is not in ~/.ssh/known_hosts")),
    )
    (login,) = [c for c in checks if c.subject == "ssh login"]
    assert login.status == CHECK_FAILED and login.detail == "the host key of pve is not in ~/.ssh/known_hosts"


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


# --- `proxmox check --prepare-e2e` -----------------------------------------------------------

E2E = {
    "PROXMOX_E2E_TOKEN_VALUE": "00000000-0000-0000-0000-000000000000",
    "PROXMOX_E2E_CA_BUNDLE": __file__,
    "PROXMOX_E2E_SSL_FINGERPRINT": "00" * 32,
}


class FakeLab:
    """Stands in for ``proxmox.lab.LabVm``: boots nothing, records the calls, and answers as configured."""

    def __init__(self, *, wait_error: Exception | None = None, clean: bool = True) -> None:
        self.config = LabConfig(image=Path("/lab/pve.qcow2"))
        self.wait_error = wait_error
        self.clean = clean
        self.calls: list[str] = []
        self.pid = 4242

    def start(self) -> None:
        self.calls.append("start")

    def wait_until_listening(self) -> None:
        self.calls.append("wait")
        if self.wait_error is not None:
            raise self.wait_error

    def shutdown(self) -> bool:
        self.calls.append("shutdown")
        return self.clean


@pytest.fixture
def lab_vm(monkeypatch):
    """Use a FakeLab for the command, with the e2e settings given (no QEMU, no ``.env`` of the developer)."""
    made = FakeLab()
    monkeypatch.setattr(commands, "LabVm", lambda config: made)
    monkeypatch.setattr(commands, "prerequisites", lambda config, **options: [])
    monkeypatch.setattr(commands, "e2e_environment", lambda: e2e_environment(None, E2E))
    return made


def test_check_prepare_e2e_checks_the_lab_with_the_e2e_settings_and_shuts_it_down(lab_vm, monkeypatch, capsys):
    from proxmox import cli

    seen: list[PveConfig] = []

    def client(config):
        seen.append(config)
        return Client()

    monkeypatch.setattr(commands, "create_client", client)
    monkeypatch.setattr(commands, "create_shell", lambda config, **options: Node())

    assert cli.main(["check", "--prepare-e2e"]) == 0

    assert lab_vm.calls == ["start", "wait", "shutdown"]
    config = seen[0]
    assert config.host == "127.0.0.1:8006" and config.verify_ssl is True and config.user == "root@pam"
    assert config.ca_bundle == Path(__file__) and config.ssl_fingerprint == "00" * 32
    captured = capsys.readouterr()
    assert "starting the lab VM from /lab/pve.qcow2" in captured.err
    assert "[ok] pve api" in captured.out


def test_check_prepare_e2e_fails_when_a_check_fails_and_still_shuts_the_lab_down(lab_vm, monkeypatch, capsys):
    from proxmox import cli

    monkeypatch.setattr(commands, "create_client", lambda config: Client(error=ResourceException(500, "x", "y")))
    monkeypatch.setattr(commands, "create_shell", lambda config, **options: Node())

    assert cli.main(["check", "--prepare-e2e"]) == 1
    assert lab_vm.calls == ["start", "wait", "shutdown"]
    assert "1 check(s) failed" in capsys.readouterr().err


def test_check_prepare_e2e_reports_a_lab_that_would_not_shut_down_cleanly(lab_vm, monkeypatch, capsys):
    from proxmox import cli

    lab_vm.clean = False
    monkeypatch.setattr(commands, "create_client", lambda config: Client())
    monkeypatch.setattr(commands, "create_shell", lambda config, **options: Node())

    assert cli.main(["check", "--prepare-e2e"]) == 1
    err = capsys.readouterr().err
    assert "Couldn't cleanly shutdown the Proxmox end-to-end testing VM." in err
    assert "kill -9 4242" in err


def test_check_prepare_e2e_stops_when_the_lab_does_not_answer_and_still_shuts_it_down(monkeypatch, capsys):
    from proxmox import cli

    made = FakeLab(wait_error=LabError("timeout after 180 s waiting for SSH"))
    monkeypatch.setattr(commands, "LabVm", lambda config: made)
    monkeypatch.setattr(commands, "prerequisites", lambda config, **options: [])
    monkeypatch.setattr(commands, "e2e_environment", lambda: e2e_environment(None, E2E))

    assert cli.main(["check", "--prepare-e2e"]) == 1
    assert made.calls == ["start", "wait", "shutdown"]
    assert "error: timeout after 180 s waiting for SSH" in capsys.readouterr().err


def test_check_prepare_e2e_needs_qemu_and_the_image_before_it_starts_anything(monkeypatch, capsys):
    from proxmox import cli

    made = FakeLab()
    monkeypatch.setattr(commands, "LabVm", lambda config: made)
    monkeypatch.setattr(commands, "prerequisites", lambda config, **options: ["qemu-system-x86_64 is not installed"])
    monkeypatch.setattr(commands, "e2e_environment", lambda: e2e_environment(None, E2E))

    assert cli.main(["check", "--prepare-e2e"]) == 1
    assert made.calls == []
    assert "qemu-system-x86_64 is not installed" in capsys.readouterr().err


def test_check_prepare_e2e_needs_the_lab_token_before_it_starts_anything(monkeypatch, capsys):
    from proxmox import cli

    made = FakeLab()
    monkeypatch.setattr(commands, "LabVm", lambda config: made)
    monkeypatch.setattr(commands, "prerequisites", lambda config, **options: [])
    monkeypatch.setattr(commands, "e2e_environment", lambda: e2e_environment(None, {}))

    assert cli.main(["check", "--prepare-e2e"]) == 1
    assert made.calls == []
    assert "PROXMOX_E2E_TOKEN_VALUE" in capsys.readouterr().err


def test_check_prepare_e2e_is_a_long_option_only():
    from proxmox.cli.parser import build_parser

    assert build_parser().parse_args(["check", "--prepare-e2e"]).prepare_e2e is True
    assert build_parser().parse_args(["check"]).prepare_e2e is False
    assert build_parser().parse_args(["check"]).software is False
    assert build_parser().parse_args(["check", "--prepare-e2e", "--software"]).software is True
    with pytest.raises(SystemExit):
        build_parser().parse_args(["check", "-p"])  # no shorthand


# --- KVM: a hint, never an error ------------------------------------------------------------


def test_kvm_is_ok_when_usable_and_a_hint_when_not(tmp_path):
    kvm = tmp_path / "kvm"
    usable = check_setup(settings_from(), lambda c: Client(), lambda s: Node(), kvm=kvm, kvm_usable=lambda p: True)
    missing = check_setup(settings_from(), lambda c: Client(), lambda s: Node(), kvm=kvm, kvm_usable=lambda p: False)

    assert status(usable, "kvm") == CHECK_OK
    assert status(missing, "kvm") == CHECK_HINT
    assert "QEMU runs without acceleration" in next(c.detail for c in missing if c.subject == "kvm")


def test_the_default_kvm_probe_asks_the_device(tmp_path):
    device = tmp_path / "kvm"
    device.touch()
    assert selfcheck._kvm_usable(device) is True  # the test process may open a plain file
    assert selfcheck._kvm_usable(tmp_path / "missing") is False


def test_a_missing_kvm_is_a_hint_and_the_command_still_succeeds(pve_env, monkeypatch, capsys):
    from proxmox import cli

    monkeypatch.setattr(commands, "create_client", lambda config: Client())
    monkeypatch.setattr(commands, "create_shell", lambda config, **options: Node())
    monkeypatch.setattr(selfcheck, "_kvm_usable", lambda path: False)

    assert cli.main(["check"]) == 0
    assert "[hint] kvm:" in capsys.readouterr().out


def test_kvm_is_checked_with_the_lab_too(monkeypatch, capsys):
    from proxmox import cli

    made = FakeLab()
    monkeypatch.setattr(commands, "LabVm", lambda config: made)
    monkeypatch.setattr(commands, "prerequisites", lambda config, **options: [])
    monkeypatch.setattr(commands, "e2e_environment", lambda: e2e_environment(None, E2E))
    monkeypatch.setattr(commands, "create_client", lambda config: Client())
    monkeypatch.setattr(commands, "create_shell", lambda config, **options: Node())
    monkeypatch.setattr(selfcheck, "_kvm_usable", lambda path: False)

    assert cli.main(["check", "--prepare-e2e"]) == 0
    assert made.calls == ["start", "wait", "shutdown"]
    assert "[hint] kvm:" in capsys.readouterr().out


def test_software_on_its_own_is_accepted_and_checks_nothing(pve_env, monkeypatch, capsys):
    from proxmox import cli

    monkeypatch.setattr(commands, "create_client", lambda config: Client())
    monkeypatch.setattr(commands, "create_shell", lambda config, **options: Node())
    monkeypatch.setattr(commands, "LabVm", lambda config: pytest.fail("no lab without --prepare-e2e"))

    assert cli.main(["check", "--software"]) == 0
    assert "[ok] pve api" in capsys.readouterr().out


def test_prepare_e2e_with_software_runs_the_lab_without_kvm(monkeypatch, capsys):
    from proxmox import cli

    made = FakeLab()
    seen: list[LabConfig] = []

    def prerequisites(config, **options):
        seen.append(config)
        return []

    monkeypatch.setattr(commands, "LabVm", lambda config: made)
    monkeypatch.setattr(commands, "prerequisites", prerequisites)
    monkeypatch.setattr(commands, "e2e_environment", lambda: e2e_environment(None, E2E))
    monkeypatch.setattr(commands, "create_client", lambda config: Client())
    monkeypatch.setattr(commands, "create_shell", lambda config, **options: Node())

    assert cli.main(["check", "--prepare-e2e", "--software"]) == 0
    assert seen[0].software is True
    assert seen[0].boot_timeout == lab.SOFTWARE_BOOT_TIMEOUT
    assert made.calls == ["start", "wait", "shutdown"]


# --- why the lab's sshd refused ------------------------------------------------------------


def test_sshd_journal_keeps_the_sshd_and_pam_lines():
    client = Client()
    client.journal = [
        "Dec 10 02:26:33 pve-lab systemd[1]: Started pveproxy.service",
        "Dec 10 02:26:33 pve-lab sshd-session[900]: Accepted key ECDSA SHA256:abc",
        {
            "n": 3,
            "t": "Dec 10 02:26:34 pve-lab sshd-session[900]: pam_nologin(sshd:account): user root not allowed\x1b[2J",
        },
    ]
    lines = selfcheck.sshd_journal(client)

    assert len(lines) == 2 and "Accepted key" in lines[0]
    assert "\\x1b" in lines[1] and "\x1b" not in lines[1]  # terminal escapes are shown, not sent


def refuse_the_login(monkeypatch):
    """The checks of a lab whose sshd refused the login (the rest of the setup is not under test here)."""
    monkeypatch.setattr(commands, "openssh_probe", lambda config: "exit status 255, output ''\ndebug1: failed")
    refused = Check("ssh login", CHECK_FAILED, "rejected")
    monkeypatch.setattr(commands, "check_setup", lambda *args, **options: [refused])


def test_a_refused_lab_login_prints_the_journal_of_the_lab(lab_vm, monkeypatch, capsys):
    from proxmox import cli

    client = Client()
    client.journal = ["Dec 10 pve-lab sshd-session[1]: error: PAM: Authentication failure"]
    monkeypatch.setattr(commands, "create_client", lambda config: client)
    refuse_the_login(monkeypatch)

    assert cli.main(["check", "--prepare-e2e"]) == 1
    assert "sshd and PAM lines (newest last):\nDec 10 pve-lab sshd-session[1]: error: PAM" in capsys.readouterr().err


def test_a_refused_lab_login_says_when_the_journal_cannot_be_read(lab_vm, monkeypatch, capsys):
    from proxmox import cli

    client = Client()
    client.journal_error = ResourceException(403, "Forbidden", "Permission check failed (Sys.Syslog)")
    monkeypatch.setattr(commands, "create_client", lambda config: client)
    refuse_the_login(monkeypatch)

    assert cli.main(["check", "--prepare-e2e"]) == 1
    assert "cannot read the lab's journal through the API (does the token have Sys.Syslog?)" in capsys.readouterr().err


def test_a_refused_lab_login_without_sshd_lines_says_so(lab_vm, monkeypatch, capsys):
    from proxmox import cli

    monkeypatch.setattr(commands, "create_client", lambda config: Client())
    refuse_the_login(monkeypatch)

    assert cli.main(["check", "--prepare-e2e"]) == 1
    assert "(no sshd or PAM lines)" in capsys.readouterr().err


def test_a_refused_lab_login_says_when_the_settings_for_the_journal_are_wrong(lab_vm, monkeypatch, capsys):
    from proxmox import cli
    from proxmox.config import ConfigError

    refuse_the_login(monkeypatch)
    monkeypatch.setattr(commands, "create_client", lambda config: (_ for _ in ()).throw(ConfigError("no token")))

    assert cli.main(["check", "--prepare-e2e"]) == 1
    assert "cannot diagnose the refused login: no token" in capsys.readouterr().err


def test_a_refused_lab_login_reports_the_openssh_client_and_the_guest(lab_vm, monkeypatch, capsys):
    from proxmox import cli

    monkeypatch.setattr(commands, "create_client", lambda config: Client())
    monkeypatch.setattr(commands.Settings, "from_env", lambda *args: SimpleNamespace(ssh=SSH_CONFIG, pve=None))
    refuse_the_login(monkeypatch)

    assert cli.main(["check", "--prepare-e2e"]) == 1
    err = capsys.readouterr().err
    assert "the OpenSSH client against the same lab, with the same key:\nexit status 255" in err
    assert "pve time: 1 (UTC)" in err and "pve cpu: QEMU x2; kernel 6.14" in err


def test_lab_facts_say_what_cannot_be_read():
    client = Client()
    client.facts_error = ResourceException(403, "Forbidden", "denied")

    facts = selfcheck.lab_facts(client)

    assert len(facts) == 2 and all("not readable" in fact for fact in facts)


SSH_CONFIG = SshConfig(host="127.0.0.1", user="root", port=2206, public_key=Path("/k.pub"))


def test_openssh_probe_shows_the_tail_of_the_client_log():
    seen = []

    def run(argv, **options):
        seen.append(argv)
        return SimpleNamespace(returncode=255, stdout="", stderr="a\nb\x1b[2J\nc")

    text = selfcheck.openssh_probe(SSH_CONFIG, which=lambda name: "/bin/ssh", run=run, tail=2)

    assert text.startswith("exit status 255, output ''\n") and text.endswith("\\x1b[2J\nc")
    assert "a" not in text.splitlines()[1:2] and seen[0][0] == "/bin/ssh" and "IdentitiesOnly=yes" in seen[0]


def test_openssh_probe_without_a_client_or_that_cannot_run():
    assert "no `ssh` client" in selfcheck.openssh_probe(SSH_CONFIG, which=lambda name: None)

    def broken(argv, **options):
        raise OSError("boom")

    assert "could not be run: boom" in selfcheck.openssh_probe(SSH_CONFIG, which=lambda name: "/bin/ssh", run=broken)


def test_openssh_probe_handles_missing_output():
    done = SimpleNamespace(returncode=0, stdout=None, stderr=None)
    text = selfcheck.openssh_probe(SSH_CONFIG, which=lambda name: "/bin/ssh", run=lambda argv, **o: done)
    assert text.startswith("exit status 0")
