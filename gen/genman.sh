#!/usr/bin/env bash
# Regenerate the manual page src/proxmox/data/proxmox.1 from the command line definition and configs/*.hcl.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
exec uv run python -m proxmox.manpage "$@"
