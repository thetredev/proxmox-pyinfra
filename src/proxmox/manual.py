"""``proxmox man ... install``: put a manual page where ``man`` finds it.

The directories ``man`` searches come from ``manpath``. As a user the page goes into a directory of
that search path below the home directory (``$XDG_DATA_HOME/man``, usually ``~/.local/share/man``,
is made if ``man`` then searches it); if ``man`` searches none, root has to install it, into
``/usr/local/share/man``. Nothing outside ``man1/<page name>`` of the chosen directory is written.
"""

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from proxmox.config import ConfigError

SYSTEM_MAN_DIRECTORY = Path("/usr/local/share/man")

SearchPath = Callable[[], list[Path]]


def man_search_path() -> list[Path]:
    """The directories ``man`` searches for pages (``manpath``); ConfigError if there is no ``manpath``."""
    program = shutil.which("manpath")
    if program is None:
        raise ConfigError("`manpath` is not installed, so it is unknown where `man` looks for pages")
    result = subprocess.run([program], capture_output=True, text=True, check=False)
    return [Path(entry) for entry in result.stdout.strip().split(":") if entry]


def user_man_directory(environ: dict[str, str] | os._Environ[str], home: Path) -> Path:
    """The per-user man directory: ``$XDG_DATA_HOME/man``, else ``~/.local/share/man``."""
    data = environ.get("XDG_DATA_HOME")
    return (Path(data) if data else home / ".local" / "share") / "man"


def install_page(
    source: Path,
    *,
    search_path: SearchPath = man_search_path,
    environ: dict[str, str] | os._Environ[str] | None = None,
    home: Path | None = None,
    is_root: bool | None = None,
) -> Path:
    """Copy ``source`` to ``<man directory>/man1/<its file name>`` (``proxmox.1``, ``proxmox.ct.1``); return the path.

    Raises ConfigError if the page cannot go anywhere ``man`` looks: as a user that is when ``man``
    searches no directory of the user's own; the message says to run the command as root.
    """
    environ = os.environ if environ is None else environ
    home = Path.home() if home is None else home
    root = os.geteuid() == 0 if is_root is None else is_root
    directory = _system_directory(search_path()) if root else _user_directory(search_path, environ, home)
    target = directory / "man1" / source.name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    target.chmod(0o644)
    return target


def _system_directory(search: list[Path]) -> Path:
    return next((path for path in search if path.is_relative_to(SYSTEM_MAN_DIRECTORY)), SYSTEM_MAN_DIRECTORY)


def _user_directory(search_path: SearchPath, environ: dict[str, str] | os._Environ[str], home: Path) -> Path:
    wanted = user_man_directory(environ, home)
    if any(path == wanted for path in search_path()):
        return wanted
    created = not (wanted / "man1").exists()
    (wanted / "man1").mkdir(parents=True, exist_ok=True)
    if any(path == wanted for path in search_path()):  # `man` only lists directories that exist
        return wanted
    if created:
        (wanted / "man1").rmdir()
    raise ConfigError(
        f"`man` does not search {wanted}, so a per-user install would not be found: "
        "run `proxmox man install` as root (for example with sudo) to install the page for everyone, "
        f"or add {wanted} to your MANPATH"
    )
