"""The Proxmox lab VM of the end-to-end tests: boot it with QEMU, wait until it answers, shut it down cleanly.

The VM boots from a disk image (default ``/var/lib/pve-lab/pve.qcow2``) with ``snapshot=on``: QEMU keeps every
write in a temporary file, so the image never changes and every run starts from the same state. The API
(``8006``) and SSH (``22``) of the guest are forwarded to ``127.0.0.1`` (ports 8006 and 2206).

Developer-only; nothing here runs unless pytest got ``--end-to-end`` (see ``e2e_plugin``). The pieces take
their clock, probes and process factory as arguments, so the regular suite tests them without a VM.
"""

import http.client
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from proxmox.config import Environment, load_environment

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"  # the repository's, not the test's working directory
DEFAULT_IMAGE = Path("/var/lib/pve-lab/pve.qcow2")
ENV_IMAGE = "PROXMOX_E2E_IMAGE"
QEMU = "qemu-system-x86_64"
KVM = Path("/dev/kvm")
GUEST_IP = "10.3.3.15"  # the guest's address in QEMU's user network
HOST = "127.0.0.1"


def e2e_environment(env_file: Path = ENV_FILE, environ: Mapping[str, str] | None = None) -> Environment:
    """The ``PROXMOX_E2E_*`` settings: the environment with the repository's ``.env`` on top (the file wins,
    as it does for the tool itself)."""
    return load_environment(environ, env_file)


class LabError(Exception):
    """The lab VM did not come up (or went away)."""


@dataclass(frozen=True, slots=True)
class LabConfig:
    image: Path = DEFAULT_IMAGE
    api_port: int = 8006
    ssh_port: int = 2206
    cpus: int = 2
    memory: int = 4096  # MiB
    boot_timeout: float = 180.0  # seconds until the API and SSH answer
    shutdown_timeout: float = 120.0  # seconds the guest gets to power off after the ACPI request

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | Environment) -> LabConfig:
        return cls(image=Path(environ.get(ENV_IMAGE) or DEFAULT_IMAGE))


def prerequisites(
    config: LabConfig, *, which: Callable[[str], str | None] = shutil.which, kvm: Path = KVM
) -> list[str]:
    """What is missing on this machine to boot the lab (empty: nothing)."""
    problems = []
    if which(QEMU) is None:
        problems.append(f"{QEMU} is not installed")
    if not os.access(kvm, os.R_OK | os.W_OK):
        problems.append(f"{kvm} is not usable (KVM missing, or no permission)")
    if not config.image.is_file():
        problems.append(f"the lab image {config.image} does not exist (set {ENV_IMAGE})")
    if which("ssh-keyscan") is None:
        problems.append("ssh-keyscan is not installed")
    return problems


def qemu_command(config: LabConfig, monitor: Path) -> list[str]:
    """The QEMU command line. ``snapshot=on`` is not optional: the image must never be written."""
    forwards = ",".join(
        f"hostfwd=tcp:{HOST}:{port}-{GUEST_IP}:{guest}"
        for port, guest in ((config.api_port, 8006), (config.ssh_port, 22))
    )
    return [
        QEMU,
        "-name", "pve-lab",
        "-enable-kvm",
        "-cpu", "host",
        "-smp", str(config.cpus),
        "-m", str(config.memory),
        "-drive", f"file={config.image},format=qcow2,snapshot=on,if=virtio",
        "-nic", f"user,model=virtio-net-pci,net=10.3.3.0/24,host=10.3.3.2,{forwards}",
        "-display", "none",
        "-serial", "null",
        "-monitor", f"unix:{monitor},server=on,wait=off",
    ]  # fmt: skip


# --- probes ---------------------------------------------------------------------------------


