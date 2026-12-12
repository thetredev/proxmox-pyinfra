"""The version of proxmox-cli, from git: the last tag, or ``<tag>rc1`` for commits after it.

A metadata hook of hatchling (``[tool.hatch.metadata.hooks.custom]``). It calls setuptools-scm, the engine of
``hatch-vcs``, with ``scheme``: the version scheme of ``[tool.hatch.version]`` would have to be an installed entry
point or an importable module, and the build has neither.
"""

from hatchling.metadata.plugin.interface import MetadataHookInterface
from setuptools_scm import ScmVersion, get_version


def scheme(version: ScmVersion) -> str:
    """The tag itself on the tag; ``<tag>rc1`` for commits after it (``git describe`` gives ``<tag>-<n>-g<hash>``)."""
    return str(version.tag) + ("rc1" if version.distance else "")


class VersionHook(MetadataHookInterface):
    """Sets ``project.version`` from git."""

    PLUGIN_NAME = "custom"

    def update(self, metadata: dict) -> None:
        """Set the version from the tags of the checkout."""
        metadata["version"] = get_version(root=self.root, version_scheme=scheme, local_scheme="no-local-version")
