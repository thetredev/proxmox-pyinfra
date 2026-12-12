#!/bin/sh
# Generate docs/man/man1/README.md from docs/man/man1/proxmox.1 (run gen/genman-install.sh first).
set -eu

cd "$(dirname "$0")/.."
exec uv run python -m proxmox.docgen manreadme "$@"
