#!/usr/bin/env bash
# Generate docs/reference from src/proxmox, then docs/src (the website source: the reference, the definition files,
# a copy of the coverage report in docs/src/coverage, the version under the repository link) from docs/reference,
# the README and docs/man/man1/README.md (run gen/genman-readme.sh first), then build the site (a clean build) into
# docs/generated.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
# the version shown in the header is `git describe --tags`: fetch the tags first (a warning, not an error, if offline)
git fetch --tags --quiet || echo "warning: could not fetch the tags; the version may be out of date" >&2
uv run python -m proxmox.docgen reference
uv run python -m proxmox.docgen site
uv run --group docs zensical build --clean
