"""Command-line entry point for the proxmox tool."""

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import requests
from proxmoxer import AuthenticationError, ResourceException

from proxmox.apply import ApplyError, apply_plan, start_ct
from proxmox.bootstrap import ConfirmOffline, bootstrap_ct, internet_check
from proxmox.destroy import destroy_ct, referenced_disks, stop_ct
from proxmox.config import ConfigError, PveConfig, SshConfig
from proxmox.configure import (
    DEFAULT_WAIT_TIMEOUT,
    INTERNET_HOST,
    VIA_AUTO,
    VIA_CHOICES,
    VIA_PCT,
    NodeLogin,
    check_infra_dir,
    check_internet,
    find_ct,
    configure,
)
from proxmox.ct import config_digest, load_ct_config
from proxmox.ct_model import canonicalize
from proxmox.ct_validation import PING_HOST
from proxmox.ct_state import Guest, PveReader
from proxmox.plan import Confirm, PlanError, build_plan, find_target, plan_desired
from proxmox.plan_model import ACTION_CREATE, Plan
from proxmox.plan_render import describe_change, headline, render_plan, summary
from proxmox.planfile import PlanFileError, dumps, loads, read_plan, write_plan
from proxmox.power import ACTIONS as POWER_ACTIONS, power_ct
from proxmox.pve import create_client, get_version
from proxmox.ssh import NodeShell, ShellError, create_shell


def print_version(_args: argparse.Namespace) -> int:
    """Print the running Proxmox VE version of the configured node."""
    client = create_client(PveConfig.from_env())
    print(get_version(client))
    return 0


def confirmer(assume_yes: bool, *, on_stderr: bool = False) -> Confirm:
    """Ask whether an existing CT is the one meant (or answer yes without asking).

    ``on_stderr`` keeps standard output free (it carries a plan with ``--store -``).
    """
    stream = sys.stderr if on_stderr else sys.stdout

    def confirm(guest: Guest) -> bool:
        question = (
            f"A CT named {guest.name!r} already exists: CT {guest.vmid} - {guest.name} "
            f"(node {guest.node}). Is this the CT you mean?"
        )
        if assume_yes:
            print(f"{question} yes (--yes)", file=stream)
            return True
        if not sys.stdin.isatty():
            raise PlanError(
                f"{question} Cannot ask here; pass --yes to confirm, or set vmid in the "
                f"configuration"
            )
        prompt = f"{question} [y/N] "
        if on_stderr:
            print(prompt, end="", file=stream, flush=True)
            prompt = ""
        return input(prompt).strip().lower() in ("y", "yes")

    return confirm


def use_color(stream: Any = None) -> bool:
    """Colour the output on a terminal, unless NO_COLOR is set (https://no-color.org)."""
    stream = sys.stdout if stream is None else stream
    return stream.isatty() and not os.environ.get("NO_COLOR")


STDIO = Path("-")  # as a --store or --apply value: standard output / standard input (binary)


def run_ct(args: argparse.Namespace) -> int:
    """Plan a container (the default), optionally store the plan, or apply it.

    ``--apply`` without a value plans and applies in one go, with nothing written to disk, like
    ``--store -`` piped into ``--apply -``. ``--apply <plan file>`` applies a stored plan.
    """
    check_apply_extras(args)
    if args.apply is not None and args.apply is not True:
        return run_apply_stored(args)
    if args.config_file is None:
        raise ConfigError("give a configuration file to plan, or --apply <plan file>")
    if args.destroy_removed_disks and args.json:
        raise ConfigError("--destroy-removed-disks has no meaning with --json")
    if args.force:
        raise ConfigError("--force only works together with --apply <plan file>")
    if args.apply is True and args.store is not None:
        raise ConfigError("--store cannot be combined with --apply")

    if not args.config_file.exists():
        raise ConfigError(f"cannot read config file {args.config_file.as_posix()}: not found")

    config = load_ct_config(args.config_file)

    if args.json:
        print(json.dumps(config, indent=2))
        return 0

    sha256 = config_digest(args.config_file)
    pve_config = PveConfig.from_env()
    reader = PveReader(create_client(pve_config), create_shell(pve_config))
    plan = build_plan(
        config,
        reader,
        config_path=str(args.config_file),
        config_sha256=sha256,
        confirm=confirmer(args.yes, on_stderr=args.store == STDIO),
        destroy_volumes=args.destroy_removed_disks,
    )
    if args.apply is True:
        if not plan.ok:
            print(render_plan(plan, color=use_color()))
            print("error: not applying a plan that cannot be applied", file=sys.stderr)
            return 1
        return apply_and_report(plan, pve_config, reader.shell, args)
    if args.store is None:
        print(render_plan(plan, color=use_color()))
        return 0 if plan.ok else 1

    # --store: save the plan instead of printing the diff; show the diff only if it cannot be saved
    to_stdout = args.store == STDIO
    messages = sys.stderr if to_stdout else sys.stdout  # stdout carries the plan itself
    if not plan.ok:
        print(render_plan(plan, color=use_color(messages)), file=messages)
        print(f"error: not storing a plan that cannot be applied: {args.store}", file=sys.stderr)
        return 1
    if to_stdout:
        sys.stdout.buffer.write(dumps(plan))
        sys.stdout.buffer.flush()
    else:
        write_plan(plan, args.store)
    print(f"{headline(plan)}\n{summary(plan)}\nPlan saved to {args.store}", file=messages)
    return 0


