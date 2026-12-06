"""Command-line entry point for the proxmox tool."""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import requests
from proxmoxer import AuthenticationError, ResourceException

from proxmox.config import ConfigError, PveConfig
from proxmox.ct import load_ct_config
from proxmox.pve import create_client, get_version


def print_version(_args: argparse.Namespace) -> int:
    """Print the running Proxmox VE version of the configured node."""
    client = create_client(PveConfig.from_env())
    print(get_version(client))
    return 0


def print_ct_config(args: argparse.Namespace) -> int:
    """Parse an HCL2 CT definition and print it as JSON."""
    config = load_ct_config(args.config_file)
    print(json.dumps(config, indent=2))
    return 0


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
        help="parse an HCL2 container definition and print it as JSON",
    )
    ct_parser.add_argument("config_file", type=Path, metavar="CONFIG_FILE")
    ct_parser.set_defaults(handler=print_ct_config)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return the process exit code."""
    args = build_parser().parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = args.handler

    try:
        return handler(args)
    except (ConfigError, AuthenticationError, ResourceException, requests.RequestException) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
