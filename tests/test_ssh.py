import base64
import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace

import paramiko
import pytest

from proxmox import ssh
from proxmox.config import PveConfig, SshConfig
from proxmox.plan_model import CHECK_FAILED, CHECK_OK
from proxmox.ssh import NodeShell, PublicKeySession, ShellError

PUBLIC_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl a@b"
BLOB = base64.b64decode(PUBLIC_KEY.split()[1])


@pytest.fixture
def pubkey(tmp_path: Path) -> Path:
    path = tmp_path / "id_ed25519.pub"
    path.write_text(PUBLIC_KEY + "\n", encoding="utf-8")
    return path


@pytest.fixture
def ssh_config(pubkey: Path) -> SshConfig:
    return SshConfig(host="pve.example.invalid", user="root", port=22, public_key=pubkey)


class FakeAgentKey:
    def __init__(self, blob: bytes) -> None:
        self._blob = blob

    def asbytes(self) -> bytes:
        return self._blob


class FakeAgent:
    keys: list[FakeAgentKey] = []
    closed = 0
    open_now = 0

    def __init__(self):
        type(self).open_now += 1

    def get_keys(self):
        return tuple(self.keys)

    def close(self):
        type(self).closed += 1
        type(self).open_now -= 1


class FakeChannel:
    def __init__(self, stdout: bytes, stderr: bytes, status: int) -> None:
        self._stdout, self._stderr, self._status = stdout, stderr, status
        self.command = None

    def exec_command(self, command):
        self.command = command

    def makefile(self, mode, size):
        return SimpleNamespace(read=lambda: self._stdout)

    def makefile_stderr(self, mode, size):
        return SimpleNamespace(read=lambda: self._stderr)

    def recv_exit_status(self):
        return self._status


class FakeSshClient:
    instances: list["FakeSshClient"] = []
    connect_error: Exception | None = None
    reply = (b"ok\n", b"", 0)

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []
        self.channels: list[FakeChannel] = []
        type(self).instances.append(self)

    def load_system_host_keys(self):
        self.calls.append(("load_system_host_keys", (), {}))

    def set_missing_host_key_policy(self, policy):
        self.calls.append(("policy", (policy,), {}))

    def connect(self, *args, **kwargs):
        # logging in signs through the agent, so it must still be open (the key uses it)
        assert FakeAgent.open_now == 1, "the SSH agent was closed before the login"
        if self.connect_error:
            raise self.connect_error
        self.calls.append(("connect", args, kwargs))

    def get_transport(self):
        return SimpleNamespace(open_session=self._open)

    def _open(self):
        channel = FakeChannel(*self.reply)
        self.channels.append(channel)
        return channel


@pytest.fixture
def fake_paramiko(monkeypatch):
    FakeSshClient.instances = []
    FakeSshClient.connect_error = None
    FakeSshClient.reply = (b"ok\n", b"", 0)
    FakeAgent.keys = [FakeAgentKey(b"another key"), FakeAgentKey(BLOB)]
    FakeAgent.closed = 0
    FakeAgent.open_now = 0
    monkeypatch.setattr(ssh.paramiko, "SSHClient", FakeSshClient)
    monkeypatch.setattr(ssh.paramiko, "Agent", FakeAgent)
    return FakeSshClient


# --- the login -------------------------------------------------------------------------


def test_the_session_logs_in_with_the_agent_key_of_the_public_key(fake_paramiko, pubkey):
    PublicKeySession("pve.example.invalid", "root", pubkey, 2222, 7)

    (client,) = fake_paramiko.instances
    names = [name for name, _, _ in client.calls]
    assert names == ["load_system_host_keys", "policy", "connect"]
    assert isinstance(client.calls[1][1][0], paramiko.RejectPolicy)  # unknown hosts are refused
    _, args, kwargs = client.calls[2]
    assert args == ("pve.example.invalid",)
    assert kwargs["username"] == "root" and kwargs["port"] == 2222 and kwargs["timeout"] == 7
    assert kwargs["pkey"].asbytes() == BLOB
    assert kwargs["allow_agent"] is False and kwargs["look_for_keys"] is False
    assert FakeAgent.closed == 1


def test_a_key_that_the_agent_does_not_have_is_an_error(fake_paramiko, pubkey):
    FakeAgent.keys = [FakeAgentKey(b"another key")]

    with pytest.raises(ShellError, match=r"agent has no private key for .*id_ed25519\.pub.*ssh-add"):
        PublicKeySession("pve.example.invalid", "root", pubkey, 22, 5)

    assert FakeAgent.closed == 1


@pytest.mark.parametrize("content", ["", "ssh-ed25519\n", "ssh-ed25519 not-base64!!\n"])
def test_a_file_that_is_not_a_public_key_is_an_error(fake_paramiko, tmp_path, content):
    path = tmp_path / "key.pub"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ShellError, match="is not an OpenSSH public key file"):
        PublicKeySession("pve.example.invalid", "root", path, 22, 5)