def check_apply_extras(args: argparse.Namespace) -> None:
    """``--boot`` and ``--configure`` belong to ``--apply``; the infra dir is checked up front.

    Checking the directory now means a typo does not surface after the CT was already changed.
    """
    if args.ping is not None and args.configure is None and not args.bootstrap_internet:
        raise ConfigError("--ping only works together with --configure or --bootstrap-internet")
    extras = args.boot or args.bootstrap or args.bootstrap_internet is not None
    if extras or args.configure is not None:
        if args.apply is None or args.json:
            raise ConfigError(
                "--boot, --bootstrap, --bootstrap-internet and --configure only work together "
                "with --apply"
            )
        if args.configure is not None:
            args.configure = check_infra_dir(args.configure)


def run_apply_stored(args: argparse.Namespace) -> int:
    """Apply a stored plan (``-``: from standard input), unless the node changed since."""
    if args.config_file is not None:
        raise ConfigError("--apply takes a plan file, not a configuration file")
    if args.store is not None:
        raise ConfigError("--store cannot be combined with --apply")

    if args.destroy_removed_disks:
        raise ConfigError("--destroy-removed-disks belongs to planning; a stored plan carries it")
    plan = loads_plan_from_stdin() if args.apply == STDIO else read_plan(args.apply)
    pve_config = PveConfig.from_env()
    return apply_and_report(plan, pve_config, create_shell(pve_config), args)


def loads_plan_from_stdin() -> Plan:
    return loads(sys.stdin.buffer.read())


def apply_and_report(
    plan: Plan, pve_config: PveConfig, shell: NodeShell | None, args: argparse.Namespace
) -> int:
    """Apply (and apply again if something is left), then boot the CT if ``boot = true``.

    ``--boot`` boots it whatever ``boot`` says, and ``--configure INFRA_DIR`` (which needs a
    running CT) boots it and then configures it, with the CT ID that the apply returned (it is
    known for a CT that was just created, too). Nothing follows an apply that did not succeed.
    """
    client = create_client(pve_config)
    status, vmid = apply_rounds(plan, client, shell, args)
    if status != 0 or vmid is None:
        return status
    bootstrapped = run_bootstrap(plan, client, shell, vmid, args)
    if not bootstrapped and (plan.desired.get("boot") or args.boot or args.configure is not None):
        start_ct(client, plan.node, vmid, progress=print)
    if args.configure is None:
        return status
    print(f"\nConfiguring CT {vmid} with {args.configure} ...", flush=True)
    return configure_ct(
        pve_config, client, infra=args.configure, vmid=vmid, just_booted=True,
        ping=args.ping or INTERNET_HOST,
    )


