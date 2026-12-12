#!/usr/bin/env bash
# Generate docs/man/man1/README.md from docs/man/man1/proxmox.1 (run gen/genman-install.sh first).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
exec uv run python -m proxmox.docgen manreadme "$@"