def test_a_missing_public_key_file_is_an_error(fake_paramiko, tmp_path):
    with pytest.raises(ShellError, match="is not an OpenSSH public key file"):
        PublicKeySession("pve.example.invalid", "root", tmp_path / "missing.pub", 22, 5)


def test_a_command_is_quoted_and_its_result_returned(fake_paramiko, pubkey):
    fake_paramiko.reply = (b"out\n", b"err\n", 3)
    session = PublicKeySession("pve.example.invalid", "root", pubkey, 22, 5)

    result = session.run(["printf", "%s", "a b'c"])

    assert result == ("out\n", "err\n", 3)
    assert fake_paramiko.instances[0].channels[0].command == "printf %s 'a b'\"'\"'c'"


# --- the shell -------------------------------------------------------------------------


class FakeSession:
    """What ``connect`` returns: answers commands from a script of (stdout, stderr, status)."""

    def __init__(self, *replies: tuple[str, str, int]) -> None:
        self.replies = list(replies)
        self.commands: list[list[str]] = []

    def run(self, command):
        self.commands.append(command)
        return self.replies.pop(0)


def shell_with(session: FakeSession, config: SshConfig) -> tuple[NodeShell, list[SshConfig]]:
    connections: list[SshConfig] = []

    def connect(used: SshConfig) -> FakeSession:
        connections.append(used)
        return session

    return NodeShell(config, connect), connections


def test_the_connection_is_made_once_and_only_when_needed(ssh_config):
    session = FakeSession(("a", "", 0), ("b", "", 0))
    shell, connections = shell_with(session, ssh_config)
    assert connections == []

    assert shell.run(["echo", "a"])[0] == "a"
    assert shell.run(["echo", "b"])[0] == "b"

    assert connections == [ssh_config]


@pytest.mark.parametrize("error", [paramiko.SSHException("bad host key"), OSError("no route"), EOFError()])
def test_connection_errors_are_shell_errors_and_the_next_call_reconnects(ssh_config, error):
    attempts = []

    def connect(config):
        attempts.append(config)
        if len(attempts) == 1:
            raise error
        return FakeSession(("ok", "", 0))

    shell = NodeShell(ssh_config, connect)

    with pytest.raises(ShellError, match=r"SSH to root@pve\.example\.invalid:22 failed"):
        shell.run(["true"])
    assert shell.run(["true"])[0] == "ok"
    assert len(attempts) == 2


def test_a_dropped_connection_is_a_shell_error(ssh_config):
    class Broken(FakeSession):
        def run(self, command):
            raise paramiko.SSHException("session closed")

    shell, _ = shell_with(Broken(), ssh_config)

    with pytest.raises(ShellError, match="session closed"):
        shell.run(["true"])


def test_check_passes_for_root(ssh_config):
    shell, _ = shell_with(FakeSession(("0\n", "", 0)), ssh_config)

    check = shell.check()

    assert (check.subject, check.status) == ("lxc", CHECK_OK)
    assert "over SSH as root@pve.example.invalid" in check.detail


@pytest.mark.parametrize("reply", [("1000\n", "", 0), ("", "id: oops", 1)])
def test_check_fails_for_anyone_but_root(ssh_config, reply):
    shell, _ = shell_with(FakeSession(reply), ssh_config)

    check = shell.check()

    assert check.status == CHECK_FAILED
    assert "must be root to edit CT configs over SSH" in check.detail


def test_check_fails_when_the_node_cannot_be_reached(ssh_config):
    def connect(config):
        raise OSError("connection refused")

    check = NodeShell(ssh_config, connect).check()

    assert check.status == CHECK_FAILED and "connection refused" in check.detail


def test_reading_a_ct_config(ssh_config):
    session = FakeSession(("arch: amd64\n", "", 0))
    shell, _ = shell_with(session, ssh_config)

    assert shell.read_ct_config("pve", 100) == "arch: amd64\n"
    assert session.commands == [["cat", "/etc/pve/nodes/pve/lxc/100.conf"]]


def test_a_ct_config_that_cannot_be_read_is_an_error(ssh_config):
    shell, _ = shell_with(FakeSession(("", "cat: No such file or directory\n", 1)), ssh_config)

    with pytest.raises(ShellError, match=r"cannot read /etc/pve/nodes/pve/lxc/100\.conf: cat: No such"):
        shell.read_ct_config("pve", 100)


def test_writing_a_ct_config_sends_the_digest_of_what_was_read(ssh_config):
    session = FakeSession(("", "", 0))
    shell, _ = shell_with(session, ssh_config)

    shell.write_ct_config("pve", 100, "old\n", "new\n")

    (command,) = session.commands
    assert command[:3] == ["sh", "-c", ssh.WRITE_SCRIPT.format(timeout=ssh.LOCK_TIMEOUT)]
    assert command[3:] == [
        "sh",
        "/etc/pve/nodes/pve/lxc/100.conf",
        "/run/lock/lxc/pve-config-100.lock",
        hashlib.sha256(b"old\n").hexdigest(),
        "new\n",
    ]