def run_bootstrap(
    plan: Plan, client: Any, shell: NodeShell | None, vmid: int, args: argparse.Namespace
) -> bool:
    """Run the ``bootstrap`` block, if there is one, for a CT that this apply created.

    ``--bootstrap`` runs it for an existing CT as well. The CT runs afterwards (that is the last
    step of the bootstrap). Returns True if the bootstrap ran.
    """
    block = plan.desired.get("bootstrap")
    if block is None:
        if args.bootstrap:
            print("--bootstrap: the configuration has no bootstrap block.")
        return False
    if plan.action != ACTION_CREATE and not args.bootstrap:
        print("Not running the bootstrap block: the CT already existed (--bootstrap runs it anyway).")
        return False
    guest = next((g for g in PveReader(client).guests() if g.vmid == vmid), None)
    if guest is None:
        raise ApplyError(f"cannot bootstrap CT {vmid}: it does not exist")
    internet = internet_check(block, check=args.bootstrap_internet, host=args.ping)
    print(f"\nBootstrapping CT {vmid} - {guest.name} ...", flush=True)
    bootstrap_ct(
        client, shell, guest, block, progress=print,
        internet=internet, confirm_offline=offline_confirmer(args.yes),
    )
    return True


def offline_confirmer(assume_yes: bool) -> ConfirmOffline:
    """Ask whether the ``booted`` scripts should run although the CT has no internet access.

    The default is no. ``--yes`` answers yes; without a terminal and without ``--yes`` it is an error.
    """

    def confirm(problem: str) -> bool:
        question = f"{problem}. Run the booted scripts anyway, without internet access?"
        if assume_yes:
            print(f"{question} yes (--yes)")
            return True
        if not sys.stdin.isatty():
            raise PlanError(f"{problem}. Cannot ask here; pass --yes to run the scripts anyway")
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")

    return confirm


def apply_rounds(
    plan: Plan, client: Any, shell: NodeShell | None, args: argparse.Namespace
) -> tuple[int, int | None]:
    """Apply the plan, then plan again and apply what is left; (exit status, CT ID)."""
    result = apply_plan(
        plan,
        client,
        shell=shell,
        force=args.force,
        confirm=confirmer(args.yes),
        progress=print,
        color=use_color(),
    )
    if result.executed == 0:
        return 0, result.vmid
    if result.remaining:
        print(f"\nApplied {result.executed} step(s), but CT {result.vmid} still differs:")
        print("\n".join(f"  {describe_change(change)}" for change in result.remaining))
        return apply_again(plan, result.vmid, client, shell, args), result.vmid
    print(f"\nApplied {result.executed} step(s). CT {result.vmid} now matches the configuration.")
    return 0, result.vmid


def _digest_or_none(path: Path) -> str | None:
    """The digest of a config file and its includes, or None if one of them cannot be read."""
    try:
        return config_digest(path)
    except (ConfigError, OSError):
        return None


def apply_again(
    plan: Plan, vmid: int | None, client: Any, shell: NodeShell | None, args: argparse.Namespace
) -> int:
    """Plan the same configuration file again after an apply, and apply what is still left.

    Some things only settle once the first round is done (the order of firewall rules, for one),
    so the second plan is made against the node as it is now. This happens once.
    """
    path = Path(plan.config_file)
    if not path.is_file() or _digest_or_none(path) != plan.config_sha256:
        print(
            f"\nNot planning again: {plan.config_file} is gone or changed since the plan was made.",
            file=sys.stderr,
        )
        return 1

    print(f"\nPlanning {plan.config_file} again ...")
    desired = canonicalize(load_ct_config(path))
    desired["vmid"] = vmid
    second = plan_desired(
        desired,
        PveReader(client, shell),
        config_path=plan.config_file,
        config_sha256=plan.config_sha256,
        confirm=lambda guest: True,  # the CT was just applied to: the ID says which one it is
    )
    if not second.ok:
        print(render_plan(second, color=use_color()))
        print("error: not applying a plan that cannot be applied", file=sys.stderr)
        return 1
    result = apply_plan(
        second,
        client,
        shell=shell,
        force=False,
        confirm=confirmer(args.yes),
        progress=print,
        color=use_color(),
    )
    if result.remaining:
        print(f"\nApplied {result.executed} more step(s), but CT {result.vmid} still differs:")
        print("\n".join(f"  {describe_change(change)}" for change in result.remaining))
        return 1
    print(f"\nApplied {result.executed} more step(s). CT {result.vmid} now matches the configuration.")
    return 0


def confirm_destroy(guest: Guest, assume_yes: bool) -> bool:
    """Like the web UI: the ID of the CT has to be typed (``--yes`` skips that)."""
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        raise PlanError("cannot ask for the ID here; pass --yes to destroy without asking")
    answer = input(f"Type the ID of the CT to confirm ({guest.vmid}): ").strip()
    return answer == str(guest.vmid)


