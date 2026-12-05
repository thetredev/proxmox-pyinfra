"""Thin wrapper around the Proxmox VE API via proxmoxer."""

from proxmoxer import ProxmoxAPI

from proxmox.config import PveConfig


def create_client(config: PveConfig) -> ProxmoxAPI:
    """Create an API client authenticated with the configured API token."""
    return ProxmoxAPI(
        config.host,
        user=config.user,
        token_name=config.token_name,
        token_value=config.token_value,
        verify_ssl=config.verify_ssl,
    )


def get_version(client: ProxmoxAPI) -> str:
    """Return the running Proxmox VE version, e.g. ``"8.2.4"``."""
    response = client.version.get()
    return str(response["version"])
