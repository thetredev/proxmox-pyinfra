"""The ``@pve_lxc`` pyinfra connector: run a deploy inside a CT through ``pct`` on its PVE node.

**This module runs inside the pyinfra process only** (pyinfra finds it through the
``pyinfra.connectors`` entry point). The ``proxmox`` CLI never imports it: pyinfra patches sockets
and threads with gevent. Keep it free of proxmoxer/requests and of the other ``proxmox`` modules.

Host names are ``@pve_lxc/<node>/<vmid>``. The connector logs in to the node with pyinfra's own
SSH connector (so the ``ssh_*`` host data describes the *node*, ``ssh_hostname`` defaulting to
the node name) and then uses

- ``pct exec <vmid> -- sh -c '<command>'`` to run commands in the CT,
- ``pct push`` / ``pct pull`` through a private temporary directory on the node (``mktemp -d``,
  removed afterwards) to transfer files.

No SSH server is needed inside the CT, and the CT needs no network. ``pct`` needs root on the
node, so the SSH user must be root.
"""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, cast

from pyinfra import logger
from pyinfra.api import QuoteString, StringCommand
from pyinfra.api.exceptions import ConnectError, InventoryError
from pyinfra.connectors.base import BaseConnector
from pyinfra.connectors.ssh import SSHConnector
from pyinfra.connectors.util import (
    CommandOutput,
    extract_control_arguments,
    make_unix_command_for_host,
)

if TYPE_CHECKING:
    from pyinfra.api.arguments import ConnectorArguments
    from pyinfra.api.host import Host
    from pyinfra.api.state import State

NAME = "pve_lxc"


def parse_name(arg_string: str | None) -> tuple[str, int]:
    """``(node, vmid)`` from the ``<node>/<vmid>`` part of ``@pve_lxc/<node>/<vmid>``."""
    node, _, vmid = (arg_string or "").partition("/")
    if not node or not vmid.isdecimal():
        raise InventoryError(f"invalid @{NAME} host {arg_string!r}: expected @{NAME}/<node>/<vmid>")
    return node, int(vmid)


