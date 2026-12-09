"""The Proxmox VE API client (proxmoxer), and the shape of it that the rest of the code uses.

Code takes an ``Api``: anything that is called with a path and returns a ``Resource`` with
``get``/``post``/``put``/``delete``. That is what proxmoxer's ``ProxmoxAPI`` does, and what the
fakes of the test suite do. ``create_client`` wraps the real client so that every call is logged
at debug level (``-v``), with secrets hidden.
"""

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol

lazy from proxmoxer import ProxmoxAPI

from proxmox.config import PveConfig
from proxmox.report import redact

log = logging.getLogger(__name__)


class Resource(Protocol):
    """One API path: ``api("nodes/pve/lxc/100/config")``."""

    def get(self, **params: Any) -> Any: ...
    def post(self, **params: Any) -> Any: ...
    def put(self, **params: Any) -> Any: ...
    def delete(self, **params: Any) -> Any: ...


class Api(Protocol):
    """The API client: called with a path relative to ``/api2/json``."""

    def __call__(self, path: str) -> Resource: ...


class LoggedApi:
    """An API client whose calls are logged (method, path, parameters without secrets, time)."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def __call__(self, path: str) -> LoggedResource:
        return LoggedResource(self._client(path), path)

    def __getattr__(self, name: str) -> Any:  # client.version, ... as proxmoxer has them
        return getattr(self._client, name)


class LoggedResource:
    def __init__(self, resource: Any, path: str) -> None:
        self._resource = resource
        self._path = path

    def get(self, **params: Any) -> Any:
        return self._call("GET", self._resource.get, params)

    def post(self, **params: Any) -> Any:
        return self._call("POST", self._resource.post, params)

    def put(self, **params: Any) -> Any:
        return self._call("PUT", self._resource.put, params)

    def delete(self, **params: Any) -> Any:
        return self._call("DELETE", self._resource.delete, params)

    def _call(self, method: str, call: Callable[..., Any], params: Mapping[str, Any]) -> Any:
        started = time.monotonic()
        try:
            result = call(**params)
        except Exception as exc:
            shown = redact(dict(params))
            log.debug("api %s %s %s failed after %.2f s: %s", method, self._path, shown, _since(started), exc)
            raise
        log.debug("api %s %s %s (%.2f s)", method, self._path, redact(dict(params)), _since(started))
        return result


def _since(started: float) -> float:
    return time.monotonic() - started


def create_client(config: PveConfig) -> LoggedApi:
    """Create an API client authenticated with the configured API token."""
    return LoggedApi(
        ProxmoxAPI(
            config.host,
            user=config.user,
            token_name=config.token_name,
            token_value=config.token_value,
            verify_ssl=config.verify,  # a bool, or the path of a CA bundle (passed on to requests)
        )
    )


def get_version(client: Any) -> str:
    """Return the running Proxmox VE version, e.g. ``"8.2.4"``."""
    response = client.version.get()
    return str(response["version"])
