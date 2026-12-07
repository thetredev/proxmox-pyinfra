"""Running commands on the node over SSH, for what the Proxmox API cannot do.

That is: reading and writing the raw ``lxc.*`` and ``devN`` lines of a CT's config file (see
``ct_raw``), the ``bootstrap`` scripts (``pct mount``, ``systemd-nspawn``, ``pct exec``) and the
internet check (``ping`` inside the CT). The login uses the key from ``PROXMOX_SSH_PUBKEY``: the
public key file picks the matching private key from the SSH agent, so no private key is read from
disk or stored here. The node's host key must already be in ``~/.ssh/known_hosts``; an unknown
host is refused instead of trusted.

Every command runs in its own SSH channel. Data the command needs (a script, a config file) is
sent on its standard input, never as an argument: arguments are visible to every user of the node
(``ps``) and limited in size. Standard output and error are read as they arrive, both at once,
so a chatty command cannot block on a full channel, and every command has a timeout.

The connection is made when the first command runs.
"""

import base64
import hashlib
import logging
import shlex
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

import paramiko
from proxmoxer.backends.ssh_paramiko import SshParamikoSession

from proxmox.config import SshConfig
from proxmox.ct_raw import conf_path
from proxmox.plan_model import CHECK_FAILED, CHECK_OK, Check
from proxmox.report import Output

log = logging.getLogger(__name__)

CONNECT_TIMEOUT = 10  # seconds
LOCK_TIMEOUT = 10  # seconds to wait for Proxmox's own lock on the CT config
DEFAULT_TIMEOUT = 120.0  # seconds a command may take, unless the caller says otherwise
READ_INTERVAL = 0.05  # seconds between looks at a channel that has nothing to read
_CHUNK = 32768

# Arguments: the config file, the lock file, the digest the file must have. The new content comes
# on standard input. Refuses to write if the file changed since it was read (Proxmox and this tool
# take the same lock). Like Proxmox's own file_set_contents, the new content goes to a temporary
# file next to the config, which then replaces it: a failure halfway leaves the old file intact.
WRITE_SCRIPT = """\
set -eu
mkdir -p "$(dirname "$2")"
exec 9>"$2"
timeout {timeout} flock 9 || {{ echo "cannot lock the CT config" >&2; exit 4; }}
[ "$(sha256sum "$1" | cut -d' ' -f1)" = "$3" ] || {{ echo "the CT config changed" >&2; exit 3; }}
tmp="$1.tmp.$$"
trap 'rm -f "$tmp"' EXIT
cat > "$tmp"
mv -f "$tmp" "$1"
"""
EXIT_CHANGED = 3

# A shell script for ``sh -e -c`` that runs the script it reads from standard input. The script is
# read completely first, so a command in it that reads standard input gets end-of-file instead of
# the rest of the script; it is never an argument (see the module docstring).
STDIN_SCRIPT = 'script=$(cat)\neval "$script"\n'


def _real_sleep(seconds: float) -> None:
    time.sleep(seconds)  # looked up when called: the test suite replaces time.sleep


class ShellError(Exception):
    """A command on the node could not be run, or failed."""


