import tomllib
from pathlib import Path


def remove_coverage_gitignore(root: Path) -> None:
    """Delete the .gitignore coverage writes into an empty HTML report directory (set in pyproject.toml)."""
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    report_directory = root / pyproject["tool"]["coverage"]["html"]["directory"]
    (report_directory / ".gitignore").unlink(missing_ok=True)
