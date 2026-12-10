#!/bin/sh

set -xeu

uv run proxmox -v check --prepare-e2e ${pytest_arguments}
exec uv run pytest ${pytest_arguments} ${@}
