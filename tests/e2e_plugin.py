"""pytest plugin: the end-to-end tests (``tests/e2e/``), a developer-only option.

``pytest --end-to-end`` boots the Proxmox lab VM (see ``e2e_lab``) once, runs the tests of ``tests/e2e/`` against
it as the last tests of the run, and shuts the VM down. Without the option they are skipped and the VM never
starts. They call ``proxmox.cli.main`` in this process, so they are part of the coverage results.
"""

from pathlib import Path

import pytest

from e2e_lab import LabConfig, e2e_environment, prerequisites

OPTION = "--end-to-end"
E2E_DIR = Path(__file__).parent / "e2e"
MARKER = "end_to_end"


def enabled(config: pytest.Config) -> bool:
    return bool(config.getoption("end_to_end"))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("end-to-end").addoption(
        OPTION,
        action="store_true",
        default=False,
        dest="end_to_end",
        help=(
            "developer only: boot the Proxmox lab VM with QEMU (PROXMOX_E2E_IMAGE, default "
            "/var/lib/pve-lab/pve.qcow2) and run the tests of tests/e2e/ against it, last, with coverage"
        ),
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", f"{MARKER}: runs against the Proxmox lab VM (only with {OPTION})")
    if enabled(config):
        problems = prerequisites(LabConfig.from_env(e2e_environment()))
        if problems:
            raise pytest.UsageError(f"{OPTION}: " + "; ".join(problems))


def is_end_to_end(path: Path) -> bool:
    return E2E_DIR in path.parents


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark the end-to-end tests, skip them without the option, and run them after everything else."""
    end_to_end = [item for item in items if is_end_to_end(item.path)]
    for item in end_to_end:
        item.add_marker(MARKER)
        if not enabled(config):
            item.add_marker(pytest.mark.skip(reason=f"end-to-end tests need {OPTION}"))
    items[:] = [item for item in items if item not in end_to_end] + end_to_end
