import re


def without_version(page: str) -> str:
    """The page without the version in its ``.TH`` line (a tag build has a different one than the committed pages)."""
    return re.sub(r'^(\.TH .*?proxmox\\-cli )\S+"', r'\1VERSION"', page, flags=re.MULTILINE)
