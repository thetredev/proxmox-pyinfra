"""Configuration for connecting to the Proxmox VE API, read from environment variables."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

DEFAULT_ENV_FILE = Path(".env")

ENV_HOST = "PROXMOX_HOST"
ENV_USER = "PROXMOX_USER"
ENV_TOKEN_NAME = "PROXMOX_TOKEN_NAME"
ENV_TOKEN_VALUE = "PROXMOX_TOKEN_VALUE"
ENV_VERIFY_SSL = "PROXMOX_VERIFY_SSL"
ENV_SSH_PUBKEY = "PROXMOX_SSH_PUBKEY"
ENV_SSH_USER = "PROXMOX_SSH_USER"
ENV_SSH_PORT = "PROXMOX_SSH_PORT"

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
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        env_file: Path | None = DEFAULT_ENV_FILE,
    ) -> "PveConfig":
        """Build the configuration from environment variables and an optional .env file.

        Required: PROXMOX_HOST, PROXMOX_USER, PROXMOX_TOKEN_NAME, PROXMOX_TOKEN_VALUE.
        Optional: PROXMOX_VERIFY_SSL (default: true).

        Values come from ``environ`` (default: ``os.environ``) and ``env_file``
        (if it exists). Variables in ``env_file`` always take precedence over
        ``environ``. Empty values are treated as unset at both layers.

        Raises:
            ConfigError: if a required variable is missing or empty, or if
                PROXMOX_VERIFY_SSL is not a recognised boolean.
        """
        env = _merge_sources(os.environ if environ is None else environ, env_file)

        missing = [name for name in REQUIRED_ENV_VARS if not env.get(name)]
        if missing:
            raise ConfigError(f"missing required environment variables: {', '.join(missing)}")

        return cls(
            host=_normalize_host(env[ENV_HOST]),
            user=env[ENV_USER],
            token_name=env[ENV_TOKEN_NAME],
            token_value=env[ENV_TOKEN_VALUE],
            verify_ssl=_parse_bool(env.get(ENV_VERIFY_SSL, "true"), ENV_VERIFY_SSL),
        )


@dataclass(frozen=True, kw_only=True)
class SshConfig:
    """How to log in to the node over SSH (only needed for what the API cannot do)."""

    host: str
    user: str = "root"
    port: int = 22
    public_key: Path

    @classmethod
    def from_env(
        cls,
        pve_host: str,
        environ: Mapping[str, str] | None = None,
        env_file: Path | None = DEFAULT_ENV_FILE,
    ) -> "SshConfig | None":
        """The SSH login, or None if PROXMOX_SSH_PUBKEY is not set.

        PROXMOX_SSH_PUBKEY is the path to the *public* key file (``~`` works); the matching
        private key must be loaded in the SSH agent. Optional: PROXMOX_SSH_USER (default root)
        and PROXMOX_SSH_PORT (default 22). The host is PROXMOX_HOST without the API port.

        Raises:
            ConfigError: if the key file does not exist or the port is not a port number.
        """
        env = _merge_sources(os.environ if environ is None else environ, env_file)
        if not env.get(ENV_SSH_PUBKEY):
            return None

        public_key = Path(env[ENV_SSH_PUBKEY]).expanduser()
        if not public_key.is_file():
            raise ConfigError(f"{ENV_SSH_PUBKEY} is not a file: {public_key}")
        return cls(
            host=_ssh_host(pve_host),
            user=env.get(ENV_SSH_USER, "root"),
            port=_parse_port(env.get(ENV_SSH_PORT, "22")),
            public_key=public_key,
        )


def _ssh_host(pve_host: str) -> str:
    """The host of ``host``, ``host:port`` or ``[ipv6]:port`` (SSH does not use the API port)."""
    if pve_host.startswith("["):
        return pve_host[1:].partition("]")[0]
    if pve_host.count(":") == 1:
        return pve_host.partition(":")[0]
    return pve_host


def _parse_port(value: str) -> int:
    if not value.strip().isdecimal() or not 1 <= int(value) <= 65535:
        raise ConfigError(f"{ENV_SSH_PORT} must be a port number (1 - 65535), got {value!r}")
    return int(value)


def _merge_sources(environ: Mapping[str, str], env_file: Path | None) -> dict[str, str]:
    """Overlay the ``.env`` file on top of ``environ``; empty values are dropped.

    The file always wins over ``environ`` for any key it sets to a non-empty value.
    """
    merged: dict[str, str] = {key: value for key, value in environ.items() if value}
    if env_file is not None and env_file.is_file():
        merged.update({key: value for key, value in dotenv_values(env_file).items() if value})
    return merged


def _normalize_host(value: str) -> str:
    """Return ``host`` or ``host:port`` for ``PROXMOX_HOST``.

    Accepts a bare host (``pve.example.invalid``), a host with port, or an
    ``https://`` URL, which is reduced to the same form. The PVE API is only
    reachable over HTTPS through proxmoxer, so ``http://`` is rejected.
    """
    host = value.strip()
    if "://" in host:
        scheme, _, rest = host.partition("://")
        if scheme.lower() != "https":
            raise ConfigError(f"{ENV_HOST} must use https:// (or no scheme), got {value!r}")
        host = rest
    host = host.rstrip("/")
    if not host or "/" in host:
        raise ConfigError(f"{ENV_HOST} must be a host name or https:// URL, got {value!r}")
    return host


def _parse_bool(value: str, name: str) -> bool:
    normalized = value.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ConfigError(f"{name} must be one of true/false, yes/no, on/off or 1/0, got {value!r}")
