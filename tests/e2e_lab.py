"""The end-to-end tests' view of the lab VM: the repository's ``.env`` file (the VM itself is ``proxmox.lab``)."""

from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"  # the repository's, not the test's working directory
