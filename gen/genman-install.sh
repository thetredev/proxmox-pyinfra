#!/usr/bin/env bash
# Copy the generated manual pages (src/proxmox/data/*.1) to docs/man/man1 with `proxmox man install --path`.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
exec uv run proxmox man install --path docs/man/man1 "$@"
