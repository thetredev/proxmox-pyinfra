from pathlib import Path
from typing import Any

import pytest

from proxmox import pve


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run every test in an empty directory so no real ``.env`` is picked up."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


class FakeVersionEndpoint:
    def __init__(self, response: Any, error: Exception | None) -> None:
        self._response = response
        self._error = error

    def get(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._response


class FakeProxmoxAPI:
    """Stand-in for ``proxmoxer.ProxmoxAPI`` that never touches the network."""

    instances: list["FakeProxmoxAPI"] = []
    response: Any = {"version": "8.2.4", "release": "8.2", "repoid": "abc"}
    error: Exception | None = None

    def __init__(self, host: str, **kwargs: Any) -> None:
        self.host = host
        self.kwargs = kwargs
        self.version = FakeVersionEndpoint(self.response, self.error)
        FakeProxmoxAPI.instances.append(self)


@pytest.fixture
def fake_proxmox_api(monkeypatch: pytest.MonkeyPatch) -> type[FakeProxmoxAPI]:
    FakeProxmoxAPI.instances = []
    FakeProxmoxAPI.response = {"version": "8.2.4", "release": "8.2", "repoid": "abc"}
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
    monkeypatch.delenv("PROXMOX_VERIFY_SSL", raising=False)
    return values
