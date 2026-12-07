"""The ``@pve_lxc`` connector, with a fake SSH connection to the node (no network, no node).

Importing pyinfra here is fine: only ``pyinfra_cli`` monkey-patches with gevent.
"""

import io
from importlib.metadata import entry_points
from types import SimpleNamespace

import pytest
from pyinfra.api import Inventory, StringCommand
from pyinfra.api.exceptions import ConnectError, InventoryError
from pyinfra.connectors.util import CommandOutput, OutputLine

from proxmox import pyinfra_connector
from proxmox.pyinfra_connector import PveLxcConnector, parse_name

NODE_DIR = "/tmp/tmp.private"  # what `mktemp -d` answers on the node
NODE_TEMP = f"{NODE_DIR}/file"


def output(stdout: str = "", stderr: str = "") -> CommandOutput:
    lines = [OutputLine("stdout", line) for line in stdout.splitlines()]
    lines += [OutputLine("stderr", line) for line in stderr.splitlines()]
    return CommandOutput(lines)


class FakeSsh:
    """Stands in for pyinfra's SSHConnector to the node; records what it is asked to do."""

    def __init__(self) -> None:
        self.results: dict[str, tuple[bool, CommandOutput]] = {}
        self.commands: list[tuple[str, dict]] = []
        self.uploads: list[tuple[str, bytes]] = []
        self.node_files: dict[str, bytes] = {}
        self.put_ok = True
        self.get_ok = True
        self.connected = False
        self.disconnected = False

    def connect(self) -> None:
        self.connected = True

    def disconnect(self) -> None:
        self.disconnected = True

    def run_shell_command(self, command, print_output=False, print_input=False, **arguments):
        text = command.get_raw_value()
        self.commands.append((text, arguments))
        for prefix, result in self.results.items():
            if text.startswith(prefix):
                return result
        if text == "mktemp -d":
            return True, output(NODE_DIR + "\n")
        return True, output()

    def put_file(self, filename_or_io, remote_filename) -> bool:
        data = filename_or_io.read()  # streamed as it is: no local copy
        self.uploads.append((remote_filename, data.encode() if isinstance(data, str) else data))
        return self.put_ok

    def get_file(self, remote_filename, filename_or_io) -> bool:
        filename_or_io.write(self.node_files.get(remote_filename, b""))
        return self.get_ok


class FakeData:
    def __init__(self, **values) -> None:
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


@pytest.fixture
def ssh(monkeypatch) -> FakeSsh:
    fake = FakeSsh()
    monkeypatch.setattr(pyinfra_connector, "SSHConnector", lambda state, host: fake)
    return fake


@pytest.fixture
def connector(ssh) -> PveLxcConnector:
    host = SimpleNamespace(
        data=FakeData(pve_vmid=100, pve_node="pve"),
        connector_data={},
        get_temp_filename=lambda key=None: NODE_TEMP,
    )
    return PveLxcConnector(SimpleNamespace(config=SimpleNamespace()), host)


def commands(ssh: FakeSsh) -> list[str]:
    return [text for text, _ in ssh.commands]


# --- names ------------------------------------------------------------------------------


def test_parse_name():
    assert parse_name("pve/100") == ("pve", 100)
    assert parse_name("node-2.example.org/123456") == ("node-2.example.org", 123456)


@pytest.mark.parametrize("name", [None, "", "pve", "pve/", "/100", "pve/abc", "pve/-1"])
def test_invalid_names(name):
    with pytest.raises(InventoryError, match="expected @pve_lxc/<node>/<vmid>"):
        parse_name(name)


def test_make_names_data():
    assert list(PveLxcConnector.make_names_data("pve/100")) == [
        ("@pve_lxc/pve/100", {"pve_node": "pve", "pve_vmid": 100, "ssh_hostname": "pve"}, [])
    ]


def test_the_entry_point_names_the_connector():
    (entry,) = entry_points(group="pyinfra.connectors", name="pve_lxc")
    assert entry.load() is PveLxcConnector