STOP_PROMPT = (
    "CT {vmid} is running and has to be stopped first. Shut it down? "
    "[Y/stop/n] (y or Enter: shut down; stop: stop it forcefully; anything else: cancel) "
)


def ask_how_to_stop(guest: Guest, assume_yes: bool) -> str | None:
    """How to stop a running CT before destroying it: ``"shutdown"``, ``"stop"``, or None (cancel).

    ``y`` and Enter shut it down; only the word ``stop`` stops it forcefully. ``--yes`` shuts down.
    """
    if assume_yes:
        return "shutdown"
    if not sys.stdin.isatty():
        raise PlanError("cannot ask whether to stop the running CT here; pass --yes to shut it down")
    answer = input(STOP_PROMPT.format(vmid=guest.vmid)).strip().lower()
    if answer in ("", "y", "yes"):
        return "shutdown"
    return "stop" if answer == "stop" else None


def run_destroy(args: argparse.Namespace) -> int:
    """Destroy the CT that a configuration file describes (it only needs ``vmid`` or ``hostname``)."""
    if not args.config_file.exists():
        raise ConfigError(f"cannot read config file {args.config_file.as_posix()}: not found")
    desired = canonicalize(load_ct_config(args.config_file))
    pve_config = PveConfig.from_env()
    client = create_client(pve_config)
    reader = PveReader(client)

    guest = find_target(desired, reader.guests(), confirmer(args.yes))
    if guest is None:
        print(f"No CT matches {args.config_file}; nothing to destroy.")
        return 0
    if desired.get("node") not in (None, guest.node):
        raise PlanError(
            f"CT {guest.vmid} is on node {guest.node!r}, but the configuration says {desired['node']!r}"
        )

    disks = referenced_disks(reader.get(f"nodes/{guest.node}/lxc/{guest.vmid}/config"))
    print(f"CT {guest.vmid} - {guest.name} on node {guest.node} ({guest.status}) will be DESTROYED.")
    print("Its disks are destroyed with it:")
    print("\n".join(f"  {key}: {volume}" for key, volume in disks) or "  (none)")
    print(
        "Also purged from job configurations, with its unreferenced disks (--prune)."
        if args.prune
        else "Job configurations and unreferenced disks are left alone (--prune includes them)."
    )
    if not confirm_destroy(guest, args.yes):
        print("Not confirmed; nothing was destroyed.", file=sys.stderr)
        return 1
    if guest.status == "running":
        how = ask_how_to_stop(guest, args.yes)
        if how is None:
            print("The CT is running; nothing was stopped or destroyed.", file=sys.stderr)
            return 1
        guest = stop_ct(client, guest, force=how == "stop", progress=print)
    destroy_ct(client, guest, prune=args.prune, progress=print)
    return 0


POWER_HELP = {
    "start": "start a stopped CT and wait until it runs",
    "shutdown": "shut a CT down cleanly and wait until it is stopped",
    "stop": "stop a CT at once (like pulling the plug) and wait until it is stopped",
    "restart": "restart (reboot cleanly) a running CT and wait until it runs again",
}


def run_power(args: argparse.Namespace) -> int:
    """``proxmox ct start|shutdown|stop|restart <id>``."""
    client = create_client(PveConfig.from_env())
    guest = find_ct(PveReader(client), vmid=args.id, hostname=None, node=None)
    power_ct(client, guest, args.action, progress=print)
    return 0


def build_power_parser(action: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"proxmox ct {action}", description=POWER_HELP[action].capitalize() + "."
    )
    parser.add_argument("id", type=bounded_int(100, 999999999), metavar="ID", help="the CT's ID")
    parser.set_defaults(handler=run_power, action=action)
    return parser


def build_destroy_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="proxmox ct destroy",
        description=(
            "Destroy the CT that a configuration file describes (found by its vmid, else its "
            "hostname) with the disks its config references. The data is gone for good."
        ),
    )
    parser.add_argument("config_file", type=Path, metavar="CONFIG_FILE")
    parser.add_argument(
        "--prune",
        action="store_true",
        help="also purge the CT from job configurations (backup, replication, HA) and destroy the unreferenced disks it owns",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="do not ask: neither which CT is meant (hostname match) nor for its ID to confirm",
    )
    parser.set_defaults(handler=run_destroy)
    return parser


