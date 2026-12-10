"""``proxmox check``: does the setup (``.env`` / environment, the PVE API, the SSH login) work?

Every step is one ``Check`` (the type the plan uses for its checks): ``ok``, ``failed`` or
``unchecked`` (could not be tried: an earlier step failed, or the SSH login is not configured), or
``hint`` (a remark that is not an error: no KVM, so QEMU runs emulated).
Nothing on the node is changed: the API is only read, and over SSH only ``echo``, ``id`` and
``command -v`` run.
"""

import importlib.util
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from proxmox.config import ConfigError, Settings, SshConfig
from proxmox.lab import KVM
from proxmox.plan_model import CHECK_FAILED, CHECK_HINT, CHECK_OK, CHECK_UNCHECKED, Check
from proxmox.pve import Api, get_version
from proxmox.report import sanitize
from proxmox.ssh import Shell, ShellError
from proxmox.tasks import api_errors
lazy from proxmox.ssh_session import agent_has_key

GREETING = "hello from proxmox-cli"  # what the SSH test command echoes
ENV_AGENT = "SSH_AUTH_SOCK"

CreateClient = Callable[[Any], Api]
CreateShell = Callable[[Any], Shell | None]
AgentProbe = Callable[[Path], None]


def check_setup(
    load_settings: Callable[[], Settings],
    create_client: CreateClient,
    create_shell: CreateShell,
    *,
    agent_probe: AgentProbe | None = None,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    module_exists: Callable[[str], bool] = lambda name: importlib.util.find_spec(name) is not None,
    kvm: Path = KVM,
    kvm_usable: Callable[[Path], bool] | None = None,
) -> list[Check]:
    """Run every check; later steps are ``unchecked`` if what they need failed. Never raises for a bad setup."""
    checks: list[Check] = []
    try:
        settings = load_settings()
    except ConfigError as exc:
        return [Check("environment", CHECK_FAILED, str(exc))]
    pve = settings.pve
    checks.append(Check("environment", CHECK_OK, f"API login {pve.user}!{pve.token_name} for {pve.host}"))
    checks += _check_api(settings, create_client)
    checks += _check_ssh(
        settings, create_shell, agent_probe or agent_has_key, os.environ if environ is None else environ
    )
    checks.append(_tool("pyinfra", module_exists("pyinfra"), "needed by `ct configure`", "ct configure cannot run"))
    checks.append(
        _tool(
            "man",
            which("man") is not None,
            "`proxmox doc` shows the manual with it",
            "`proxmox doc` cannot show the manual",
        )
    )
    checks.append(_kvm((kvm_usable or _kvm_usable)(kvm), kvm))
    return checks


SSHD_LINE = re.compile(r"sshd|pam_|PAM|nologin|logind|authorized_keys", re.IGNORECASE)


def sshd_journal(client: Api, *, entries: int = 400) -> list[str]:
    """The sshd and PAM lines among the newest ``entries`` of the node's journal (read through the API).

    For ``check --prepare-e2e`` after a refused SSH login: it says why the lab's sshd refused (the client only
    sees "Authentication failed"). Raises what a failed API call raises (``tasks.api_errors()``).
    """
    lines: list[str] = []
    for node in client("nodes").get() or []:
        for entry in client(f"nodes/{node['node']}/journal").get(lastentries=entries) or []:
            text = entry if isinstance(entry, str) else str(entry.get("t", ""))
            if SSHD_LINE.search(text):
                lines.append(sanitize(text))
    return lines


