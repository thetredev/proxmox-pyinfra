"""Loading of container (CT) definitions written in HCL2."""

from pathlib import Path
from typing import Any

import hcl2
from hcl2.utils import SerializationOptions
from lark.exceptions import LarkError

from proxmox.config import ConfigError
from proxmox.ct_validation import validate_ct_config

_HCL_OPTIONS = SerializationOptions(
    strip_string_quotes=True,
    with_comments=False,
    with_meta=False,
    preserve_heredocs=False,
)
_BLOCK_MARKER = "__is_block__"


def load_ct_config(path: Path) -> dict[str, Any]:
    """Parse and validate an HCL2 CT definition file into plain Python data.

    String values have their quotes removed and heredocs become plain strings.
    Comments and python-hcl2 block markers are dropped. See
    ``proxmox.ct_validation`` for the checks applied to the result.

    Raises:
        ConfigError: if the file cannot be read, is not valid HCL2, or fails validation.
    """
    try:
        with path.open(encoding="utf-8") as handle:
            data = hcl2.load(handle, serialization_options=_HCL_OPTIONS)
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc.strerror or exc}") from exc
    except (LarkError, UnicodeDecodeError) as exc:
        raise ConfigError(f"invalid HCL2 in {path}: {exc}") from exc

    data = _drop_block_markers(data)
    try:
        validate_ct_config(data)
    except ConfigError as exc:
        raise ConfigError(f"invalid config {path}: {exc}") from exc
    return data


def _drop_block_markers(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            key: _drop_block_markers(value) for key, value in node.items() if key != _BLOCK_MARKER
        }
    if isinstance(node, list):
        return [_drop_block_markers(item) for item in node]
    return node
