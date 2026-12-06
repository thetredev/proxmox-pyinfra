"""Helpers to turn HCL snippets into parsed and canonical configs inside a test's temp dir."""

from pathlib import Path
from typing import Any

from samples import FULL_CT

from proxmox.ct import load_ct_config
from proxmox.ct_model import canonicalize

__all__ = ["FULL_CT", "MINIMAL", "canon", "parse"]  # FULL_CT: tests/ct/snippet.hcl

MINIMAL = 'hostname = "app"\n\nrootfs {\n  storage = "ct"\n  size    = "8G"\n}\n\n'


def parse(text: str) -> dict[str, Any]:
    """Parse and validate HCL (relative to the current directory, which tests make temporary)."""
    path = Path("snippet.hcl")
    path.write_text(text, encoding="utf-8")
    return load_ct_config(path)


def canon(extra: str = "", *, base: str = MINIMAL) -> dict[str, Any]:
    """The canonical form of the minimal CT plus the given extra HCL."""
    return canonicalize(parse(base + extra))
