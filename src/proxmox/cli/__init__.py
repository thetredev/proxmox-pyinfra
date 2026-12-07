"""The ``proxmox`` command line (entry point: ``proxmox.cli:main``).

- ``parser``: arguments and options, and which command they select;
- ``commands``: one function per command (reads the settings, creates the clients);
- ``prompts``: the questions it asks;
- ``main``: runs a command, reports errors, sets the exit status.

What happens after a plan is applied is ``proxmox.workflow``.
"""

from proxmox.cli.main import main

__all__ = ["main"]
