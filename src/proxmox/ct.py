"""Loading of container (CT) definitions written in HCL2."""
import copy
import hashlib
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
    Comments and python-hcl2 block markers are dropped. ``includes = ["file.hcl", ...]`` pulls in
    other files first (like C's ``#include``, see ``merge_configs``); the result is validated as
    a whole, so an included file may be a partial config. See ``proxmox.ct_validation`` for the
    checks applied to the result.

    Raises:
        ConfigError: if a file cannot be read, is not valid HCL2, includes itself, or the
            merged config fails validation.
    """
    data, _ = load_with_includes(path)
    try:
        validate_ct_config(data)
    except ConfigError as exc:
        raise ConfigError(f"invalid config {path}: {exc}") from exc
    return data


def config_digest(path: Path) -> str:
    """SHA-256 (hex) of a config file and, if it includes others, of all the files it includes.

    For a file without ``includes`` this is the SHA-256 of the file's bytes, so a plan notices
    when any of the files behind its configuration changed.
    """
    _, files = load_with_includes(path)
    if len(files) == 1:
        return hashlib.sha256(files[0].read_bytes()).hexdigest()
    digest = hashlib.sha256()
    for file in files:
        digest.update(str(file).encode("utf-8") + b"\0" + file.read_bytes() + b"\0")
    return digest.hexdigest()


def load_with_includes(path: Path) -> tuple[dict[str, Any], list[Path]]:
    """The merged (not yet validated) config of ``path`` and every file that went into it.

    The files are listed in the order they were read: included files first, ``path`` last.
    """
    files: list[Path] = []
    return _load(path, (), files), files


def _load(path: Path, stack: tuple[Path, ...], files: list[Path]) -> dict[str, Any]:
    resolved = path.resolve()
    if resolved in stack:
        chain = " -> ".join(str(item) for item in (*stack, resolved))
        raise ConfigError(f"include loop: {chain}")
    data = _parse(path)

    includes = data.pop("includes", [])
    if not isinstance(includes, list) or not all(isinstance(item, str) and item for item in includes):
        raise ConfigError(f'invalid config {path}: includes must be a list of file names: includes = ["a.hcl"]')

    merged: dict[str, Any] = {}
    for name in includes:
        target = path.parent / name  # relative to the including file; absolute paths work as is
        if not target.is_file():
            raise ConfigError(f"cannot read config file {target}: not found (included from {path})")
        merged = merge_configs(merged, _load(target, (*stack, resolved), files))
    if resolved not in files:
        files.append(resolved)
    return merge_configs(merged, data)


def _parse(path: Path) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8") as handle:
            data = hcl2.load(handle, serialization_options=_HCL_OPTIONS)
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc.strerror or exc}") from exc
    except (LarkError, UnicodeDecodeError) as exc:
        raise ConfigError(f"invalid HCL2 in {path}: {exc}") from exc
    return _drop_block_markers(data)


# How the blocks of a config merge: ``single`` (at most one: the bodies are merged, key by key),
# ``labelled`` (``name "label" {}``: blocks with the same label are merged, others are added) and
# ``repeated`` (every block counts: the later ones are appended). The inner dict names the blocks
# inside such a block. Everything else (attributes, lists, maps) is replaced by the later file.
_BLOCKS: dict[str, tuple[str, dict[str, Any]]] = {
    "features": ("single", {}),
    "cpu": ("single", {}),
    "memory": ("single", {}),
    "startup": ("single", {}),
    "rootfs": ("single", {}),
    "dns": ("single", {}),
    "bootstrap": ("single", {"internet": ("single", {})}),
    "lxc": ("single", {"cgroup2": ("single", {})}),
    "mount_point": ("labelled", {}),
    "device": ("labelled", {}),
    "network": ("labelled", {}),
    "firewall": (
        "single",
        {
            "rule": ("repeated", {}),
            "alias": ("labelled", {}),
            "ipset": ("labelled", {"entry": ("repeated", {})}),
        },
    ),
}


def merge_configs(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """``over`` on top of ``base`` (both parsed, not validated): what the later file says wins.

    Attributes are replaced. Blocks are merged as described at ``_BLOCKS``: a block in ``over``
    changes only the keys it sets, so ``cpu { cores = 2 }`` keeps the other ``cpu`` options of
    ``base``. Neither argument is modified.
    """
    return _merge(base, over, _BLOCKS)


def _merge(base: dict[str, Any], over: dict[str, Any], blocks: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in over.items():
        value = copy.deepcopy(value)
        kind, inner = blocks.get(key, (None, {}))
        current = result.get(key)
        if kind is None or not _is_block_list(current) or not _is_block_list(value):
            result[key] = value  # an attribute, or something validation will complain about
        elif kind == "single":
            if len(current) == 1 and len(value) == 1:
                result[key] = [_merge(current[0], value[0], inner)]
            else:
                result[key] = value  # more than one block: validation reports it
        elif kind == "repeated":
            result[key] = current + value
        else:
            result[key] = _merge_labelled(current, value, inner)
    return result


def _merge_labelled(current: list[dict], over: list[dict], inner: dict[str, Any]) -> list[dict]:
    merged = list(current)
    for block in over:
        ((label, body),) = block.items() if len(block) == 1 else ((None, None),)
        position = next((i for i, item in enumerate(merged) if label in item), None)
        if label is None or position is None or not isinstance(body, dict):
            merged.append(block)
        elif isinstance(merged[position][label], dict):
            merged[position] = {label: _merge(merged[position][label], body, inner)}
        else:
            merged[position] = block
    return merged


def _is_block_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value) and bool(value)


def _drop_block_markers(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            key: _drop_block_markers(value) for key, value in node.items() if key != _BLOCK_MARKER
        }
    if isinstance(node, list):
        return [_drop_block_markers(item) for item in node]
    return node
