"""The commands: each turns its parsed arguments into settings, a connection and options.

This is the only place that reads the environment (``Settings.from_env``, once per command)
and creates the API client and the SSH shell, so tests replace ``create_client`` and
``create_shell`` here.
"""

import argparse
import json
import sys
from collections.abc import Callable
from importlib.metadata import version as installed_version
from pathlib import Path

from proxmox.cli.parser import STDIO
from proxmox.cli.prompts import ask_how_to_stop, confirm_destroy, confirm_start, confirmer, offline_confirmer
from proxmox.config import ConfigError, Settings
from proxmox.configure import VIA_PCT, check_infra_dir, find_ct
from proxmox.ct import load_ct_config, load_ct_config_with_digest
from proxmox.ct_model import canonicalize
from proxmox.ct_state import GuestStatus, PveReader
from proxmox.destroy import destroy_ct, referenced_disks
from proxmox.plan import Confirm, Plan, PlanError, build_plan, find_target
from proxmox.plan_render import headline, render_plan, summary
from proxmox.planfile import dumps, load_key, load_or_create_key, read_plan, read_plan_stream, write_plan
from proxmox.power import STOP, power_ct, stop_ct
from proxmox.pve import create_client, get_version
from proxmox.report import Reporter, hide_secrets, use_color
from proxmox.ssh import create_shell
from proxmox.workflow import ApplyOptions, Connection, apply_and_report, configure_ct

Command = Callable[[argparse.Namespace, Reporter], int]


def tool_version() -> str:
    """The version of the installed ``proxmox-cli`` distribution (``version`` in ``pyproject.toml``)."""
    return installed_version("proxmox-cli")


def connect(settings: Settings, *, with_shell: bool) -> Connection:
    """The API client and (if wanted and configured) the SSH shell; nothing connects yet."""
    shell = create_shell(settings.ssh) if with_shell else None
    return Connection(settings, create_client(settings.pve), shell)


def print_tool_version(_args: argparse.Namespace, _reporter: Reporter) -> int:
    """Print the version of this tool, as ``pyproject.toml`` says (the installed metadata)."""
    print(tool_version())
    return 0


def print_pve_version(_args: argparse.Namespace, _reporter: Reporter) -> int:
    """Print the running Proxmox VE version of the configured node."""
    print(get_version(connect(Settings.from_env(), with_shell=False).client))
    return 0


def _assume_yes(args: argparse.Namespace) -> bool:
    """``--yes`` or ``--force``: yes/no questions are answered yes."""
    return args.yes or args.force


def _require_file(path: Path) -> None:
    if not path.exists():
        raise ConfigError(f"cannot read config file {path.as_posix()}: not found")


def run_validate(args: argparse.Namespace, reporter: Reporter) -> int:
    """``proxmox ct validate``: parse and check the file; with ``--json`` print the configuration."""
    if args.show_sensitive and not args.json:
        raise ConfigError("--show-sensitive only works together with --json")
    _require_file(args.config_file)
    config = load_ct_config(args.config_file)
    if args.json:
        print(json.dumps(config if args.show_sensitive else hide_secrets(config), indent=2))
    else:
        reporter(f"{args.config_file} is valid.")
    return 0


def make_plan(
    config_file: Path, *, confirm: Confirm, destroy_volumes: bool = False, vmid: int | None = None
) -> tuple[Plan, Connection]:
    """Read ``config_file`` (a bad file is reported before anything connects), then plan it against the node.

    Returns the plan and the connection that planned it (planning only reads).
    """
    _require_file(config_file)
    config, sha256 = load_ct_config_with_digest(config_file)  # one read of every file
    node = connect(Settings.from_env(), with_shell=True)
    plan = build_plan(
        config,
        PveReader(node.client, node.shell),
        config_path=str(config_file),
        config_sha256=sha256,
        confirm=confirm,
        destroy_volumes=destroy_volumes,
        vmid=vmid,
    )
    return plan, node


def run_plan(args: argparse.Namespace, reporter: Reporter) -> int:
    """``proxmox ct plan``: compare the file with the node; print the diff or store it as a diff file."""
    plan, _node = make_plan(
        args.config_file,
        confirm=confirmer(_assume_yes(args)),
        destroy_volumes=args.destroy_removed_disks,
        vmid=args.id,
    )
    if args.output is None:
        print(render_plan(plan, color=use_color(sys.stdout)))  # the result: on standard output
        return 0 if plan.ok else 1

    # --output: save the plan instead of printing the diff; show the diff only if it cannot be saved
    if not plan.ok:
        reporter(render_plan(plan, color=reporter.color))
        raise PlanError(f"not storing a plan that cannot be applied: {args.output}")
    key = load_or_create_key()
    if args.output == STDIO:
        sys.stdout.buffer.write(dumps(plan, key))
        sys.stdout.buffer.flush()
    else:
        write_plan(plan, args.output, key)
    reporter(f"{headline(plan)}\n{summary(plan)}\nPlan saved to {args.output}")
    return 0