class PveLxcConnector(BaseConnector):
    """Runs commands in a Proxmox CT with ``pct exec`` over SSH to its node.

    .. code:: shell

        pyinfra @pve_lxc/pve/100 deploy.py --data ssh_hostname=pve.example.org
    """

    handles_execution = True

    def __init__(self, state: State, host: Host) -> None:
        """Create the connector for ``host`` (an SSH connection to the node underneath)."""
        super().__init__(state, host)
        self.ssh = SSHConnector(state, host)

    @staticmethod
    def make_names_data(name: str | None) -> Iterator[tuple[str, dict, list[str]]]:
        """Turn ``@pve_lxc/<node>/<vmid>`` into a host name and its data."""
        node, vmid = parse_name(name)
        yield (
            f"@{NAME}/{node}/{vmid}",
            {"pve_node": node, "pve_vmid": vmid, "ssh_hostname": node},
            [],  # no group: pyinfra would list a connector group twice
        )

    @property
    def vmid(self) -> str:
        """The ID of the CT as text."""
        return str(int(self.host.data.get("pve_vmid")))

    def connect(self) -> None:
        """Connect to the node over SSH."""
        self.ssh.connect()
        status, output = self.ssh.run_shell_command(StringCommand("pct", "status", self.vmid))
        if not status:
            raise ConnectError(
                f"pct status {self.vmid} failed on the node (is CT {self.vmid} on this node, and "
                f"is the SSH user root?): {output.stderr.strip() or 'no output'}"
            )
        if "running" not in output.stdout.split():
            raise ConnectError(f"CT {self.vmid} is not running: {output.stdout.strip()}")

    def disconnect(self) -> None:
        """Disconnect from the node."""
        self.ssh.disconnect()

    def run_shell_command(
        self,
        command: StringCommand,
        print_output: bool = False,
        print_input: bool = False,
        **arguments: Any,
    ) -> tuple[bool, CommandOutput]:
        """Run ``command`` in the CT with ``pct exec``, over the node's SSH connection."""
        control_arguments = extract_control_arguments(cast("ConnectorArguments", arguments))  # for the node's SSH
        # Always wrap in a shell: the result is `<shell> -c '<command>'`, a single quoted word for
        # the node's shell, so pipes, redirects and `&&` run in the CT, never on the node.
        if not arguments.get("_shell_executable"):
            arguments["_shell_executable"] = "sh"
        inner = make_unix_command_for_host(self.state, self.host, command, **arguments)
        pct_command = StringCommand("pct", "exec", self.vmid, "--", inner)
        return self.ssh.run_shell_command(
            pct_command,
            print_output=print_output,
            print_input=print_input,
            **control_arguments,
        )

    def put_file(
        self,
        filename_or_io: Any,
        remote_filename: str,
        remote_temp_filename: str | None = None,
        print_output: bool = False,
        print_input: bool = False,
        **arguments: Any,  # sudo etc. have no meaning: pct push writes as root
    ) -> bool:
        """Upload into a private directory on the node, then ``pct push`` it into the CT.

        The file is streamed as it is (no local copy); only root can read it on the node.
        """
        directory = self._private_directory()
        node_file = f"{directory}/{_temp_name(remote_temp_filename)}"
        with self._removed_afterwards(directory):
            if not self.ssh.put_file(filename_or_io, node_file):
                raise OSError(f"cannot upload {remote_filename} to the node")
            status, output = self.ssh.run_shell_command(
                StringCommand("pct", "push", self.vmid, QuoteString(node_file), QuoteString(remote_filename)),
                print_output=print_output,
                print_input=print_input,
            )
            if not status:
                raise OSError(f"pct push to {remote_filename} failed: {output.stderr.strip()}")
        return True

    def get_file(
        self,
        remote_filename: str,
        filename_or_io: Any,
        remote_temp_filename: str | None = None,
        print_output: bool = False,
        print_input: bool = False,
        **arguments: Any,
    ) -> bool:
        """``pct pull`` into a private directory on the node, then download that."""
        directory = self._private_directory()
        node_file = f"{directory}/{_temp_name(remote_temp_filename)}"
        with self._removed_afterwards(directory):
            status, output = self.ssh.run_shell_command(
                StringCommand("pct", "pull", self.vmid, QuoteString(remote_filename), QuoteString(node_file)),
                print_output=print_output,
                print_input=print_input,
            )
            if not status:
                raise OSError(f"pct pull of {remote_filename} failed: {output.stderr.strip()}")
            if not self.ssh.get_file(node_file, filename_or_io):
                raise OSError(f"cannot download {remote_filename} from the node")
        return True

    def _private_directory(self) -> str:
        """A new directory on the node that only root can enter (``mktemp -d``: mode 0700)."""
        status, output = self.ssh.run_shell_command(StringCommand("mktemp", "-d"))
        directory = output.stdout.strip()
        if not status or not directory.startswith("/"):
            raise OSError(f"cannot create a temporary directory on the node: {output.stderr.strip() or 'no output'}")
        return directory

    @contextmanager
    def _removed_afterwards(self, directory: str) -> Generator[None]:
        """Remove ``directory`` on the node; if that fails after another error, only warn.

        A failed removal must not hide why the transfer failed.
        """
        try:
            yield
        except BaseException:
            self._remove_on_node(directory, warn_only=True)
            raise
        self._remove_on_node(directory, warn_only=False)

    def _remove_on_node(self, directory: str, *, warn_only: bool) -> None:
        status, output = self.ssh.run_shell_command(StringCommand("rm", "-rf", "--", QuoteString(directory)))
        if status:
            return
        message = f"cannot remove {directory} on the node: {output.stderr.strip()}"
        if warn_only:
            logger.warning(message)
            return
        raise OSError(message)


def _temp_name(remote_temp_filename: str | None) -> str:
    """The file's name inside the private directory (pyinfra may suggest one)."""
    name = (remote_temp_filename or "").rstrip("/").rpartition("/")[2]
    return name if name not in ("", ".", "..") else "file"
