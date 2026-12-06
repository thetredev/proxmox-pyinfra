import pytest
from proxmoxer import ResourceException

from proxmox.config import PveConfig
from proxmox.pve import create_client, get_version


def make_config(verify_ssl: bool = True) -> PveConfig:
    return PveConfig(
        host="pve.example.invalid",
        user="root@pam",
        token_name="proxmox-cli",
        token_value="secret",
        verify_ssl=verify_ssl,
    )


def test_create_client_passes_token_credentials(fake_proxmox_api):
    client = create_client(make_config(verify_ssl=False))

    assert client is fake_proxmox_api.instances[0]
    assert client.host == "pve.example.invalid"
    assert client.kwargs == {
        "user": "root@pam",
        "token_name": "proxmox-cli",
        "token_value": "secret",
        "verify_ssl": False,
    }


def test_get_version_returns_version_string(fake_proxmox_api):
    client = create_client(make_config())

    print(get_version(client))
    assert get_version(client) == "8.2.4"


def test_get_version_propagates_api_errors(fake_proxmox_api):
    fake_proxmox_api.error = ResourceException(403, "Forbidden", "invalid token")
    client = create_client(make_config())

    with pytest.raises(ResourceException, match="Forbidden"):
        get_version(client)


def test_tests_cannot_create_a_real_api_client():
    from proxmox.config import PveConfig

    config = PveConfig(host="h", user="u", token_name="t", token_value="v")

    with pytest.raises(AssertionError, match="real Proxmox API client"):
        create_client(config)