def test_a_config_that_changed_is_reported_as_such(ssh_config):
    shell, _ = shell_with(FakeSession(("", "the CT config changed\n", ssh.EXIT_CHANGED)), ssh_config)

    with pytest.raises(ShellError, match="changed while it was being updated; nothing was written"):
        shell.write_ct_config("pve", 100, "old", "new")


def test_a_failing_write_is_an_error(ssh_config):
    shell, _ = shell_with(FakeSession(("", "cannot lock the CT config\n", 4)), ssh_config)

    with pytest.raises(ShellError, match="cannot write .*100.conf: cannot lock the CT config"):
        shell.write_ct_config("pve", 100, "old", "new")


def test_a_failing_write_without_a_message_shows_the_status(ssh_config):
    shell, _ = shell_with(FakeSession(("", "", 9)), ssh_config)

    with pytest.raises(ShellError, match="exit status 9"):
        shell.write_ct_config("pve", 100, "old", "new")


# --- the script that writes the file (run for real, on temporary files) -----------------


def run_script(tmp_path: Path, conf: Path, expected: str, text: str) -> subprocess.CompletedProcess:
    digest = hashlib.sha256(expected.encode()).hexdigest()
    lock = tmp_path / "locks" / "pve-config-100.lock"
    script = ssh.WRITE_SCRIPT.format(timeout=1)
    return subprocess.run(
        ["sh", "-c", script, "sh", str(conf), str(lock), digest, text],
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_script_replaces_a_file_that_is_as_expected(tmp_path):
    conf = tmp_path / "100.conf"
    conf.write_text("a: 1\n\n", encoding="utf-8")

    result = run_script(tmp_path, conf, "a: 1\n\n", "a: 1\nlxc.x: $y 'z' \"q\"\n\n")

    assert result.returncode == 0, result.stderr
    assert conf.read_text(encoding="utf-8") == "a: 1\nlxc.x: $y 'z' \"q\"\n\n"
    assert (tmp_path / "locks" / "pve-config-100.lock").exists()


def test_the_script_refuses_a_file_that_changed(tmp_path):
    conf = tmp_path / "100.conf"
    conf.write_text("someone else was here\n", encoding="utf-8")

    result = run_script(tmp_path, conf, "a: 1\n", "new\n")

    assert result.returncode == ssh.EXIT_CHANGED
    assert "the CT config changed" in result.stderr
    assert conf.read_text(encoding="utf-8") == "someone else was here\n"


def test_the_script_does_not_wait_forever_for_the_lock(tmp_path):
    conf = tmp_path / "100.conf"
    conf.write_text("a: 1\n", encoding="utf-8")
    lock = tmp_path / "locks" / "pve-config-100.lock"
    lock.parent.mkdir()
    holder = subprocess.Popen(["flock", str(lock), "sleep", "5"])
    try:
        while not lock.exists():
            pass
        result = run_script(tmp_path, conf, "a: 1\n", "new\n")
    finally:
        holder.kill()
        holder.wait()

    assert result.returncode == 4 and "cannot lock" in result.stderr
    assert conf.read_text(encoding="utf-8") == "a: 1\n"


# --- from the environment --------------------------------------------------------------


def test_create_shell_is_none_without_a_public_key(pve_env):
    assert ssh.create_shell(PveConfig.from_env()) is None


def test_create_shell_uses_the_configured_login(pve_env, pubkey, monkeypatch):
    monkeypatch.setenv("PROXMOX_SSH_PUBKEY", str(pubkey))

    shell = ssh.create_shell(PveConfig.from_env())

    assert isinstance(shell, NodeShell)
    assert shell._config == SshConfig(host="pve.example.invalid", user="root", port=22, public_key=pubkey)


def test_connect_with_public_key_uses_the_login(fake_paramiko, ssh_config):
    session = ssh.connect_with_public_key(SshConfig(host="h", user="admin", port=2200, public_key=ssh_config.public_key))

    assert isinstance(session, PublicKeySession)
    _, args, kwargs = fake_paramiko.instances[0].calls[-1]
    assert args == ("h",) and kwargs["username"] == "admin" and kwargs["port"] == 2200
    assert kwargs["timeout"] == ssh.CONNECT_TIMEOUT


def test_the_agent_is_closed_after_the_login_even_if_it_fails(fake_paramiko, pubkey):
    fake_paramiko.connect_error = paramiko.AuthenticationException("denied")

    with pytest.raises(paramiko.AuthenticationException):
        PublicKeySession("pve.example.invalid", "root", pubkey, 22, 5)

    assert FakeAgent.closed == 1 and FakeAgent.open_now == 0