def hostname_argument(text: str) -> str:
    """An argparse ``type`` for a host name or address to ping (never something like ``-f``)."""
    if not PING_HOST.fullmatch(text):
        raise argparse.ArgumentTypeError(f"not a host name: {text!r}")
    return text


def bounded_int(minimum: int, maximum: int | None = None) -> Callable[[str], int]:
    """An argparse ``type`` for an integer in ``minimum`` .. ``maximum`` (no upper bound: None)."""

    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
        if value < minimum or (maximum is not None and value > maximum):
            bounds = f"{minimum} - {maximum}" if maximum is not None else f">= {minimum}"
            raise argparse.ArgumentTypeError(f"{value} is out of range ({bounds})")
        return value

    return parse


def run_configure(args: argparse.Namespace) -> int:
    """Configure the inside of a CT with pyinfra; pyinfra's exit status.

    This process never opens SSH to the node; with ``pct exec`` pyinfra does, with the login of
    ``PROXMOX_SSH_*``.
    """
    if args.via == VIA_PCT and args.address is not None:
        raise ConfigError("--address has no meaning with --via pct")
    pve_config = PveConfig.from_env()
    return configure_ct(
        pve_config,
        create_client(pve_config),
        infra=args.infra_dir,
        vmid=args.id,
        hostname=args.hostname,
        address=args.address,
        ssh_user=args.ssh_user,
        ssh_port=args.ssh_port,
        extra=args.pyinfra_args,
        wait_timeout=args.wait_timeout,
        via=args.via,
        assume_yes=args.yes,
        ping=args.ping,
    )


def configure_ct(
    pve_config: PveConfig,
    client: Any,
    *,
    infra: Path,
    vmid: int | None = None,
    hostname: str | None = None,
    address: str | None = None,
    ssh_user: str = "root",
    ssh_port: int = 22,
    extra: Sequence[str] = (),
    wait_timeout: float = DEFAULT_WAIT_TIMEOUT,
    via: str = VIA_AUTO,
    assume_yes: bool = False,
    just_booted: bool = False,
    ping: str = INTERNET_HOST,
) -> int:
    """Run the configure routine (``proxmox ct configure``) with the given settings.

    A stopped CT is not waited for: the user is asked whether to start it (``assume_yes``: it is).
    ``just_booted``: the CT was started a moment ago, so the cluster may still list it as stopped;
    it is not asked about and the wait finds out when it runs.
    """
    ssh = SshConfig.from_env(pve_config.host)
    shell = create_shell(pve_config)  # connects only when a command runs
    if shell is None:
        print(
            "Not checking internet access from the CT: no SSH login to the node is configured "
            "(PROXMOX_SSH_PUBKEY)."
        )
    return configure(
        infra=infra,
        reader=PveReader(client),
        vmid=vmid,
        hostname=hostname,
        address=address,
        ssh_user=ssh_user,
        ssh_port=ssh_port,
        extra=extra,
        wait_timeout=wait_timeout,
        progress=lambda message: print(message, flush=True),  # before pyinfra's own output
        via=via,
        node_login=NodeLogin(ssh.host, ssh.user, ssh.port) if ssh else None,
        start=None if just_booted else lambda guest: start_stopped_ct(client, guest, assume_yes),
        internet=(lambda guest: check_internet(shell.run, guest, ping)) if shell else None,
        internet_host=ping,
    )


def start_stopped_ct(client: Any, guest: Guest, assume_yes: bool) -> None:
    """Ask whether to start a stopped CT (default: yes) and start it; PlanError if declined."""
    label = f"CT {guest.vmid} - {guest.name}"
    if not assume_yes:
        if not sys.stdin.isatty():
            raise PlanError(f"{label} is stopped; start it first, or pass --yes to start it")
        answer = input(f"{label} is stopped. Start it? [Y/n] ").strip().lower()
        if answer not in ("", "y", "yes"):
            raise PlanError(f"{label} is stopped; configure needs a running CT")
    start_ct(client, guest.node, guest.vmid, progress=print)


