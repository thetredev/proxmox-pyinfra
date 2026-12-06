"""Running commands on the node over SSH, for what the Proxmox API cannot do.

Only the raw ``lxc.*`` lines of a CT's config file need this (see ``ct_raw``). The connection is
proxmoxer's ``ssh_paramiko`` session, with a login that uses the key from ``PROXMOX_SSH_PUBKEY``:
the public key file picks the matching private key from the SSH agent, so no private key is read
from disk or stored here. The node's host key must already be in ``~/.ssh/known_hosts``; an
unknown host is refused instead of trusted.

The connection is made when the first command runs.
"""

import base64
import hashlib
from collections.abc import Callable
from pathlib import Path

import paramiko
from proxmoxer.backends.ssh_paramiko import SshParamikoSession

from proxmox.config import PveConfig, SshConfig
from proxmox.ct_raw import conf_path
from proxmox.plan_model import CHECK_FAILED, CHECK_OK, Check

CONNECT_TIMEOUT = 10  # seconds
LOCK_TIMEOUT = 10  # seconds to wait for Proxmox's own lock on the CT config

# Arguments: the config file, the lock file, the digest the file must have, the new content.
# Refuses to write if the file changed since it was read (Proxmox and this tool take the same lock).
WRITE_SCRIPT = """\
set -eu
mkdir -p "$(dirname "$2")"
exec 9>"$2"
timeout {timeout} flock 9 || {{ echo "cannot lock the CT config" >&2; exit 4; }}
[ "$(sha256sum "$1" | cut -d' ' -f1)" = "$3" ] || {{ echo "the CT config changed" >&2; exit 3; }}
printf '%s' "$4" > "$1"
"""
EXIT_CHANGED = 3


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
            f"the SSH agent has no private key for {self.public_key_file}; "
            f"load it with ssh-add (is SSH_AUTH_SOCK set?)"
        )

    def run(self, command: list[str]) -> tuple[str, str, int]:
        """Run a command; returns its output, error output and exit status."""
        return self._exec(command)


Connect = Callable[[SshConfig], PublicKeySession]


def connect_with_public_key(config: SshConfig) -> PublicKeySession:
    return PublicKeySession(config.host, config.user, config.public_key, config.port, CONNECT_TIMEOUT)


class NodeShell:
    """Reads and writes CT config files on the node as the configured SSH user (root)."""

    def __init__(self, config: SshConfig, connect: Connect = connect_with_public_key) -> None:
        self._config = config
        self._connect = connect
        self._session: PublicKeySession | None = None

    def run(self, command: list[str]) -> tuple[str, str, int]:
        """Run a command on the node; arguments are quoted, never interpreted by a shell."""
        try:
            if self._session is None:
                self._session = self._connect(self._config)
            return self._session.run(command)
        except (paramiko.SSHException, OSError, EOFError) as exc:
            self._session = None
            raise ShellError(
                f"SSH to {self._config.user}@{self._config.host}:{self._config.port} failed: {exc}"
            ) from exc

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
        _, stderr, status = self.run(["sh", "-c", script, "sh", path, lock, digest, text])
        if status == EXIT_CHANGED:
            raise ShellError(f"{path} changed while it was being updated; nothing was written")
        if status != 0:
            raise ShellError(f"cannot write {path}: {stderr.strip() or f'exit status {status}'}")


def create_shell(pve: PveConfig) -> NodeShell | None:
    """The SSH login to the node (see ``SshConfig.from_env``), or None if none is configured."""
    ssh = SshConfig.from_env(pve.host)
    return NodeShell(ssh) if ssh else None
