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

import hashlib
import logging
import shlex
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

lazy import paramiko

from proxmox.config import SshConfig
from proxmox.ct_raw import conf_path
from proxmox.plan_model import CHECK_FAILED, CHECK_OK, Check
from proxmox.report import Output
lazy from proxmox.ssh_session import connect_with_public_key

if TYPE_CHECKING:  # tasks imports ct_state, which imports this module
    from proxmox.tasks import Timing

log = logging.getLogger(__name__)

CONNECT_TIMEOUT = 10  # seconds
LOCK_TIMEOUT = 10  # seconds to wait for Proxmox's own lock on the CT config
DEFAULT_TIMEOUT = 120.0  # seconds a command may take, unless the caller says otherwise
READ_INTERVAL = 0.05  # seconds between looks at a channel that has nothing to read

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


class ShellError(Exception):
    """A command on the node could not be run, or failed."""


def loggable(command: list[str]) -> str:
    """``command`` for a log line: a script argument (one with a newline) is shown as its size and
    SHA-256 instead of its text, which is long and not for the log."""
    shown = [
        f"<script: {len(argument.encode())} bytes, sha256 {hashlib.sha256(argument.encode()).hexdigest()[:12]}>"
        if "\n" in argument
        else shlex.quote(argument)
        for argument in command
    ]
    return " ".join(shown)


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


class Shell(Protocol):
    """What the rest of the code needs of the node's shell (``NodeShell``; a fake in tests)."""

    def run(
        self,
        command: list[str],
        *,
        stdin: bytes | None = ...,
        timeout: float | None = ...,
        on_output: Output | None = ...,
    ) -> tuple[str, str, int]: ...

    def check(self) -> Check: ...

    def read_ct_config(self, node: str, vmid: int) -> str: ...

    def write_ct_config(self, node: str, vmid: int, previous: str, text: str) -> None: ...


class NodeShell:
    """Reads and writes CT config files on the node as the configured SSH user (root)."""

    def __init__(self, config: SshConfig, connect: Connect | None = None) -> None:
        self._config = config
        self._connect = connect  # None: ssh_session.connect_with_public_key, imported when needed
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
                self._session = (self._connect or connect_with_public_key)(self._config)
            result = self._session.run(command, stdin=stdin, timeout=timeout, on_output=on_output)
        except (paramiko.SSHException, OSError, EOFError) as exc:
            self._session = None
            raise ShellError(
                f"SSH to {self._config.user}@{self._config.host}:{self._config.port} failed: {exc}"
            ) from exc
        log.debug(
            "ssh %s%s: exit status %d (%.2f s)",
            loggable(command),
            f" <{len(stdin)} bytes on stdin>" if stdin else "",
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


def create_shell(
    ssh: SshConfig | None, *, accept_unknown_host_keys: bool = False, retry_login: Timing | None = None
) -> NodeShell | None:
    """A shell on the node with the SSH login (``Settings.ssh``), or None if none is configured.

    ``accept_unknown_host_keys`` and ``retry_login`` are only for the lab VM of ``check --prepare-e2e``: its host key
    changes with every boot (see ``PublicKeySession``), and a login that fails right after boot is tried again until
    ``retry_login.task_timeout`` has passed (every ``poll_interval`` seconds), each refusal logged as a warning.
    """
    if ssh is None:
        return None
    if not accept_unknown_host_keys and retry_login is None:
        return NodeShell(ssh)

    def connect(config: SshConfig) -> Session:
        return _connect_lab(config, accept_unknown_host_keys, retry_login)

    return NodeShell(ssh, connect=connect)


def _connect_lab(config: SshConfig, accept_unknown_host_keys: bool, retry_login: Timing | None) -> Session:
    deadline = retry_login.monotonic() + retry_login.task_timeout if retry_login else 0.0
    attempt = 1
    while True:
        try:
            return connect_with_public_key(config, accept_unknown_host_keys=accept_unknown_host_keys)
        except ShellError as exc:
            if retry_login is None or retry_login.monotonic() >= deadline:
                raise
            pause = retry_login.poll_interval
            log.warning("ssh login attempt %d failed, trying again in %g s: %s", attempt, pause, exc)
            retry_login.sleep(pause)
            attempt += 1
