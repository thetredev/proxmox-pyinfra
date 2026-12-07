"""The commands: each turns its parsed arguments into settings, a connection and options.

This is the only place that reads the environment (``Settings.from_env``, once per command)
and creates the API client and the SSH shell, so tests replace ``create_client`` and
``create_shell`` here.
"""

import argparse
import json
import sys
from collections.abc import Callable

from proxmox.cli.parser import STDIO, ApplyMode, apply_mode
from proxmox.cli.prompts import ask_how_to_stop, confirm_destroy, confirm_start, confirmer, offline_confirmer
from proxmox.config import ConfigError, Settings
from proxmox.configure import VIA_PCT, check_infra_dir, find_ct
from proxmox.ct import load_ct_config, load_ct_config_with_digest
from proxmox.ct_model import canonicalize
from proxmox.ct_state import PveReader
from proxmox.destroy import destroy_ct, referenced_disks
from proxmox.plan import PlanError, build_plan, find_target
from proxmox.plan_render import headline, render_plan, summary
from proxmox.planfile import dumps, load_key, load_or_create_key, read_plan, read_plan_stream, write_plan
from proxmox.power import STOP, power_ct, stop_ct
from proxmox.pve import create_client, get_version
from proxmox.report import Reporter, hide_secrets, use_color
from proxmox.ssh import create_shell
from proxmox.workflow import ApplyOptions, Connection, apply_and_report, configure_ct

Command = Callable[[argparse.Namespace, Reporter], int]


def connect(settings: Settings, *, with_shell: bool) -> Connection:
    """The API client and (if wanted and configured) the SSH shell; nothing connects yet."""
    shell = create_shell(settings.ssh) if with_shell else None
    return Connection(settings, create_client(settings.pve), shell)


def print_version(_args: argparse.Namespace, _reporter: Reporter) -> int:
    """Print the running Proxmox VE version of the configured node."""
    print(get_version(connect(Settings.from_env(), with_shell=False).client))
    return 0


def run_ct(args: argparse.Namespace, reporter: Reporter) -> int:
    """Plan a container (the default), optionally store the plan, or apply it.

    ``--apply`` without a value plans and applies in one go, with nothing written to disk, like
    ``--store -`` piped into ``--apply -``. ``--apply <plan file>`` applies a stored plan.
    """
    mode = apply_mode(args)
    options = apply_options(args, mode)
    if mode is ApplyMode.APPLY_STORED:
        return run_apply_stored(args, options, reporter)
    if args.config_file is None:
        raise ConfigError("give a configuration file to plan, or --apply <plan file>")
    if args.destroy_removed_disks and args.json:
        raise ConfigError("--destroy-removed-disks has no meaning with --json")
    if args.show_sensitive and not args.json:
        raise ConfigError("--show-sensitive only works together with --json")
    if args.trust_plan:
        raise ConfigError("--trust-plan only works together with --apply <plan file>")
    if args.force:
        raise ConfigError("--force only works together with --apply <plan file>")
    if mode is ApplyMode.PLAN_AND_APPLY and args.store is not None:
        raise ConfigError("--store cannot be combined with --apply")
    if not args.config_file.exists():
        raise ConfigError(f"cannot read config file {args.config_file.as_posix()}: not found")

    config, sha256 = load_ct_config_with_digest(args.config_file)  # one read of every file
    if args.json:
        print(json.dumps(config if args.show_sensitive else hide_secrets(config), indent=2))
        return 0

    node = connect(Settings.from_env(), with_shell=True)
    plan = build_plan(
        config,
        PveReader(node.client, node.shell),
        config_path=str(args.config_file),
        config_sha256=sha256,
        confirm=options.confirm,
        destroy_volumes=args.destroy_removed_disks,
    )
    if mode is ApplyMode.PLAN_AND_APPLY:
        if not plan.ok:
            reporter(render_plan(plan, color=reporter.color))
            raise PlanError("not applying a plan that cannot be applied")
        return apply_and_report(plan, node, options, reporter)
    if args.store is None:
        print(render_plan(plan, color=use_color(sys.stdout)))  # the result: on standard output
        return 0 if plan.ok else 1

    # --store: save the plan instead of printing the diff; show the diff only if it cannot be saved
    if not plan.ok:
        reporter(render_plan(plan, color=reporter.color))
        raise PlanError(f"not storing a plan that cannot be applied: {args.store}")
    key = load_or_create_key()
    if args.store == STDIO:
        sys.stdout.buffer.write(dumps(plan, key))
        sys.stdout.buffer.flush()
    else:
        write_plan(plan, args.store, key)
    reporter(f"{headline(plan)}\n{summary(plan)}\nPlan saved to {args.store}")
    return 0


