"""The documentation generator and ``man install --path``: no node needed (``pytest --end-to-end``; developers only)."""

from pathlib import Path

from proxmox import cli, docgen
from proxmox.manpage import page_files


def test_the_generated_documentation_matches_the_code():
    pages = docgen.reference_pages()
    assert (docgen.REFERENCE / docgen.INDEX_NAME).read_text(encoding="utf-8") == pages[docgen.INDEX_NAME]
    assert all((docgen.REFERENCE / name).read_text(encoding="utf-8") == text for name, text in pages.items())
    assert all((docgen.SITE / name).read_text(encoding="utf-8") == text for name, text in docgen.site_pages().items())


def test_the_manual_pages_become_a_markdown_readme(tmp_path):
    source = page_files()["cli"]
    target = docgen.write_man_readme(source, tmp_path / "README.md")
    assert "## Commands" in target.read_text(encoding="utf-8")


def test_the_generator_writes_reference_and_site(tmp_path, monkeypatch):
    monkeypatch.setattr(docgen, "REFERENCE", tmp_path / "reference")
    monkeypatch.setattr(docgen, "SITE", tmp_path / "src")
    assert docgen.main(["reference"]) == 0
    assert docgen.main(["bogus"]) == 2
    readme = tmp_path / "README.md"
    readme.write_text("home", encoding="utf-8")
    paths = docgen.write_site(
        tmp_path / "src", reference=tmp_path / "reference", readme=readme, man_readme=tmp_path / "none"
    )
    assert [path.relative_to(tmp_path / "src").as_posix() for path in paths[:3]] == [
        "index.md",
        "man/man1/index.md",
        "definitions/index.md",
    ]


def test_man_install_with_a_path_in_every_form(tmp_path, capsys):
    assert cli.main(["man", "install", "--path", str(tmp_path / "dir")]) == 0
    assert sorted(path.name for path in (tmp_path / "dir").iterdir()) == ["proxmox.1", "proxmox.ct.1", "proxmox.vm.1"]
    assert cli.main(["man", "install", "--path", str(tmp_path / "other" / "tool.3")]) == 0
    assert sorted(path.name for path in (tmp_path / "other").iterdir()) == ["tool.3", "tool.ct.3", "tool.vm.3"]
    err = capsys.readouterr().err
    assert "section" in err and "page name" in err and "Installed the manual page as" in err
    assert Path(tmp_path / "dir" / "proxmox.1").read_bytes() == page_files()["cli"].read_bytes()


def test_the_definition_files_are_in_the_site_as_they_are():
    for path in docgen.definition_files():
        assert (docgen.SITE / path.relative_to(docgen.ROOT)).read_bytes() == path.read_bytes()