def build_configure_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="proxmox ct configure",
        usage="%(prog)s [-h] [--id ID | --hostname NAME] [options] INFRA_DIR [-- PYINFRA_ARGS ...]",
        description=(
            "Configure the inside of a CT with pyinfra: wait until the CT is running and online "
            "(a stopped CT is started only if you say so), then run pyinfra on INFRA_DIR/deploy.py with "
            "INFRA_DIR/inventories/host.py, or a generated inventory that connects over SSH to the "
            "CT's address (or, if no SSH server answers there, runs pyinfra's commands with pct exec "
            "through SSH to the PVE node). The CT is --id, else --hostname, else vmid/hostname of "
            "INFRA_DIR/ct.hcl. "
            "Everything after -- is passed to pyinfra unchanged (e.g. -- --dry -vv)."
        ),
    )
    identity = parser.add_mutually_exclusive_group()
    identity.add_argument("--id", type=bounded_int(100, 999999999), metavar="ID", help="the CT's ID")
    identity.add_argument("--hostname", metavar="NAME", help="the CT's name on the cluster (exact match)")
    parser.add_argument(
        "--address",
        metavar="HOST",
        help="connect to this host/IP instead of the CT's discovered address (generated inventory only)",
    )
    parser.add_argument(
        "--via",
        choices=VIA_CHOICES,
        default=VIA_AUTO,
        help=(
            "how the generated inventory reaches the CT: ssh (to the CT), pct (pct exec through "
            "SSH to the node as PROXMOX_SSH_USER, root), or auto: ssh if an SSH server answers in "
            "the CT, else pct (default: auto). Ignored with INFRA_DIR/inventories/host.py"
        ),
    )
    parser.add_argument("--ssh-user", default="root", metavar="USER", help="SSH user (generated inventory; default: root)")
    parser.add_argument(
        "--ssh-port", type=bounded_int(1, 65535), default=22, metavar="PORT", help="SSH port (generated inventory; default: 22)"
    )
    parser.add_argument(
        "--wait-timeout",
        type=bounded_int(0),
        default=DEFAULT_WAIT_TIMEOUT,
        metavar="SECONDS",
        help=f"how long to wait for the CT to be running and online (default: {DEFAULT_WAIT_TIMEOUT}; 0: look once)",
    )
    parser.add_argument(
        "--ping",
        type=hostname_argument,
        default=INTERNET_HOST,
        metavar="FQDN",
        help=(
            "the host the CT has to ping (3 times, from inside the CT) before it counts as online "
            f"(default: {INTERNET_HOST})"
        ),
    )
    parser.add_argument(
        "-y", "--yes", action="store_true", help="start the CT without asking if it is stopped"
    )
    parser.add_argument("infra_dir", type=Path, metavar="INFRA_DIR", help="the infra directory (contains deploy.py)")
    parser.set_defaults(handler=run_configure)
    return parser