def apply_options(args: argparse.Namespace, mode: ApplyMode) -> ApplyOptions:
    """The apply's options; ``--boot`` and friends belong to ``--apply``.

    The infra directory of ``--configure`` is checked now, so a typo does not surface after the
    CT was already changed.
    """
    if args.ping is not None and args.configure is None and not args.bootstrap_internet:
        raise ConfigError("--ping only works together with --configure or --bootstrap-internet")
    extras = args.boot or args.bootstrap or args.bootstrap_internet is not None or args.configure is not None
    if extras and (mode is ApplyMode.PLAN or args.json):
        raise ConfigError("--boot, --bootstrap, --bootstrap-internet and --configure only work together with --apply")
    return ApplyOptions(
        force=args.force,
        boot=args.boot,
        bootstrap=args.bootstrap,
        bootstrap_internet=args.bootstrap_internet,
        configure=check_infra_dir(args.configure) if args.configure is not None else None,
        ping=args.ping,
        confirm=confirmer(args.yes),
        confirm_offline=offline_confirmer(args.yes),
    )


def run_apply_stored(args: argparse.Namespace, options: ApplyOptions, reporter: Reporter) -> int:
    """Apply a stored plan (``-``: from standard input), unless the node changed since."""
    if args.config_file is not None:
        raise ConfigError("--apply takes a plan file, not a configuration file")
    if args.store is not None:
        raise ConfigError("--store cannot be combined with --apply")
    if args.destroy_removed_disks:
        raise ConfigError("--destroy-removed-disks belongs to planning; a stored plan carries it")
    key = load_key()
    if args.apply == STDIO:
        plan = read_plan_stream(sys.stdin.buffer, key, trust=args.trust_plan)
    else:
        plan = read_plan(args.apply, key, trust=args.trust_plan)
    return apply_and_report(plan, connect(Settings.from_env(), with_shell=True), options, reporter)


def run_destroy(args: argparse.Namespace, reporter: Reporter) -> int:
    """Destroy the CT that a configuration file describes (it only needs ``vmid`` or ``hostname``)."""
    if not args.config_file.exists():
        raise ConfigError(f"cannot read config file {args.config_file.as_posix()}: not found")
    desired = canonicalize(load_ct_config(args.config_file))
    client = connect(Settings.from_env(), with_shell=False).client
    reader = PveReader(client)

    guest = find_target(desired, reader.guests(), confirmer(args.yes))
    if guest is None:
        reporter(f"No CT matches {args.config_file}; nothing to destroy.")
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
    if not confirm_destroy(guest, args.yes):
        raise PlanError("not confirmed; nothing was destroyed")
    if guest.status == "running":
        how = ask_how_to_stop(guest, args.yes)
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
    return configure_ct(
        connect(Settings.from_env(), with_shell=True),
        reporter,
        infra=args.infra_dir,
        vmid=args.id,
        hostname=args.hostname,
        address=args.address,
        ssh_user=args.ssh_user,
        ssh_port=args.ssh_port,
        extra=args.pyinfra_args,
        wait_timeout=args.wait_timeout,
        via=args.via,
        start_stopped=lambda guest: confirm_start(guest, args.yes),
        ping=args.ping,
    )


# The `run` default of each parser -> the function (by name: looked up when it runs).
COMMANDS = {
    "version": "print_version",
    "ct": "run_ct",
    "destroy": "run_destroy",
    "power": "run_power",
    "configure": "run_configure",
}
