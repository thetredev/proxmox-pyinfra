"""The version of the package, from git (``versioning.py`` at the repository root, a metadata hook of hatchling)."""

import importlib.util
import re
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).parent.parent


def load_versioning() -> ModuleType:
    spec = importlib.util.spec_from_file_location("versioning", ROOT / "versioning.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("distance", "expected"), [(0, "0.0.5"), (47, "0.0.5rc1")])
def test_a_tag_is_the_version_and_a_commit_after_it_is_a_release_candidate(distance, expected):
    versioning = load_versioning()

    assert versioning.scheme(SimpleNamespace(tag="0.0.5", distance=distance)) == expected


def test_the_metadata_hook_sets_the_version_from_git():
    versioning = load_versioning()
    metadata = {}

    versioning.VersionHook(root=str(ROOT), config={}).update(metadata)

    assert re.fullmatch(r"\d+\.\d+\.\d+(rc1)?", metadata["version"])
