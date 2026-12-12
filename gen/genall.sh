#!/usr/bin/env bash
# Everything generated: the manual pages, their copies in docs/man/man1 and README.md there, docs/reference, docs/src.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
gen/genman.sh
gen/genman-install.sh
gen/genman-readme.sh
gen/gendocs.sh
