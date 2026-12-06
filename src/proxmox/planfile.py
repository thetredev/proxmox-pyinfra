"""Storing and loading a plan as a compact binary file.

Layout: ``MAGIC`` (8 bytes) | format version (u16, big endian) | SHA-256 of the payload (32 bytes)
| payload (MessagePack). Loading is one read, one hash and one C-level ``unpackb``; the checksum
detects a truncated or edited file before anything in it is trusted.

The file can contain secrets (a root password in the steps), so it is created readable by the
owner only.
"""

import hashlib
import os
import struct
import tempfile
from pathlib import Path

import msgpack

from proxmox.plan_model import PLAN_VERSION, Plan

MAGIC = b"PVEPLAN\x00"
_HEADER = struct.Struct(">H32s")


class PlanFileError(Exception):
    """The file is not a plan, is damaged, or was made by an incompatible version."""


def dumps(plan: Plan) -> bytes:
    payload = msgpack.packb(plan.to_payload(), use_bin_type=True)
    return MAGIC + _HEADER.pack(plan.version, hashlib.sha256(payload).digest()) + payload


def loads(data: bytes) -> Plan:
    offset = len(MAGIC) + _HEADER.size
    if not data.startswith(MAGIC) or len(data) < offset:
        raise PlanFileError("not a plan file")
    version, digest = _HEADER.unpack_from(data, len(MAGIC))
    if version != PLAN_VERSION:
        raise PlanFileError(f"plan file version {version} is not supported (expected {PLAN_VERSION})")
    payload = memoryview(data)[offset:]
    if hashlib.sha256(payload).digest() != digest:
        raise PlanFileError("the plan file is damaged (checksum mismatch)")
    try:
        return Plan.from_payload(msgpack.unpackb(payload, raw=False, strict_map_key=True))
    except (msgpack.UnpackException, KeyError, TypeError, ValueError) as exc:
        raise PlanFileError(f"the plan file is damaged: {exc}") from exc


def write_plan(plan: Plan, path: Path) -> None:
    """Write the plan atomically; the file is readable by its owner only."""
    data = dumps(plan)
    try:
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    except OSError as exc:
        raise PlanFileError(f"cannot write plan file {path}: {exc.strerror or exc}") from exc
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    except OSError as exc:
        os.unlink(temporary)
        raise PlanFileError(f"cannot write plan file {path}: {exc.strerror or exc}") from exc


def read_plan(path: Path) -> Plan:
    try:
        return loads(path.read_bytes())
    except OSError as exc:
        raise PlanFileError(f"cannot read plan file {path}: {exc.strerror or exc}") from exc
