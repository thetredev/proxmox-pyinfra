"""The command line: arguments, options and which command they select.

``ct`` takes a positional configuration file, so its commands (``destroy``, ``start``, ...,
``configure``) are told apart by hand before argparse sees the arguments (``./configure`` is
still a file). The options ``-v``/``--verbose``, ``-q``/``--quiet``, ``--debug`` and
``--log-file PATH`` work with every command and anywhere before a ``--``.
"""

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from proxmox.configure import DEFAULT_WAIT_TIMEOUT, INTERNET_HOST, VIA_AUTO, VIA_CHOICES
from proxmox.ct_validation import MAX_VMID, MIN_VMID, PING_HOST
from proxmox.power import ACTIONS as POWER_ACTIONS
from proxmox.report import DEBUG, NORMAL, QUIET, VERBOSE

STDIO = Path("-")  # as a --store or --apply value: standard output / standard input (binary)


class ApplyMode(StrEnum):
    """What ``proxmox ct`` does: plan (the default), plan and apply, or apply a stored plan."""

    PLAN = "plan"
    PLAN_AND_APPLY = "plan and apply"  # --apply without a value
    APPLY_STORED = "apply stored"  # --apply PLAN_FILE


def apply_mode(args: argparse.Namespace) -> ApplyMode:
    """``--apply`` is None (not given), True (no value) or the plan file; say which as a mode."""
    if args.apply is None:
        return ApplyMode.PLAN
    if args.apply is True:
        return ApplyMode.PLAN_AND_APPLY
    return ApplyMode.APPLY_STORED


@dataclass(frozen=True, slots=True)
class GlobalOptions:
    verbosity: int = NORMAL
    log_file: Path | None = None

    @property
    def debug(self) -> bool:
        return self.verbosity >= DEBUG


_VERBOSITY = {"-q": QUIET, "--quiet": QUIET, "-v": VERBOSE, "--verbose": VERBOSE, "--debug": DEBUG}


def split_global_options(arguments: Sequence[str]) -> tuple[GlobalOptions, list[str]]:
    """Take the options that every command has out of ``arguments`` (up to a ``--``)."""
    verbosity = NORMAL
    log_file: Path | None = None
    rest: list[str] = []
    items = iter(arguments)
    for argument in items:
        if argument == "--":
            rest += [argument, *items]
            break
        if argument in _VERBOSITY:
            wanted = _VERBOSITY[argument]
            verbosity = min(verbosity, wanted) if wanted == QUIET else max(verbosity, wanted)
        elif argument == "--log-file" or argument.startswith("--log-file="):
            value = argument.partition("=")[2] if "=" in argument else next(items, "")
            if not value:
                raise SystemExit(_usage_error("--log-file needs a file name"))
            log_file = Path(value)
        else:
            rest.append(argument)
    return GlobalOptions(verbosity, log_file), rest


def _usage_error(message: str) -> str:
    return f"proxmox: error: {message}"


def _add_global_options(parser: argparse.ArgumentParser) -> None:
    """Documented here for --help; they are taken out before parsing (``split_global_options``)."""
    group = parser.add_argument_group("options of every command")
    group.add_argument("-v", "--verbose", action="store_true", help="also show every API call and SSH command")
    group.add_argument("-q", "--quiet", action="store_true", help="only show warnings and errors (and results)")
    group.add_argument("--debug", action="store_true", help="like -v, and show where an error was raised")
    group.add_argument("--log-file", metavar="PATH", help="also write everything (debug level) to this file")


CONFIGURE_FLAG = "--configure"


def _own_arguments(arguments: list[str]) -> list[str]:
    """The arguments before the first ``--`` (the rest belongs to pyinfra)."""
    return arguments[: arguments.index("--")] if "--" in arguments else arguments


def _without_configure_flag(arguments: list[str]) -> list[str]:
    """``proxmox ct --configure ...`` is ``proxmox ct configure ...``; it never goes with ``--apply``."""
    own = _own_arguments(arguments)
    if "--apply" in own or any(argument.startswith("--apply=") for argument in own):
        raise SystemExit(_usage_error("--configure cannot be combined with --apply"))
    position = arguments.index(CONFIGURE_FLAG)
    return arguments[:position] + arguments[position + 1 :]


def parse_arguments(arguments: list[str]) -> argparse.Namespace:
    """The command and its arguments; argparse exits on a usage error, as usual."""
    if arguments[:2] == ["ct", "destroy"]:  # `destroy` is a command of `ct`, not a file name
        return build_destroy_parser().parse_args(arguments[2:])
    if arguments[:1] == ["ct"] and arguments[1:2] and arguments[1] in POWER_ACTIONS:
        return build_power_parser(arguments[1]).parse_args(arguments[2:])  # commands, not files
    if arguments[:2] == ["ct", "configure"]:  # likewise; `./configure` is still a file
        return parse_configure_arguments(arguments[2:])
    if arguments[:1] == ["ct"] and CONFIGURE_FLAG in _own_arguments(arguments[1:]):
        return parse_configure_arguments(_without_configure_flag(arguments[1:]))
    return build_parser().parse_args(arguments)


