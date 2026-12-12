#!/bin/sh
# Copy the generated manual pages (src/proxmox/data/*.1) to docs/man/man1 with `proxmox man install --path`.
set -eu

cd "$(dirname "$0")/.."
exec uv run proxmox man install --path docs/man/man1 "$@"
