"""Command-line entry point for the proxmox tool."""

import argparse
import sys
from collections.abc import Callable, Sequence

import requests
from proxmoxer import AuthenticationError, ResourceException

from proxmox.config import ConfigError, PveConfig
from proxmox.pve import create_client, get_version


def print_version() -> int:
    """Print the running Proxmox VE version of the configured node."""
    client = create_client(PveConfig.from_env())
    print(get_version(client))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="proxmox",
        description="CLI tool to configure my PVE node.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    version_parser = subparsers.add_parser("version", help="print the running Proxmox VE version")
    version_parser.set_defaults(handler=print_version)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return the process exit code."""
    args = build_parser().parse_args(argv)
    handler: Callable[[], int] = args.handler

    try:
        return handler()
    except (ConfigError, AuthenticationError, ResourceException, requests.RequestException) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