def apply_options(args: argparse.Namespace) -> ApplyOptions:
    """The apply's options (and which options go with ``--plan``).

    The infra directory of ``--configure`` is checked now, so a typo does not surface after the
    CT was already changed.
    """
    if args.ping_given and args.configure is None and not args.bootstrap_internet:
        raise ConfigError("--ping only works together with --configure or --bootstrap-internet")
    if args.plan and (args.replan or args.trust_plan):
        raise ConfigError("--replan and --trust-plan belong to a diff file; with --plan the plan is made just now")
    return ApplyOptions(
        replan=args.replan,
        boot=args.boot,
        bootstrap=args.bootstrap,
        bootstrap_internet=args.bootstrap_internet,
        configure=check_infra_dir(args.configure) if args.configure is not None else None,
        wait_timeout=args.wait_timeout,
        ping=args.ping if args.ping_given else None,  # None: the bootstrap block's host, else the default
        confirm=confirmer(_assume_yes(args)),
        confirm_offline=offline_confirmer(_assume_yes(args)),
    )


def run_apply(args: argparse.Namespace, reporter: Reporter) -> int:
    """``proxmox ct apply``: apply a diff file (``-``: from standard input), unless the node changed since."""
    options = apply_options(args)
    if args.plan:
        plan, node = make_plan(args.diff_file, confirm=options.confirm)
        if not plan.ok:
            reporter(render_plan(plan, color=reporter.color))
            raise PlanError("not applying a plan that cannot be applied")
        return apply_and_report(plan, node, options, reporter)
    key = load_key()
    if args.diff_file == STDIO:
        plan = read_plan_stream(sys.stdin.buffer, key, trust=args.trust_plan)
    else:
        plan = read_plan(args.diff_file, key, trust=args.trust_plan)
    return apply_and_report(plan, connect(Settings.from_env(), with_shell=True), options, reporter)


def run_destroy(args: argparse.Namespace, reporter: Reporter) -> int:
    """Destroy the CT of ``--id``, of ``--hostname``, or that a configuration file describes.

    With ``--id`` or ``--hostname`` the file is not read; the file only needs ``vmid`` or ``hostname``.
    """
    if args.id is not None:
        desired, source = {"vmid": args.id}, f"ID {args.id}"
    elif args.hostname is not None:
        desired, source = {"hostname": args.hostname}, f"hostname {args.hostname!r}"
    elif args.config_file is None:
        raise ConfigError("say which CT to destroy: give a CONFIG_FILE, or --id, or --hostname")
    else:
        _require_file(args.config_file)
        desired, source = canonicalize(load_ct_config(args.config_file)), str(args.config_file)
    client = connect(Settings.from_env(), with_shell=False).client
    reader = PveReader(client)

    guest = find_target(desired, reader.guests(), confirmer(_assume_yes(args)))
    if guest is None:
        reporter(f"No CT matches {source}; nothing to destroy.")
        return 0
    if desired.get("node") not in (None, guest.node):
        raise PlanError(f"CT {guest.vmid} is on node {guest.node!r}, but the configuration says {desired['node']!r}")

    disks = referenced_disks(reader.get(f"nodes/{guest.node}/lxc/{guest.vmid}/config"))
    reporter(f"{guest.label} on node {guest.node} ({guest.status}) will be DESTROYED.")
    reporter("Its disks are destroyed with it:")
    reporter("\n".join(f"  {key}: {volume}" for key, volume in disks) or "  (none)")
    reporter(
        "Also purged from job configurations, with its unreferenced disks (--prune)."
        if args.prune
        else "Job configurations and unreferenced disks are left alone (--prune includes them)."
    )
    # --id is the ID typed on the command line: asking for it again would confirm nothing new
    if not confirm_destroy(guest, args.force or args.id is not None):
        raise PlanError("not confirmed; nothing was destroyed")
    if guest.status == GuestStatus.RUNNING:
        how = ask_how_to_stop(guest, _assume_yes(args))
        if how is None:
            raise PlanError("the CT is running; nothing was stopped or destroyed")
        guest = stop_ct(client, guest, force=how == STOP, progress=reporter)
    destroy_ct(client, guest, prune=args.prune, progress=reporter)
    return 0


def run_power(args: argparse.Namespace, reporter: Reporter) -> int:
    """``proxmox ct start|shutdown|stop|restart <id>``."""
    client = connect(Settings.from_env(), with_shell=False).client
    guest = find_ct(PveReader(client), vmid=args.id, hostname=None, node=None)
    power_ct(client, guest, args.action, progress=reporter)
    return 0


def run_configure(args: argparse.Namespace, reporter: Reporter) -> int:
    """Configure the inside of a CT with pyinfra; pyinfra's exit status.

    With ``pct exec``, pyinfra opens its own SSH connection to the node (``PROXMOX_SSH_*``); this
    process only uses SSH for the internet check.
    """
    if args.via == VIA_PCT and args.address is not None:
        raise ConfigError("--address has no meaning with --via pct")
    _require_file(args.config_file)
    desired = canonicalize(load_ct_config(args.config_file))
    vmid = desired.get("vmid")
    return configure_ct(
        connect(Settings.from_env(), with_shell=True),
        reporter,
        infra=args.infra,
        vmid=vmid,
        hostname=None if vmid is not None else desired.get("hostname"),
        address=args.address,
        ssh_user=args.ssh_user,
        ssh_port=args.ssh_port,
        extra=args.pyinfra_args,
        wait_timeout=args.wait_timeout,
        via=args.via,
        start_stopped=(lambda guest: None) if args.boot else (lambda guest: confirm_start(guest, _assume_yes(args))),
        ping=args.ping,
    )


# The `run` default of each parser -> the function (by name: looked up when it runs).
COMMANDS = {
    "version": "print_tool_version",
    "pve_version": "print_pve_version",
    "validate": "run_validate",
    "plan": "run_plan",
    "apply": "run_apply",
    "destroy": "run_destroy",
    "power": "run_power",
    "configure": "run_configure",
}
