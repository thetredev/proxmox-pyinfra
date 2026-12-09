"""Run the CLI in the shape of the tests: plan into a file, then apply that file."""

from pathlib import Path

from proxmox import cli

PLAN_FILE = "plan.bin"  # in the test's own temporary directory (tests/conftest.py)


def plan_and_apply(config: str | Path, *options: str, yes: bool = True) -> int:
    """``proxmox ct plan CONFIG -o plan.bin`` then ``proxmox ct apply plan.bin OPTIONS``.

    The first non-zero exit status (of the plan or of the apply) is returned.
    """
    answer = ["--yes"] if yes else []
    status = cli.main(["ct", "plan", str(config), *answer, "--output", PLAN_FILE])
    if status != 0:
        return status
    return cli.main(["ct", "apply", PLAN_FILE, *answer, *options])
