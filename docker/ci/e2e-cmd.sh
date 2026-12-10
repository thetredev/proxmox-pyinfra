#!/bin/sh
# The tests of the `.test` job. `check --prepare-e2e` is not run here: tests/e2e/test_before_lab.py runs it first
# (with --software when the run has it), so the lab VM is not booted once more just for that.

set -xeu

exec uv run pytest ${pytest_arguments} ${@}