def api_status(port: int) -> int:
    """The HTTP status of the PVE API's version endpoint (0: no answer). 200 and 401 both mean it is up."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # the lab's certificate is self-signed
    connection = http.client.HTTPSConnection(HOST, port, timeout=4, context=context)
    try:
        connection.request("GET", "/api2/json/version")
        return connection.getresponse().status
    except OSError, http.client.HTTPException:
        return 0
    finally:
        connection.close()


def scan_host_keys(port: int) -> str:
    """The SSH host keys the lab offers, as known_hosts lines (empty: no SSH server answers yet)."""
    try:
        done = subprocess.run(
            ["ssh-keyscan", "-T", "2", "-p", str(port), HOST],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return ""
    return "".join(line + "\n" for line in done.stdout.splitlines() if line and not line.startswith("#"))


def send_to_monitor(socket_path: Path, command: str) -> None:
    """Send one command to QEMU's monitor (``system_powerdown``: an ACPI power button press)."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(5)
        connection.connect(str(socket_path))
        connection.sendall(f"{command}\n".encode())


# --- the VM -----------------------------------------------------------------------------------


class LabVm:
    """One QEMU process running the lab image."""

    def __init__(
        self,
        config: LabConfig,
        *,
        popen: Callable[..., Any] = subprocess.Popen,
        api_probe: Callable[[int], int] = api_status,
        ssh_probe: Callable[[int], str] = scan_host_keys,
        monitor: Callable[[Path, str], None] = send_to_monitor,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.popen = popen
        self.api_probe = api_probe
        self.ssh_probe = ssh_probe
        self.monitor = monitor
        self.clock = clock
        self.sleep = sleep
        self.process: Any = None
        self.workdir: Path | None = None  # holds the monitor socket (a short path: socket paths are limited)

    @property
    def pid(self) -> int | None:
        return None if self.process is None else self.process.pid

    @property
    def socket_path(self) -> Path:
        if self.workdir is None:
            raise LabError("the lab VM was not started")
        return self.workdir / "monitor.sock"

    def start(self) -> None:
        self.workdir = Path(tempfile.mkdtemp(prefix="pve-lab-"))
        self.process = self.popen(
            qemu_command(self.config, self.socket_path),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # a Ctrl-C at the terminal reaches pytest only; it shuts the VM down itself
        )

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def wait_until_ready(self) -> str:
        """Wait for the API and for SSH; the SSH host keys (known_hosts lines)."""
        self._wait("the Proxmox API", lambda: self.api_probe(self.config.api_port) in (200, 401))
        keys = ""

        def ssh_answers() -> bool:
            nonlocal keys
            keys = self.ssh_probe(self.config.ssh_port)
            return bool(keys)

        self._wait("SSH", ssh_answers)
        return keys

    def _wait(self, what: str, ready: Callable[[], bool]) -> None:
        deadline = self.clock() + self.config.boot_timeout
        while not ready():
            if not self.alive():
                raise LabError(f"QEMU exited unexpectedly while waiting for {what}")
            if self.clock() >= deadline:
                raise LabError(f"timeout after {self.config.boot_timeout:g} s waiting for {what}")
            self.sleep(2)

    def shutdown(self) -> bool:
        """Power the guest off like a power button (ACPI) and wait for QEMU to end; False if that did not work.

        Nothing is killed: the caller tells the developer (``kill -9 PID``) when this returns False.
        """
        try:
            if not self.alive():
                return True
            try:
                self.monitor(self.socket_path, "system_powerdown")
            except OSError, LabError:
                return False
            deadline = self.clock() + self.config.shutdown_timeout
            while self.alive():
                if self.clock() >= deadline:
                    return False
                self.sleep(1)
            return True
        finally:
            if not self.alive() and self.workdir is not None:
                shutil.rmtree(self.workdir, ignore_errors=True)


def unclean_shutdown_message(pid: int | None) -> str:
    return (
        "Couldn't cleanly shutdown the Proxmox end-to-end testing VM.\n"
        f"Kill it yourself with: kill -9 {pid if pid is not None else '<pid>'}"
    )
