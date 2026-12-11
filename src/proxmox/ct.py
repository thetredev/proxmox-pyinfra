"""Loading of container (CT) definitions written in HCL2."""

import copy
import hashlib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeGuard

import hcl2
from hcl2.utils import SerializationOptions
from lark.exceptions import LarkError

from proxmox import schema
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
    return load_ct_config_with_digest(path)[0]


def load_ct_config_with_digest(path: Path) -> tuple[dict[str, Any], str]:
    """``load_ct_config`` and ``config_digest`` of the same bytes: every file is read once.

    So a file that is edited meanwhile cannot give a plan whose digest is not its content's.
    """
    return load_config_with_digest(path, validate_ct_config, _BLOCKS)


def load_config_with_digest(
    path: Path, validate: Callable[[Mapping[str, Any]], None], blocks: dict[str, tuple[str, dict[str, Any]]]
) -> tuple[dict[str, Any], str]:
    """The merged config of ``path`` (its blocks merge as ``blocks`` says), checked by ``validate``, and its digest.

    The loading every kind of guest shares: only the blocks and the validation differ.
    """
    files: dict[Path, bytes] = {}
    data = _load(path, (), files, blocks)
    try:
        validate(data)
    except ConfigError as exc:
        raise ConfigError(f"invalid config {path}: {exc}") from exc
    return data, _digest(files)


def config_digest(path: Path) -> str:
    """SHA-256 (hex) of a config file and, if it includes others, of all the files it includes.

    For a file without ``includes`` this is the SHA-256 of the file's bytes, so a plan notices
    when any of the files behind its configuration changed.
    """
    files: dict[Path, bytes] = {}
    _load(path, (), files)
    return _digest(files)


def _digest(files: dict[Path, bytes]) -> str:
    if len(files) == 1:
        return hashlib.sha256(next(iter(files.values()))).hexdigest()
    digest = hashlib.sha256()
    for file, content in files.items():
        digest.update(str(file).encode("utf-8") + b"\0" + content + b"\0")
    return digest.hexdigest()


def load_with_includes(path: Path) -> tuple[dict[str, Any], list[Path]]:
    """The merged (not yet validated) config of ``path`` and every file that went into it.

    The files are listed in the order they were read: included files first, ``path`` last.
    """
    files: dict[Path, bytes] = {}
    return _load(path, (), files), list(files)


def _load(
    path: Path, stack: tuple[Path, ...], files: dict[Path, bytes], blocks: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The merged config of ``path``; ``files`` gets every file read and its bytes, in order."""
    resolved = path.resolve()
    if resolved in stack:
        chain = " -> ".join(str(item) for item in (*stack, resolved))
        raise ConfigError(f"include loop: {chain}")
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc.strerror or exc}") from exc
    data = _parse(path, content)

    includes = data.pop("includes", [])
    if not isinstance(includes, list) or not all(isinstance(item, str) and item for item in includes):
        raise ConfigError(f'invalid config {path}: includes must be a list of file names: includes = ["a.hcl"]')

    merged: dict[str, Any] = {}
    for name in includes:
        target = path.parent / name  # relative to the including file; absolute paths work as is
        if not target.is_file():
            raise ConfigError(f"cannot read config file {target}: not found (included from {path})")
        merged = _merge(merged, _load(target, (*stack, resolved), files, blocks), blocks or _BLOCKS)
    files.setdefault(resolved, content)
    return _merge(merged, data, blocks or _BLOCKS)


def _parse(path: Path, content: bytes) -> dict[str, Any]:
    try:
        data = hcl2.loads(content.decode("utf-8"), serialization_options=_HCL_OPTIONS)
    except (LarkError, UnicodeDecodeError) as exc:
        raise ConfigError(f"invalid HCL2 in {path}: {exc}") from exc
    return _drop_block_markers(data)


# How the blocks of a config merge: ``single`` (at most one: the bodies are merged, key by key),
# ``labelled`` (``name "label" {}``: blocks with the same label are merged, others are added) and
# ``repeated`` (every block counts: the later ones are appended). The inner dict names the blocks
# inside such a block, and, with ``accumulate``, the lists inside it whose items are added up (lists of
# strings, such as the ``*_prepend`` / ``*_append`` scripts of ``bootstrap``). Everything else (attributes,
# other lists, maps) is replaced by the later file.
_BLOCKS: dict[str, tuple[str, dict[str, Any]]] = {
    "features": ("single", {}),
    "cpu": ("single", {}),
    "memory": ("single", {}),
    "startup": ("single", {}),
    "rootfs": ("single", {}),
    "dns": ("single", {}),
    "bootstrap": (
        "single",
        {
            "internet": ("single", {}),
            **{name: ("accumulate", {}) for name in schema.BOOTSTRAP_EXTRA},
        },
    ),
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
    for key, original in over.items():
        value = copy.deepcopy(original)
        kind, inner = blocks.get(key, (None, {}))
        current = result.get(key)
        if kind == "accumulate" and isinstance(current, list) and isinstance(value, list):
            result[key] = current + value
        elif kind is None or not _is_block_list(current) or not _is_block_list(value):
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
        if len(block) != 1:  # not a labelled block: validation reports it
            merged.append(block)
            continue
        ((label, body),) = block.items()
        position = next((i for i, item in enumerate(merged) if label in item), None)
        if position is None or not isinstance(body, dict):
            merged.append(block)
        elif isinstance(merged[position][label], dict):
            merged[position] = {label: _merge(merged[position][label], body, inner)}
        else:
            merged[position] = block
    return merged


def _is_block_list(value: Any) -> TypeGuard[list[dict[str, Any]]]:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value) and bool(value)


def _drop_block_markers(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: _drop_block_markers(value) for key, value in node.items() if key != _BLOCK_MARKER}
    if isinstance(node, list):
        return [_drop_block_markers(item) for item in node]
    return node
