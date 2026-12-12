#!/bin/sh
# Regenerate the manual page src/proxmox/data/proxmox.1 from the command line definition and configs/*.hcl.
set -eu

cd "$(dirname "$0")/.."
exec uv run python -m proxmox.manpage "$@"
