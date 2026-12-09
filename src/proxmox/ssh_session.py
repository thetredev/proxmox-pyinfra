"""The SSH login to the node and running one command in its own channel (see ``proxmox.ssh``).

A separate module so that paramiko is only imported when a command actually runs on the node:
``proxmox.ssh`` imports this module lazily.
"""

import base64
import shlex
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import paramiko
from proxmoxer.backends.ssh_paramiko import SshParamikoSession

from proxmox.config import SshConfig
from proxmox.report import Output
from proxmox.ssh import CONNECT_TIMEOUT, DEFAULT_TIMEOUT, READ_INTERVAL, ShellError

_CHUNK = 32768


def _real_sleep(seconds: float) -> None:
    time.sleep(seconds)  # looked up when called: the test suite replaces time.sleep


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
        return find_agent_key(agent, self.public_key_file)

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


def find_agent_key(agent: paramiko.Agent, public_key_file: Path) -> paramiko.AgentKey:
    """The agent's private key that belongs to the public key file; ShellError if there is none."""
    try:
        fields = public_key_file.read_text(encoding="utf-8").split()
        wanted = base64.b64decode(fields[1], validate=True)
    except (OSError, IndexError, ValueError) as exc:
        raise ShellError(f"{public_key_file} is not an OpenSSH public key file") from exc
    for key in agent.get_keys():
        if key.asbytes() == wanted:
            return key
    raise ShellError(
        f"the SSH agent has no private key for {public_key_file}; load it with ssh-add (is SSH_AUTH_SOCK set?)"
    )


def agent_has_key(public_key_file: Path) -> None:
    """Return if the SSH agent holds the private key of the public key file; else raise ShellError."""
    agent = paramiko.Agent()
    try:
        find_agent_key(agent, public_key_file)
    finally:
        agent.close()


def connect_with_public_key(config: SshConfig) -> PublicKeySession:
    return PublicKeySession(config.host, config.user, config.public_key, config.port, CONNECT_TIMEOUT)