class PublicKeySession(SshParamikoSession):
    """proxmoxer's paramiko session, logging in with the agent key that matches a public key."""

    def __init__(self, host: str, user: str, public_key: Path, port: int, timeout: int):
        self.public_key_file = public_key
        super().__init__(host, user, port=port, timeout=timeout)  # connects

    def _connect(self) -> paramiko.SSHClient:
        client = paramiko.SSHClient()
        client.load_system_host_keys()
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        agent = paramiko.Agent()
        try:
            # The key signs the login through the agent, so the agent stays open until connected.
            client.connect(
                self.host,
                username=self.user,
                pkey=self._agent_key(agent),
                allow_agent=False,
                look_for_keys=False,
                timeout=self.timeout,
                port=self.port,
            )
        finally:
            agent.close()
        return client

    def _agent_key(self, agent: paramiko.Agent) -> paramiko.AgentKey:
        try:
            fields = self.public_key_file.read_text(encoding="utf-8").split()
            wanted = base64.b64decode(fields[1], validate=True)
        except (OSError, IndexError, ValueError) as exc:
            raise ShellError(f"{self.public_key_file} is not an OpenSSH public key file") from exc
        for key in agent.get_keys():
            if key.asbytes() == wanted:
                return key
        raise ShellError(
            f"the SSH agent has no private key for {self.public_key_file}; load it with ssh-add (is SSH_AUTH_SOCK set?)"
        )

    def run(
        self,
        command: list[str],
        *,
        stdin: bytes | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        on_output: Output | None = None,
        sleep: Callable[[float], None] = _real_sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> tuple[str, str, int]:
        """Run a command; returns its output, error output and exit status.

        ``stdin`` is sent to the command, then its standard input is closed (also without
        ``stdin``, so nothing waits for input). ``on_output`` gets every line of output as it
        arrives. A command that runs longer than ``timeout`` seconds (None: no limit) is
        abandoned with a ShellError; it may still run on the node.
        """
        transport = self.ssh_client.get_transport()
        if transport is None:
            raise paramiko.SSHException("the connection is closed")
        channel = transport.open_session()
        try:
            channel.settimeout(timeout)
            channel.exec_command(shlex.join(command))
            if stdin:
                channel.sendall(stdin)
            channel.shutdown_write()
            return _collect(channel, command, timeout, on_output, sleep, monotonic)
        finally:
            channel.close()


def _collect(
    channel: Any,
    command: list[str],
    timeout: float | None,
    on_output: Output | None,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> tuple[str, str, int]:
    """Read both streams of ``channel`` until the command has exited and everything is read."""
    streams = {"stdout": _Stream(on_output), "stderr": _Stream(on_output)}
    deadline = None if timeout is None else monotonic() + timeout
    while True:
        # Looked at before reading: the exit status arrives after all output, so once it is
        # there, a read that finds nothing means everything has been read.
        exited = channel.exit_status_ready()
        busy = False
        if channel.recv_ready():
            streams["stdout"].feed(channel.recv(_CHUNK))
            busy = True
        if channel.recv_stderr_ready():
            streams["stderr"].feed(channel.recv_stderr(_CHUNK))
            busy = True
        if exited and not busy:
            break
        if deadline is not None and monotonic() >= deadline:
            raise ShellError(f"{_short(command)} did not finish within {timeout:g} seconds; it was abandoned")
        if not busy:
            sleep(READ_INTERVAL)
    return streams["stdout"].text(), streams["stderr"].text(), channel.recv_exit_status()


class _Stream:
    """The output of one stream, collected; complete lines go to ``on_output`` as they arrive."""

    def __init__(self, on_output: Output | None) -> None:
        self._data = bytearray()
        self._on_output = on_output
        self._sent = 0  # bytes already passed on as lines

    def feed(self, data: bytes) -> None:
        self._data += data
        if self._on_output is None:
            return
        end = self._data.rfind(b"\n") + 1
        if end > self._sent:
            # split at newlines only: a "\r" (a progress bar) stays part of its line
            for line in self._data[self._sent : end - 1].decode("utf-8", "replace").split("\n"):
                self._on_output(line)
            self._sent = end

    def text(self) -> str:
        if self._on_output is not None and self._sent < len(self._data):
            self._on_output(self._data[self._sent :].decode("utf-8", "replace"))
            self._sent = len(self._data)
        return self._data.decode("utf-8", "replace")


def _short(command: list[str]) -> str:
    text = shlex.join(command)
    return f"`{text}`" if len(text) <= 80 else f"`{text[:77]}...`"


class Session(Protocol):
    """What ``NodeShell`` runs commands with (``PublicKeySession``; a fake in tests)."""

    def run(
        self,
        command: list[str],
        *,
        stdin: bytes | None = ...,
        timeout: float | None = ...,
        on_output: Output | None = ...,
    ) -> tuple[str, str, int]: ...


Connect = Callable[[SshConfig], Session]


def connect_with_public_key(config: SshConfig) -> PublicKeySession:
    return PublicKeySession(config.host, config.user, config.public_key, config.port, CONNECT_TIMEOUT)


class NodeShell:
    """Reads and writes CT config files on the node as the configured SSH user (root)."""

    def __init__(self, config: SshConfig, connect: Connect = connect_with_public_key) -> None:
        self._config = config
        self._connect = connect
        self._session: Session | None = None

    def run(
        self,
        command: list[str],
        *,
        stdin: bytes | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        on_output: Output | None = None,
    ) -> tuple[str, str, int]:
        """Run a command on the node; arguments are quoted, never interpreted by a shell.

        See ``PublicKeySession.run`` for ``stdin``, ``timeout`` and ``on_output``.
        """
        started = time.monotonic()
        try:
            if self._session is None:
                self._session = self._connect(self._config)
            result = self._session.run(command, stdin=stdin, timeout=timeout, on_output=on_output)
        except (paramiko.SSHException, OSError, EOFError) as exc:
            self._session = None
            raise ShellError(
                f"SSH to {self._config.user}@{self._config.host}:{self._config.port} failed: {exc}"
            ) from exc
        log.debug(
            "ssh %s%s: exit status %d (%.2f s)",
            shlex.join(command),
            f" <{len(stdin)} bytes>" if stdin else "",
            result[2],
            time.monotonic() - started,
        )
        return result

    def check(self) -> Check:
        """Whether the node can be reached and the user may change CT configs (root)."""
        subject = "lxc"
        try:
            stdout, _, status = self.run(["id", "-u"])
        except ShellError as exc:
            return Check(subject, CHECK_FAILED, str(exc))
        where = f"{self._config.user}@{self._config.host}"
        if status != 0 or stdout.strip() != "0":
            return Check(subject, CHECK_FAILED, f"{where} must be root to edit CT configs over SSH")
        return Check(subject, CHECK_OK, f"raw LXC options are written over SSH as {where}")

    def read_ct_config(self, node: str, vmid: int) -> str:
        path = conf_path(node, vmid)
        stdout, stderr, status = self.run(["cat", path])
        if status != 0:
            raise ShellError(f"cannot read {path}: {stderr.strip() or f'exit status {status}'}")
        return stdout

    def write_ct_config(self, node: str, vmid: int, previous: str, text: str) -> None:
        """Replace the config file, but only if it still has the content ``previous``."""
        path = conf_path(node, vmid)
        digest = hashlib.sha256(previous.encode("utf-8")).hexdigest()
        lock = f"/run/lock/lxc/pve-config-{vmid}.lock"
        script = WRITE_SCRIPT.format(timeout=LOCK_TIMEOUT)
        _, stderr, status = self.run(["sh", "-c", script, "sh", path, lock, digest], stdin=text.encode("utf-8"))
        if status == EXIT_CHANGED:
            raise ShellError(f"{path} changed while it was being updated; nothing was written")
        if status != 0:
            raise ShellError(f"cannot write {path}: {stderr.strip() or f'exit status {status}'}")


def create_shell(ssh: SshConfig | None) -> NodeShell | None:
    """A shell on the node with the SSH login (``Settings.ssh``), or None if none is configured."""
    return NodeShell(ssh) if ssh else None