def parse_configure_arguments(arguments: list[str]) -> argparse.Namespace:
    """Parse ``ct configure`` arguments; everything after the first ``--`` goes to pyinfra."""
    if "--" in arguments:
        cut = arguments.index("--")
        own, extra = arguments[:cut], arguments[cut + 1 :]
    else:
        own, extra = arguments, []
    args = build_configure_parser().parse_args(own)
    args.pyinfra_args = extra
    return args


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="proxmox",
        description="CLI tool to configure my PVE node.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    version_parser = subparsers.add_parser("version", help="print the running Proxmox VE version")
    version_parser.set_defaults(handler=print_version)

    ct_parser = subparsers.add_parser(
        "ct",
        help="plan a container: compare an HCL2 definition with the node (nothing is changed)",
        description=(
            "Compare a container definition with the node and print what would change. This is "
            "always a dry run; it never changes anything on the node. To remove a CT: "
            "proxmox ct destroy CONFIG_FILE [--prune]. Power: proxmox ct "
            "start|shutdown|stop|restart ID. To configure the inside of a running CT "
            "with pyinfra: proxmox ct configure [--id ID | --hostname NAME] INFRA_DIR [-- PYINFRA_ARGS]."
        ),
    )
    ct_parser.add_argument("config_file", nargs="?", type=Path, metavar="CONFIG_FILE")
    ct_parser.add_argument("--json", action="store_true", help="Pretty print the parsed and validated HCL2 configuration as JSON")
    ct_parser.add_argument(
        "--store",
        type=Path,
        metavar="PLAN_FILE",
        help="save the plan to a (binary) file that --apply can use instead of printing it; '-' writes it to standard output",
    )
    ct_parser.add_argument(
        "--apply",
        nargs="?",
        const=True,
        type=Path,
        metavar="PLAN_FILE",
        help=(
            "with CONFIG_FILE: plan and apply right away, without writing a plan file (like "
            "--store - piped into --apply -). With PLAN_FILE ('-': standard input): apply a "
            "stored plan, unless the node changed since the plan was made"
        ),
    )
    ct_parser.add_argument(
        "--boot",
        action="store_true",
        help="with --apply: boot the CT afterwards, whatever `boot` in the configuration says",
    )
    ct_parser.add_argument(
        "--bootstrap",
        action="store_true",
        help=(
            "with --apply: run the `bootstrap` block of the configuration even if the CT already "
            "exists (it runs by default only for a CT that the apply created)"
        ),
    )
    ct_parser.add_argument(
        "--bootstrap-internet",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "with --apply: make the CT reach the internet (ping) before the `booted` scripts of the "
            "bootstrap block run, or not (--no-bootstrap-internet), whatever `bootstrap { internet "
            "{ check } }` says. If it cannot, you are asked whether to run them anyway"
        ),
    )
    ct_parser.add_argument(
        "--configure",
        type=Path,
        metavar="INFRA_DIR",
        help=(
            "with --apply: boot the CT afterwards (like --boot), then configure its inside with "
            "pyinfra, as `proxmox ct configure --id <ID> INFRA_DIR` does with its defaults "
            "(the ID is the one of the CT that was applied, also for a new CT)"
        ),
    )
    ct_parser.add_argument(
        "--ping",
        type=hostname_argument,
        default=None,
        metavar="FQDN",
        help=(
            "with --configure or --bootstrap-internet: the host the CT has to ping to prove "
            f"internet access (default: {INTERNET_HOST}; for the bootstrap: `internet {{ host }}`)"
        ),
    )
    ct_parser.add_argument(
        "--force", action="store_true", help="with --apply PLAN_FILE: apply even if the node has changed"
    )
    ct_parser.add_argument(
        "--destroy-removed-disks",
        action="store_true",
        help=(
            "also DESTROY the disk of every mount point that the configuration removes (without "
            "this, Proxmox keeps it as an unused disk of the CT). Planning only: a stored plan "
            "carries the decision."
        ),
    )
    ct_parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="answer yes when asked whether an existing CT with the same hostname is meant",
    )
    ct_parser.set_defaults(handler=run_ct)

    return parser


def error_locations(error: BaseException) -> list[str]:
    """Where an error was raised (``file:line in function``), then where its causes were.

    Paths are relative to the current directory when they are below it.
    """
    lines = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        traceback = current.__traceback__
        while traceback is not None and traceback.tb_next is not None:
            traceback = traceback.tb_next
        if traceback is not None:
            path = Path(traceback.tb_frame.f_code.co_filename)
            try:
                path = path.relative_to(Path.cwd())
            except ValueError:
                pass
            where = f"{path}:{traceback.tb_lineno} in {traceback.tb_frame.f_code.co_name}"
            lines.append(f"  at {where}" if current is error else f"  caused by {type(current).__name__} at {where}")
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return the process exit code."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:2] == ["ct", "destroy"]:  # `destroy` is a command of `ct`, not a file name
        args = build_destroy_parser().parse_args(arguments[2:])
    elif arguments[:1] == ["ct"] and arguments[1:2] and arguments[1] in POWER_ACTIONS:
        args = build_power_parser(arguments[1]).parse_args(arguments[2:])  # commands, not files
    elif arguments[:2] == ["ct", "configure"]:  # likewise; `./configure` is still a file
        args = parse_configure_arguments(arguments[2:])
    else:
        args = build_parser().parse_args(arguments)
    handler: Callable[[argparse.Namespace], int] = args.handler

    try:
        return handler(args)
    except (
        ConfigError,
        ApplyError,
        PlanError,
        PlanFileError,
        ShellError,
        AuthenticationError,
        ResourceException,
        requests.RequestException,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        for line in error_locations(exc):
            print(line, file=sys.stderr)
        return 1
