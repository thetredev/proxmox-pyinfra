from pathlib import Path

from coverage_report import remove_coverage_gitignore


def make_project(root: Path, directory: str) -> None:
    (root / "pyproject.toml").write_text(f'[tool.coverage.html]\ndirectory = "{directory}"\n', encoding="utf-8")


def test_the_coverage_gitignore_is_removed(tmp_path: Path) -> None:
    make_project(tmp_path, "coverage")
    report = tmp_path / "coverage"
    report.mkdir()
    (report / ".gitignore").write_text("# Created by coverage.py\n*\n", encoding="utf-8")
    (report / "index.html").write_text("<html></html>", encoding="utf-8")

    remove_coverage_gitignore(tmp_path)

    assert not (report / ".gitignore").exists()
    assert (report / "index.html").exists()


def test_a_missing_coverage_gitignore_is_no_error(tmp_path: Path) -> None:
    make_project(tmp_path, "coverage")

    remove_coverage_gitignore(tmp_path)

    assert not (tmp_path / "coverage" / ".gitignore").exists()


def test_the_directory_is_read_from_pyproject(tmp_path: Path) -> None:
    make_project(tmp_path, "reports/html")
    report = tmp_path / "reports" / "html"
    report.mkdir(parents=True)
    (report / ".gitignore").write_text("*\n", encoding="utf-8")

    remove_coverage_gitignore(tmp_path)

    assert not (report / ".gitignore").exists()
