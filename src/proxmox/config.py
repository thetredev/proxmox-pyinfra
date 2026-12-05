"""Configuration for connecting to the Proxmox VE API, read from environment variables."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

ENV_HOST = "PROXMOX_HOST"
ENV_USER = "PROXMOX_USER"
ENV_TOKEN_NAME = "PROXMOX_TOKEN_NAME"
ENV_TOKEN_VALUE = "PROXMOX_TOKEN_VALUE"
ENV_VERIFY_SSL = "PROXMOX_VERIFY_SSL"

REQUIRED_ENV_VARS = (ENV_HOST, ENV_USER, ENV_TOKEN_NAME, ENV_TOKEN_VALUE)

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


class ConfigError(Exception):
    """Raised when the environment does not provide a usable configuration."""


@dataclass(frozen=True, kw_only=True)
class PveConfig:
    """API token credentials for a single Proxmox VE node."""

    host: str
    user: str
    token_name: str
    token_value: str
    verify_ssl: bool = True

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "PveConfig":
        """Build the configuration from environment variables.

        Required: PROXMOX_HOST, PROXMOX_USER, PROXMOX_TOKEN_NAME, PROXMOX_TOKEN_VALUE.
        Optional: PROXMOX_VERIFY_SSL (default: true).

        Raises:
            ConfigError: if a required variable is missing or empty, or if
                PROXMOX_VERIFY_SSL is not a recognised boolean.
        """
        env = os.environ if environ is None else environ

        missing = [name for name in REQUIRED_ENV_VARS if not env.get(name)]
        if missing:
            raise ConfigError(f"missing required environment variables: {', '.join(missing)}")

        return cls(
            host=env[ENV_HOST],
            user=env[ENV_USER],
            token_name=env[ENV_TOKEN_NAME],
            token_value=env[ENV_TOKEN_VALUE],
            verify_ssl=_parse_bool(env.get(ENV_VERIFY_SSL, "true"), ENV_VERIFY_SSL),
        )


def _parse_bool(value: str, name: str) -> bool:
    normalized = value.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ConfigError(f"{name} must be one of true/false, yes/no, on/off or 1/0, got {value!r}")