POWER_HELP = {
    "start": "start a stopped CT and wait until it runs",
    "shutdown": "shut a CT down cleanly and wait until it is stopped",
    "stop": "stop a CT at once (like pulling the plug) and wait until it is stopped",
    "restart": "restart (reboot cleanly) a running CT and wait until it runs again",
}


def build_power_parser(action: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"proxmox ct {action}", description=POWER_HELP[action].capitalize() + ".")
    parser.add_argument("id", type=VMID_ARG, metavar="ID", help="the CT's ID")
    _add_global_options(parser)
    parser.set_defaults(run="power", action=action)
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
        help=(
            "also purge the CT from job configurations (backup, replication, HA) and destroy the "
            "unreferenced disks it owns"
        ),
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="do not ask: neither which CT is meant (hostname match) nor for its ID to confirm",
    )
    _add_global_options(parser)
    parser.set_defaults(run="destroy")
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


VMID_ARG = bounded_int(MIN_VMID, MAX_VMID)  # an argparse type for a CT ID


def build_configure_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="proxmox ct --configure",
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
    identity.add_argument("--id", type=VMID_ARG, metavar="ID", help="the CT's ID")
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
    parser.add_argument(
        "--ssh-user", default="root", metavar="USER", help="SSH user (generated inventory; default: root)"
    )
    parser.add_argument(
        "--ssh-port",
        type=bounded_int(1, 65535),
        default=22,
        metavar="PORT",
        help="SSH port (generated inventory; default: 22)",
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
    parser.add_argument("-y", "--yes", action="store_true", help="start the CT without asking if it is stopped")
    parser.add_argument("infra_dir", type=Path, metavar="INFRA_DIR", help="the infra directory (contains deploy.py)")
    _add_global_options(parser)
    parser.set_defaults(run="configure")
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
        description=(
            "proxmox-pyinfra: manage Proxmox VE containers (CTs) from HCL2 definitions, like Terraform, "
            "and configure their inside with pyinfra."
        ),
    )
    _add_global_options(parser)
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    version_parser = subparsers.add_parser("version", help="print the running Proxmox VE version")
    version_parser.set_defaults(run="version")

    ct_parser = subparsers.add_parser(
        "ct",
        help="plan a container: compare an HCL2 definition with the node (nothing is changed)",
        description=(
            "Compare a container definition with the node and print what would change. This is "
            "always a dry run; it never changes anything on the node. To remove a CT: "
            "proxmox ct destroy CONFIG_FILE [--prune]. Power: proxmox ct "
            "start|shutdown|stop|restart ID. To configure the inside of a running CT "
            "with pyinfra: proxmox ct --configure [--id ID | --hostname NAME] INFRA_DIR [-- PYINFRA_ARGS]."
        ),
    )
    ct_parser.add_argument("config_file", nargs="?", type=Path, metavar="CONFIG_FILE")
    ct_parser.add_argument(
        "--json", action="store_true", help="Pretty print the parsed and validated HCL2 configuration as JSON"
    )
    ct_parser.add_argument(
        "--store",
        type=Path,
        metavar="PLAN_FILE",
        help=(
            "save the plan to a (binary) file that --apply can use instead of printing it; '-' writes "
            "it to standard output"
        ),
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
        "--configure",
        action="store_true",
        help=(
            "configure the inside of a running CT with pyinfra instead of planning: proxmox ct --configure "
            "[--id ID | --hostname NAME] INFRA_DIR [-- PYINFRA_ARGS] (see proxmox ct --configure -h). "
            "Cannot be combined with --apply. Documented here only: it is handled before this parser runs"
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
        "--ping",
        type=hostname_argument,
        default=None,
        metavar="FQDN",
        help=(
            "with --bootstrap-internet: the host the CT has to ping to prove "
            f"internet access (default: {INTERNET_HOST}; for the bootstrap: `internet {{ host }}`)"
        ),
    )
    ct_parser.add_argument(
        "--force", action="store_true", help="with --apply PLAN_FILE: apply even if the node has changed"
    )
    ct_parser.add_argument(
        "--trust-plan",
        action="store_true",
        help=(
            "with --apply PLAN_FILE: apply a plan that is not signed with this machine's plan key "
            "(~/.config/proxmox/plan.key), e.g. one stored elsewhere. Only for plan files you trust"
        ),
    )
    ct_parser.add_argument(
        "--show-sensitive",
        action="store_true",
        help="with --json: print secrets (the root password) as they are, instead of (sensitive)",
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
    _add_global_options(ct_parser)
    ct_parser.set_defaults(run="ct")

    return parser