def test_pyinfra_resolves_pve_lxc_hosts():
    inventory = Inventory((["@pve_lxc/pve/100"], {}))
    host = inventory.get_host("@pve_lxc/pve/100")
    assert host.connector_cls is PveLxcConnector
    assert (host.data.pve_node, host.data.pve_vmid, host.data.ssh_hostname) == ("pve", 100, "pve")


def test_override_data_wins_over_the_node_name():
    inventory = Inventory((["@pve_lxc/pve/100"], {}), override_data={"ssh_hostname": "pve.example.invalid"})
    assert inventory.get_host("@pve_lxc/pve/100").data.ssh_hostname == "pve.example.invalid"


# --- connecting -------------------------------------------------------------------------


def test_connect_checks_that_the_ct_runs_on_the_node(connector, ssh):
    ssh.results["pct status"] = (True, output("status: running\n"))
    connector.connect()
    assert ssh.connected
    assert commands(ssh) == ["pct status 100"]


def test_connect_fails_if_pct_fails(connector, ssh):
    ssh.results["pct status"] = (False, output(stderr="Configuration file 'nodes/pve/lxc/100.conf' does not exist\n"))
    with pytest.raises(ConnectError, match=r"pct status 100 failed on the node .*does not exist"):
        connector.connect()


def test_connect_fails_without_output(connector, ssh):
    ssh.results["pct status"] = (False, output())
    with pytest.raises(ConnectError, match=r"no output$"):
        connector.connect()


def test_connect_fails_if_the_ct_is_stopped(connector, ssh):
    ssh.results["pct status"] = (True, output("status: stopped\n"))
    with pytest.raises(ConnectError, match="CT 100 is not running: status: stopped"):
        connector.connect()


def test_disconnect(connector, ssh):
    connector.disconnect()
    assert ssh.disconnected


def test_the_vmid_may_be_a_string(connector):
    connector.host.data = FakeData(pve_vmid="100")
    assert connector.vmid == "100"


# --- commands ---------------------------------------------------------------------------


def test_commands_run_in_the_ct_through_pct_exec(connector, ssh):
    status, _ = connector.run_shell_command(StringCommand("echo hi | cat > /x"))
    assert status is True
    assert commands(ssh) == ["pct exec 100 -- sh -c 'echo hi | cat > /x'"]


def test_control_arguments_go_to_the_node_connection(connector, ssh):
    connector.run_shell_command(StringCommand("true"), _timeout=5, _success_exit_codes=[0, 1], _env={"A": "b"})
    text, arguments = ssh.commands[0]
    assert arguments == {"_timeout": 5, "_success_exit_codes": [0, 1]}
    assert text.startswith("pct exec 100 -- sh -c ")
    assert "A=b" in text  # the environment is set inside the CT


@pytest.mark.parametrize(("shell", "expected"), [(None, "sh -c"), ("", "sh -c"), ("bash", "bash -c")])
def test_there_is_always_a_shell_inside_the_ct(connector, ssh, shell, expected):
    connector.run_shell_command(StringCommand("a && b"), _shell_executable=shell)
    assert commands(ssh) == [f"pct exec 100 -- {expected} 'a && b'"]


def test_failures_are_returned(connector, ssh):
    ssh.results["pct exec"] = (False, output(stderr="boom\n"))
    status, result = connector.run_shell_command(StringCommand("false"))
    assert status is False
    assert result.stderr == "boom"


# --- files ------------------------------------------------------------------------------


@pytest.mark.parametrize("source", [io.BytesIO(b"data\n"), io.StringIO("data\n")])
def test_put_file_pushes_through_a_private_directory_on_the_node(connector, ssh, source):
    assert connector.put_file(source, "/etc/my file") is True

    assert ssh.uploads == [(NODE_TEMP, b"data\n")]
    assert commands(ssh) == [
        "mktemp -d",  # mode 0700: no other user of the node can read the file
        f"pct push 100 {NODE_TEMP} '/etc/my file'",
        f"rm -rf -- {NODE_DIR}",
    ]