def openssh_probe(
    config: SshConfig,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., Any] = subprocess.run,
    tail: int = 30,
) -> str:
    """Log in with the OpenSSH client (``ssh -vv``, the agent's key, nothing checked or saved) and say how it went.

    For ``check --prepare-e2e`` after a refused login: if OpenSSH gets in where paramiko did not, the lab is fine and
    the login code is not; if both fail, the lab refuses this key. Never raises.
    """
    ssh = which("ssh")
    if ssh is None:
        return "no `ssh` client on this machine to compare with"
    argv = [
        ssh, "-vv", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-i", str(config.public_key),
        "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "ConnectTimeout=20",
        "-p", str(config.port), "-l", config.user, "--", config.host, "echo", GREETING,
    ]  # fmt: skip
    try:
        done = run(argv, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the `ssh` client could not be run: {exc}"
    lines = [sanitize(line) for line in (done.stderr or "").splitlines()][-tail:]
    return f"exit status {done.returncode}, output {sanitize((done.stdout or '').strip())!r}\n" + "\n".join(lines)


def lab_facts(client: Api) -> list[str]:
    """What the API says about the lab guest's clock and CPU (each part left out when the token may not read it)."""
    facts: list[str] = []
    for node in client("nodes").get() or []:
        name = node["node"]
        for what, path in (("time", f"nodes/{name}/time"), ("status", f"nodes/{name}/status")):
            try:
                data = client(path).get() or {}
            except api_errors() as exc:
                facts.append(f"{name} {what}: not readable ({exc})")
                continue
            if what == "time":
                facts.append(f"{name} time: {data.get('localtime')} ({data.get('timezone')})")
            else:
                cpu = data.get("cpuinfo") or {}
                facts.append(f"{name} cpu: {cpu.get('model')} x{cpu.get('cpus')}; kernel {data.get('current-kernel')}")
    return facts


def _kvm_usable(path: Path) -> bool:
    return os.access(path, os.R_OK | os.W_OK)


def _kvm(usable: bool, kvm: Path) -> Check:
    """KVM is an acceleration, not a requirement: without it QEMU runs emulated (a hint, never a failure)."""
    if usable:
        return Check("kvm", CHECK_OK, f"{kvm} is usable: QEMU runs accelerated")
    return Check(
        "kvm",
        CHECK_HINT,
        f"{kvm} is not usable (no KVM on this machine, or no permission to use it): QEMU runs without "
        "acceleration, which is much slower",
    )


def _tool(name: str, found: bool, why: str, missing: str) -> Check:
    return Check(name, CHECK_OK, f"found; {why}") if found else Check(name, CHECK_UNCHECKED, f"not found: {missing}")


def _check_api(settings: Settings, create_client: CreateClient) -> list[Check]:
    try:
        client = create_client(settings.pve)
        version = get_version(client)
        nodes = [str(node.get("node")) for node in client("nodes").get() or []]
    except api_errors() as exc:
        return [Check("pve api", CHECK_FAILED, f"{settings.pve.host} is not usable: {exc}")]
    return [
        Check("pve api", CHECK_OK, f"Proxmox VE {version}, node(s): {', '.join(nodes) or 'none visible to this token'}")
    ]


def _check_ssh(
    settings: Settings, create_shell: CreateShell, agent_probe: AgentProbe, environ: Mapping[str, str]
) -> list[Check]:
    try:
        ssh = settings.ssh
    except ConfigError as exc:
        return [Check("ssh", CHECK_FAILED, str(exc))]
    if ssh is None:
        return [
            Check(
                "ssh",
                CHECK_UNCHECKED,
                "PROXMOX_SSH_PUBKEY is not set: bootstrap, raw `lxc` options and `pct exec` are unavailable",
            )
        ]

    if not environ.get(ENV_AGENT):
        return [
            Check(
                "ssh agent",
                CHECK_FAILED,
                f"{ENV_AGENT} is not set: no SSH agent is running (eval $(ssh-agent); ssh-add)",
            ),
            _skipped(),
        ]
    try:
        agent_probe(ssh.public_key)
    except ShellError as exc:
        return [Check("ssh agent", CHECK_FAILED, str(exc)), _skipped()]
    checks = [Check("ssh agent", CHECK_OK, f"holds the key of {ssh.public_key} and signs with it")]

    shell = create_shell(ssh)
    if shell is None:  # not possible with an SSH login, but a shell factory may say so
        return [*checks, Check("ssh login", CHECK_UNCHECKED, "no shell could be created")]
    where = f"{ssh.user}@{ssh.host}:{ssh.port}"
    try:
        stdout, stderr, status = shell.run(["echo", GREETING], timeout=30)
    except ShellError as exc:
        checks.append(Check("ssh login", CHECK_FAILED, str(exc)))
        return checks
    if status != 0 or stdout.strip() != GREETING:
        reason = stderr.strip() or stdout.strip() or f"exit status {status}"
        checks.append(Check("ssh login", CHECK_FAILED, f"{where} did not answer as expected: {sanitize(reason)}"))
        return checks
    checks.append(Check("ssh login", CHECK_OK, f'{where} answered "{GREETING}"'))
    checks.append(shell.check())
    checks.append(_node_command(shell, "pct", "needed by bootstrap and `ct configure --via pct`", CHECK_FAILED))
    checks.append(
        _node_command(
            shell, "systemd-nspawn", "needed by `chroot` bootstrap scripts (package systemd-container)", CHECK_UNCHECKED
        )
    )
    return checks


def _skipped() -> Check:
    return Check("ssh login", CHECK_UNCHECKED, "not tried: it needs the SSH agent")


def _node_command(shell: Shell, command: str, why: str, missing: str) -> Check:
    try:
        _, _, status = shell.run(["sh", "-c", 'command -v "$1"', "sh", command], timeout=30)
    except ShellError as exc:
        return Check(f"node: {command}", CHECK_FAILED, str(exc))
    if status == 0:
        return Check(f"node: {command}", CHECK_OK, f"found; {why}")
    return Check(f"node: {command}", missing, f"not found on the node; {why}")
