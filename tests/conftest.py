import logging
import socket
import time
from pathlib import Path
from typing import Any

import pytest
import requests

from coverage_report import remove_coverage_gitignore
from proxmox import pve

pytest_plugins = ["e2e_plugin"]  # --end-to-end: the tests of tests/e2e/, against a lab VM


def pytest_unconfigure(config: pytest.Config) -> None:
    """Runs after pytest-cov wrote the HTML report: drop the .gitignore it adds (`coverage/` is git-ignored)."""
    remove_coverage_gitignore(config.rootpath)


def is_end_to_end(request: pytest.FixtureRequest) -> bool:
    """The end-to-end tests talk to a real (lab) node: the guards below do not apply to them."""
    return request.node.get_closest_marker("end_to_end") is not None


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run every test in an empty directory so no real ``.env`` is picked up.

    The plan key (``~/.config/proxmox/plan.key``) goes to a directory of the test as well.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    return tmp_path


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> list[float]:
    """Tests never sleep: ``time.sleep`` returns at once (the code looks it up when it sleeps).

    A test that asks for more than 30 seconds in total is stuck in a wait loop with the real
    clock: it fails instead of running until the loop's timeout. Tests that wait pass a ``Timing``.
    """
    asked: list[float] = []
    if is_end_to_end(request):
        return asked

    def sleep(seconds: float) -> None:
        asked.append(seconds)
        if sum(asked) > 30:
            raise AssertionError(f"a test waited {sum(asked):g} seconds with the real clock; pass a Timing")

    monkeypatch.setattr(time, "sleep", sleep)
    return asked


@pytest.fixture(autouse=True)
def reset_logging():
    """``cli.main`` sets up the ``proxmox`` logger; give every test a fresh one (caplog sees it)."""
    yield
    for name in ("proxmox", "paramiko"):
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
        logger.setLevel(logging.NOTSET)
        logger.propagate = True


@pytest.fixture(autouse=True)
def forbid_real_pve(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Make it impossible for a test to talk to a real Proxmox API.

    Tests that need a client use ``fake_proxmox_api`` (which replaces this guard) or patch
    ``proxmox.cli.commands.create_client`` with a fake.
    """

    if is_end_to_end(request):
        return

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a test tried to create a real Proxmox API client")

    monkeypatch.setattr(pve, "ProxmoxAPI", refuse)


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Make it impossible for a test to open a network connection by accident (SSH probes).

    A test that needs a real connection to a local socket passes its own ``connect``.
    """

    if is_end_to_end(request):
        return

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(f"a test tried to open a network connection: {args}")

    monkeypatch.setattr(socket, "create_connection", refuse)


class FakeVersionEndpoint:
    def __init__(self, response: Any, error: Exception | None) -> None:
        self._response = response
        self._error = error

    def get(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._response


class FakeEndpoint:
    def __init__(self, response: Any, error: Exception | None = None):
        self._response = response
        self._error = error

    def get(self, **params: Any) -> Any:
        if self._error:
            raise self._error
        return self._response


class FakeProxmoxAPI:
    """Stand-in for ``proxmoxer.ProxmoxAPI`` that never touches the network."""

    instances: list[FakeProxmoxAPI] = []
    responses: dict[str, Any] = {}
    error: Exception | None = None

    def __init__(self, host: str, **kwargs: Any) -> None:
        self.host = host
        self.kwargs = kwargs
        self.version = FakeVersionEndpoint(self.responses, self.error)
        self._store = {"session": requests.Session()}  # proxmoxer keeps its requests session here
        FakeProxmoxAPI.instances.append(self)

    def __call__(self, path: str) -> FakeEndpoint:
        return FakeEndpoint(
            self.responses.get(path, []),
            self.error,
        )


@pytest.fixture
def fake_proxmox_api(monkeypatch: pytest.MonkeyPatch) -> type[FakeProxmoxAPI]:
    FakeProxmoxAPI.instances = []
    FakeProxmoxAPI.responses = {
        "version": "8.2.4",
        "nodes": [
            {"node": "pve1"},
        ],
        "cluster/resources": [],
        "nodes/pve1/storage": [
            {
                "storage": "local",
                "type": "dir",
                "active": 1,
                "enabled": 1,
                "content": "iso,vztmpl,backup",
            },
            {
                "storage": "ct",
                "type": "zfs",
                "active": 1,
                "enabled": 1,
                "content": "images,rootdir",
            },
        ],
        "nodes/pve1/network": [
            {
                "iface": "vmbr0",
                "type": "bridge",
                "active": 1,
                "autostart": 1,
            },
        ],
        "nodes/pve1/storage/local/content": [
            {
                "volid": "local:vztmpl/almalinux-9-default_20240911_amd64.tar.xz",
                "content": "vztmpl",
                "format": "tgz",
            },
        ],
    }
    FakeProxmoxAPI.error = None
    monkeypatch.setattr(pve, "ProxmoxAPI", FakeProxmoxAPI)
    return FakeProxmoxAPI


@pytest.fixture
def pve_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Set all PROXMOX_* variables to valid values and return them."""
    values = {
        "PROXMOX_HOST": "pve.example.invalid",
        "PROXMOX_USER": "root@pam",
        "PROXMOX_TOKEN_NAME": "proxmox-cli",
        "PROXMOX_TOKEN_VALUE": "00000000-0000-0000-0000-000000000000",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    for name in ("PROXMOX_VERIFY_SSL", "PROXMOX_SSH_PUBKEY", "PROXMOX_SSH_USER", "PROXMOX_SSH_PORT"):
        monkeypatch.delenv(name, raising=False)
    return values