@pytest.mark.parametrize(("given", "name"), [("/tmp/given", "given"), ("..", "file"), ("/", "file")])
def test_a_suggested_temporary_name_is_used_inside_the_private_directory(connector, ssh, given, name):
    connector.put_file(io.BytesIO(b"x"), "/etc/x", remote_temp_filename=given)
    assert ssh.uploads[0][0] == f"{NODE_DIR}/{name}"


@pytest.mark.parametrize("answer", [(False, output(stderr="No space left\n")), (True, output("garbage\n"))])
def test_no_private_directory_no_transfer(connector, ssh, answer):
    ssh.results["mktemp"] = answer
    with pytest.raises(OSError, match="cannot create a temporary directory on the node"):
        connector.put_file(io.BytesIO(b"x"), "/etc/x")
    assert ssh.uploads == []


def test_no_private_directory_without_any_output(connector, ssh):
    ssh.results["mktemp"] = (False, output())
    with pytest.raises(OSError, match="no output"):
        connector.get_file("/x", io.BytesIO())


def test_put_file_fails_if_the_upload_fails(connector, ssh):
    ssh.put_ok = False
    with pytest.raises(OSError, match="cannot upload /etc/x to the node"):
        connector.put_file(io.BytesIO(b"x"), "/etc/x")
    assert commands(ssh) == ["mktemp -d", f"rm -rf -- {NODE_DIR}"]


def test_put_file_fails_if_pct_push_fails_and_cleans_up(connector, ssh):
    ssh.results["pct push"] = (False, output(stderr="no such directory\n"))
    with pytest.raises(OSError, match="pct push to /missing/x failed: no such directory"):
        connector.put_file(io.BytesIO(b"x"), "/missing/x")
    assert commands(ssh)[-1] == f"rm -rf -- {NODE_DIR}"


def test_get_file_pulls_through_a_temporary_file_on_the_node(connector, ssh):
    ssh.node_files[NODE_TEMP] = b"content"
    target = io.BytesIO()

    assert connector.get_file("/etc/hostname", target) is True

    assert target.getvalue() == b"content"
    assert commands(ssh) == ["mktemp -d", f"pct pull 100 /etc/hostname {NODE_TEMP}", f"rm -rf -- {NODE_DIR}"]


def test_get_file_fails_if_pct_pull_fails(connector, ssh):
    ssh.results["pct pull"] = (False, output(stderr="not found\n"))
    with pytest.raises(OSError, match="pct pull of /x failed: not found"):
        connector.get_file("/x", io.BytesIO())
    assert commands(ssh)[-1] == f"rm -rf -- {NODE_DIR}"


def test_get_file_fails_if_the_download_fails(connector, ssh):
    ssh.get_ok = False
    with pytest.raises(OSError, match="cannot download /x from the node"):
        connector.get_file("/x", io.BytesIO(), remote_temp_filename="/tmp/given")
    assert commands(ssh) == ["mktemp -d", f"pct pull 100 /x {NODE_DIR}/given", f"rm -rf -- {NODE_DIR}"]


def test_a_temporary_file_that_cannot_be_removed_is_an_error(connector, ssh):
    ssh.results["rm -rf"] = (False, output(stderr="read-only file system\n"))
    with pytest.raises(OSError, match=r"cannot remove .* on the node: read-only file system"):
        connector.get_file("/x", io.BytesIO())


def test_a_failed_removal_does_not_hide_why_the_transfer_failed(connector, ssh, caplog):
    ssh.results["pct push"] = (False, output(stderr="no such directory\n"))
    ssh.results["rm -rf"] = (False, output(stderr="read-only file system\n"))

    with pytest.raises(OSError, match="pct push to /missing/x failed: no such directory"):
        connector.put_file(io.BytesIO(b"x"), "/missing/x")

    assert f"cannot remove {NODE_DIR} on the node: read-only file system" in caplog.text
