from pathlib import Path

import pytest

from manpage_helpers import without_version
from proxmox import cli, docgen, manpage  # noqa: F401 - cli first: manpage and the CLI import each other
from proxmox.manpage import page_files


def test_the_reference_is_up_to_date():
    expected = docgen.reference_pages()
    for name, text in expected.items():
        assert (docgen.REFERENCE / name).read_text(encoding="utf-8") == text, f"{name} is stale: run gen/gendocs.sh"
    assert {path.name for path in docgen.REFERENCE.glob("*.md")} == set(expected)


def test_the_site_source_is_up_to_date():
    for name, text in docgen.site_pages().items():
        assert (docgen.SITE / name).read_text(encoding="utf-8") == text, f"{name} is stale: run gen/gendocs.sh"


def test_the_copied_pages_and_their_readme_are_up_to_date():
    for path in page_files().values():
        assert (docgen.MAN_DIRECTORY / path.name).read_bytes() == path.read_bytes(), "run gen/genman-install.sh"
    page = (docgen.MAN_DIRECTORY / "proxmox.1").read_text(encoding="utf-8")
    assert (docgen.MAN_DIRECTORY / "README.md").read_text(encoding="utf-8") == docgen.roff_to_markdown(page)
    assert without_version(manpage.build_manpage()) == without_version(page)


def test_roff_becomes_markdown():
    page = "\n".join(
        [
            '.\\" a comment',
            '.TH PROXMOX 1 "" "v"',
            ".SH NAME",
            ".B proxmox",
            "[\\fIoptions\\fR] \\fBa\\-b\\fR",
            '.SS "proxmox x"',
            ".nf",
            "proxmox x \\-\\-y",
            ".fi",
            ".PP",
            ".TP",
            "\\fB\\-\\-y\\fR",
            "does *y*",
        ]
    )
    text = docgen.roff_to_markdown(page)
    assert "# proxmox\n" in text and "## Name" in text and "### proxmox x" in text
    assert "**proxmox**" in text and "\\[*options*\\] **a-b**" in text
    assert "```\nproxmox x --y\n```" in text
    assert "**--y**\n:   does \\*y\\*" in text
    assert "comment" not in text


def test_a_reference_page_describes_a_module(tmp_path):
    package = tmp_path / "pkg"
    (package / "sub").mkdir(parents=True)
    (package / "sub" / "__init__.py").write_text('"""The sub package."""\n', encoding="utf-8")
    (package / "mod.py").write_text(
        '"""A module.\n\nMore about ``it``."""\n'
        "LIMIT = 3\n"
        "TYPED: int = 4\n"
        "_hidden = 1\n"
        "def run(a: int, *, b: str = 'x') -> bool:\n"
        '    """Run."""\n'
        "async def go() -> None:\n"
        '    """Go."""\n'
        "def undocumented() -> None: ...\n"
        "def _helper() -> None: ...\n"
        "class Thing(Base):\n"
        '    """A thing."""\n'
        "    size: int\n"
        "    @property\n"
        "    def name(self) -> str:\n"
        '        """The name."""\n'
        "    def bare(self) -> None: ...\n"
        "    class Inner:\n"
        '        """Inside."""\n'
        "@decorated\n"
        "class Plain:\n"
        '    """Plain."""\n',
        encoding="utf-8",
    )
    page = docgen.reference_page(package / "mod.py", package)
    assert "# `pkg.mod`" in page and "More about `it`." in page
    assert "- `LIMIT`" in page and "- `TYPED`" in page and "_hidden" not in page.split("## Internal")[0]
    assert "def run(a: int, *, b: str='x') -> bool" in page
    assert "async def go() -> None" in page
    assert "class Thing(Base)" in page and "- `size: int`" in page and "@property" in page
    assert "#### class `Inner`" in page and "#### `bare`" in page and "@decorated" in page
    assert "### `undocumented`" not in page and "### `_helper`" in page
    pages = docgen.reference_pages(package)
    assert set(pages) == {"pkg.mod.md", "pkg.sub.md", docgen.INDEX_NAME}
    assert "[`pkg.sub`](pkg.sub.md): The sub package." in pages[docgen.INDEX_NAME]
    assert "- [`pkg.mod`](pkg.mod.md): A module." in pages[docgen.INDEX_NAME]


def test_stale_generated_pages_are_removed_and_hand_written_ones_kept(tmp_path):
    (tmp_path / "old.md").write_text(f"{docgen.GENERATED}\nold", encoding="utf-8")
    (tmp_path / "mine.md").write_text("mine", encoding="utf-8")
    paths = docgen.write_all(tmp_path, {"new.md": "new"})
    assert [path.name for path in paths] == ["new.md"]
    assert sorted(path.name for path in tmp_path.glob("*.md")) == ["mine.md", "new.md"]


def test_the_site_is_rebuilt_from_the_reference(tmp_path):
    reference, target = tmp_path / "reference", tmp_path / "src"
    reference.mkdir()
    (reference / "proxmox.md").write_text("index", encoding="utf-8")
    readme = tmp_path / "README.md"
    readme.write_text("# Home", encoding="utf-8")
    man_readme = tmp_path / "man.md"
    man_readme.write_text("manual", encoding="utf-8")
    (target / "reference").mkdir(parents=True)
    (target / "reference" / "gone.md").write_text(f"{docgen.GENERATED}\nx", encoding="utf-8")
    (target / "keep.md").write_text("mine", encoding="utf-8")

    docgen.write_site(target, reference=reference, readme=readme, man_readme=man_readme, root=tmp_path)

    assert (target / "index.md").read_text(encoding="utf-8").endswith("# Home")
    assert (target / "man" / "man1" / "proxmox.1.md").read_text(encoding="utf-8") == "manual"
    assert (target / "reference" / "proxmox.md").read_text(encoding="utf-8") == "index"
    assert not (target / "reference" / "gone.md").exists() and (target / "keep.md").exists()
    assert "man/man1/proxmox.1.md" not in docgen.site_pages(reference, readme, tmp_path / "missing.md", tmp_path)


def test_the_man_readme_is_written(tmp_path):
    page = tmp_path / "x" / "proxmox.1"
    page.parent.mkdir()
    page.write_text(".TH X 1\n.SH NAME\nx\n", encoding="utf-8")
    target = docgen.write_man_readme(page, tmp_path / "x" / "README.md")
    assert "## Name" in target.read_text(encoding="utf-8")


def test_main_runs_a_step_and_refuses_others(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(docgen, "REFERENCE", tmp_path / "reference")
    assert docgen.main(["reference"]) == 0
    assert (tmp_path / "reference" / docgen.INDEX_NAME).exists()
    assert "wrote" in capsys.readouterr().err
    assert docgen.main(["nothing"]) == 2
    assert "usage" in capsys.readouterr().err


def test_a_module_without_a_docstring_and_a_site_in_a_new_directory(tmp_path):
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "bare.py").write_text("X = 1\n", encoding="utf-8")
    assert docgen.reference_page(package / "bare.py", package).count("\n") < 10
    reference = tmp_path / "reference"
    reference.mkdir()
    readme = tmp_path / "README.md"
    readme.write_text("home", encoding="utf-8")
    paths = docgen.write_site(
        tmp_path / "fresh" / "src", reference=reference, readme=readme, man_readme=tmp_path / "no", root=tmp_path
    )
    assert [path.relative_to(tmp_path / "fresh" / "src").as_posix() for path in paths] == [
        "index.md",
        "man/man1/index.md",
        "definitions/index.md",
    ]


def test_the_definition_files_are_in_the_site_as_they_are():
    for path in docgen.definition_files():
        copy = docgen.SITE / path.relative_to(docgen.ROOT)
        assert copy.read_bytes() == path.read_bytes(), f"{copy} is stale: run gen/gendocs.sh"


def test_the_definition_files_are_copied_to_their_own_paths(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "ct.hcl").write_text('hostname = "x"\n', encoding="utf-8")
    (tmp_path / "tests" / "vm").mkdir(parents=True)
    (tmp_path / "tests" / "vm" / "debian.hcl").write_text("name = 1\n", encoding="utf-8")
    (tmp_path / "tests" / "other").mkdir(parents=True)
    (tmp_path / "tests" / "other" / "skip.hcl").write_text("x", encoding="utf-8")
    assert [path.relative_to(tmp_path).as_posix() for path in docgen.definition_files(tmp_path)] == [
        "configs/ct.hcl",
        "tests/vm/debian.hcl",
    ]

    target = tmp_path / "site"
    (target / "configs").mkdir(parents=True)
    (target / "configs" / "stale.hcl").write_text("old", encoding="utf-8")
    copies = docgen.write_definitions(target, tmp_path)
    assert (target / "configs" / "ct.hcl").read_text(encoding="utf-8") == 'hostname = "x"\n'
    assert not (target / "configs" / "stale.hcl").exists()
    assert (target / "tests" / "vm" / "debian.hcl").is_file() and not (target / "tests" / "other").exists()
    assert copies == [target / "configs" / "ct.hcl", target / "tests" / "vm" / "debian.hcl"]


def test_the_coverage_report_is_copied_into_the_site(tmp_path):
    report = tmp_path / "coverage"
    report.mkdir()
    (report / "index.html").write_text("report", encoding="utf-8")
    (report / ".gitignore").write_text("*", encoding="utf-8")
    site = tmp_path / "site"
    (site / "coverage").mkdir(parents=True)
    (site / "coverage" / "old.html").write_text("old", encoding="utf-8")

    destination = docgen.write_coverage(site, report)

    assert destination is not None and destination == site / "coverage"
    assert (destination / "index.html").read_text(encoding="utf-8") == "report"
    assert not (destination / "old.html").exists() and not (destination / ".gitignore").exists()


def test_without_a_coverage_report_an_old_copy_is_removed(tmp_path):
    site = tmp_path / "site"
    (site / "coverage").mkdir(parents=True)
    assert docgen.write_coverage(site, tmp_path / "missing") is None
    assert not (site / "coverage").exists()


def test_the_site_step_warns_without_a_coverage_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(docgen, "update_navigation", lambda: False)
    monkeypatch.setattr(docgen, "write_version_css", lambda: docgen.SITE / "v.css")
    monkeypatch.setattr(docgen, "write_site", lambda: [])
    monkeypatch.setattr(docgen, "write_definitions", lambda: [])
    monkeypatch.setattr(docgen, "write_coverage", lambda: None)
    assert docgen.site_step() == [docgen.SITE / "v.css"]
    assert "warning: no coverage report" in capsys.readouterr().err


def test_the_site_step_lists_the_coverage_copy(monkeypatch, capsys):
    monkeypatch.setattr(docgen, "update_navigation", lambda: False)
    monkeypatch.setattr(docgen, "write_version_css", lambda: docgen.SITE / "v.css")
    monkeypatch.setattr(docgen, "write_site", lambda: [])
    monkeypatch.setattr(docgen, "write_definitions", lambda: [])
    monkeypatch.setattr(docgen, "write_coverage", lambda: docgen.SITE / "coverage")
    assert docgen.site_step() == [docgen.SITE / "v.css", docgen.SITE / "coverage"]
    assert capsys.readouterr().err == ""


def test_the_navigation_has_definitions_and_code_coverage_tabs():
    import tomllib

    nav = tomllib.loads((docgen.ROOT / "zensical.toml").read_text(encoding="utf-8"))["project"]["nav"]
    assert {"Code Coverage": "coverage/index.html"} in nav
    definitions = {
        "Definitions": [
            {
                "Definitions": [
                    "definitions/index.md",
                    {"Containers (CT)": "definitions/ct.md"},
                    {"Virtual Machines (VM)": "definitions/vm.md"},
                ]
            }
        ]
    }
    assert definitions in nav


def test_a_first_build_creates_the_coverage_copy_and_the_definitions(tmp_path):
    report = tmp_path / "coverage"
    report.mkdir()
    (report / "index.html").write_text("report", encoding="utf-8")
    site = tmp_path / "site"
    site.mkdir()
    destination = docgen.write_coverage(site, report)
    assert destination is not None and (destination / "index.html").is_file()
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "a.hcl").write_text("x", encoding="utf-8")
    assert len(docgen.write_definitions(site, tmp_path)) == 1


def test_the_definitions_page_links_the_copies(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "ct.hcl").write_text("x", encoding="utf-8")
    (tmp_path / "configs" / "vm.hcl").write_text("x", encoding="utf-8")
    (tmp_path / "tests" / "ct").mkdir(parents=True)
    (tmp_path / "tests" / "ct" / "minimal.hcl").write_text("x", encoding="utf-8")
    page = docgen.definitions_page(tmp_path)
    assert docgen.is_generated(page) and "# Definitions" in page
    assert "## `configs/`" in page and "[`ct.hcl`](ct.md)" in page and "[`vm.hcl`](vm.md)" in page
    assert "[`minimal.hcl`](tests/ct/minimal.md)" in page and "tests/vm" not in page
    assert (
        docgen.site_pages(tmp_path / "none", docgen.README, tmp_path / "none.md", tmp_path)["definitions/index.md"]
        == page
    )


def test_a_definition_file_is_shown_in_a_code_block_on_its_own_page(tmp_path):
    (tmp_path / "configs").mkdir()
    ct = tmp_path / "configs" / "ct.hcl"
    ct.write_text('## a comment\nhostname = "x"\n', encoding="utf-8")
    (tmp_path / "tests" / "ct").mkdir(parents=True)
    example = tmp_path / "tests" / "ct" / "minimal.hcl"
    example.write_text("a = <<EOT\n```\nEOT\n", encoding="utf-8")

    assert docgen.definition_page_name(ct, tmp_path) == "definitions/ct.md"
    assert docgen.definition_page_name(example, tmp_path) == "definitions/tests/ct/minimal.md"

    page = docgen.definition_page(ct, tmp_path)
    assert "# `configs/ct.hcl`" in page and "[Download `ct.hcl`](../configs/ct.hcl)" in page
    assert '```hcl\n## a comment\nhostname = "x"\n```\n' in page
    nested = docgen.definition_page(example, tmp_path)
    assert "(../../../tests/ct/minimal.hcl)" in nested
    assert "````hcl\na = <<EOT\n```\nEOT\n````" in nested  # the fence is longer than the backticks inside


def test_the_readme_links_to_the_pages_not_to_the_downloads(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "ct.hcl").write_text("x", encoding="utf-8")
    text = "see [configs/ct.hcl](configs/ct.hcl) and [other](configs/none.hcl)"
    assert (
        docgen.readme_for_site(text, tmp_path)
        == "see [configs/ct.hcl](definitions/ct.md) and [other](configs/none.hcl)"
    )
    pages = docgen.site_pages(tmp_path / "none", docgen.README, tmp_path / "x.md", tmp_path)
    assert "definitions/ct.md" in pages and "](definitions/ct.md)" not in pages["definitions/index.md"]


def test_the_site_uses_most_of_the_page_width():
    import tomllib

    project = tomllib.loads((docgen.ROOT / "zensical.toml").read_text(encoding="utf-8"))["project"]
    assert "stylesheets/extra.css" in project["extra_css"]
    assert "max-width: 80%" in (docgen.SITE / "stylesheets" / "extra.css").read_text(encoding="utf-8")


def test_the_code_coverage_tab_opens_in_a_new_tab():
    import tomllib

    project = tomllib.loads((docgen.ROOT / "zensical.toml").read_text(encoding="utf-8"))["project"]
    assert "javascripts/coverage-tab.js" in project["extra_javascript"]
    script = (docgen.ROOT / "docs" / "src" / "javascripts" / "coverage-tab.js").read_text(encoding="utf-8")
    assert 'a[href$="coverage/index.html"]' in script
    assert 'link.target = "_blank"' in script


def test_definition_pages_hide_the_table_of_contents(tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "ct.hcl").write_text("x", encoding="utf-8")
    pages = docgen.site_pages(tmp_path / "none", docgen.README, tmp_path / "none.md", tmp_path)
    for name in ("definitions/index.md", "definitions/ct.md"):
        assert pages[name].startswith("---\nhide:\n  - toc\n---\n\n" + docgen.GENERATED)
    assert not pages["index.md"].startswith("---")
    assert docgen.is_generated(pages["definitions/ct.md"]) and docgen.is_generated(pages["index.md"])
    assert not docgen.is_generated("# mine")


def test_every_section_has_its_own_page():
    import tomllib

    nav = tomllib.loads((docgen.ROOT / "zensical.toml").read_text(encoding="utf-8"))["project"]["nav"]
    sections = [
        item
        for tab in nav
        if isinstance(tab, dict)
        for value in tab.values()
        if isinstance(value, list)
        for item in value
        if isinstance(item, dict)
        for pages in item.values()
        if isinstance(pages, list)
    ]
    assert len(sections) == 3  # Manual, API Reference, Definitions
    assert all(
        isinstance(pages[0], str) and pages[0].endswith("/index.md") for item in sections for pages in item.values()
    )


def test_the_manual_section_page(tmp_path):
    with_page = docgen.manual_page(True)
    assert docgen.is_generated(with_page) and "[proxmox(1)](proxmox.1.md)" in with_page
    assert "(../../definitions/index.md)" in with_page
    assert "proxmox.1.md" not in docgen.manual_page(False)
    pages = docgen.site_pages(tmp_path / "none", docgen.README, tmp_path / "missing.md", tmp_path)
    assert pages["man/man1/index.md"] == docgen.manual_page(False)


def test_the_reference_index_does_not_replace_the_package_page():
    pages = docgen.reference_pages()
    assert "# `proxmox`" in pages["proxmox.md"] and "# API Reference" in pages[docgen.INDEX_NAME]


def test_every_reference_page_is_in_the_navigation():
    import tomllib

    nav = tomllib.loads((docgen.ROOT / "zensical.toml").read_text(encoding="utf-8"))["project"]["nav"]
    api = next(
        pages
        for tab in nav
        if isinstance(tab, dict)
        for value in tab.values()
        if isinstance(value, list)
        for item in value
        if isinstance(item, dict)
        for name, pages in item.items()
        if name == "API Reference"
    )
    listed = [path for entry in api[1:] for path in entry.values()]
    assert api[0] == "reference/index.md"
    stems = sorted(path.stem for path in docgen.REFERENCE.glob("*.md") if path.stem != "index")
    assert listed == [f"reference/{stem}.md" for stem in stems]


def test_the_navigation_block_is_rewritten(tmp_path):
    reference = tmp_path / "reference"
    reference.mkdir()
    for name in ("index", "pkg", "pkg.b", "pkg.a"):
        (reference / f"{name}.md").write_text("x", encoding="utf-8")
    config = tmp_path / "zensical.toml"
    block = f'        {docgen.NAV_BEGIN}\n        {{ "old" = "old.md" }},\n        {docgen.NAV_END}\n'
    config.write_text(f"nav = [\n    [\n{block}    ]\n]\n", encoding="utf-8")
    assert docgen.reference_navigation(reference) == [
        '{ "pkg" = "reference/pkg.md" },',
        '{ "pkg.a" = "reference/pkg.a.md" },',
        '{ "pkg.b" = "reference/pkg.b.md" },',
    ]
    assert docgen.update_navigation(config, reference) is True
    text = config.read_text(encoding="utf-8")
    assert '        { "pkg.a" = "reference/pkg.a.md" },' in text and "old" not in text and "index.md" not in text
    assert docgen.update_navigation(config, reference) is False  # nothing left to change


def test_a_config_without_the_navigation_block_is_an_error(tmp_path):
    config = tmp_path / "zensical.toml"
    config.write_text("nav = []\n", encoding="utf-8")
    with pytest.raises(ValueError, match="BEGIN generated"):
        docgen.update_navigation(config, tmp_path)


def _git(stdout: str, returncode: int = 0):
    import subprocess

    def run(command, **kwargs):
        assert command == ["git", "describe", "--tags", "--always"] and kwargs["cwd"] == Path("repo")
        return subprocess.CompletedProcess(command, returncode, stdout, "")

    return run


def test_the_version_is_what_git_describes():
    assert docgen.git_version(Path("repo"), _git("0.0.5-42-g9be71b3\n")) == "0.0.5-42-g9be71b3"


@pytest.mark.parametrize("result", [_git("", 128), _git("\n")])
def test_without_a_description_the_installed_version_is_used(result):
    from importlib.metadata import version

    assert docgen.git_version(Path("repo"), result) == version("proxmox-cli")


def test_without_git_the_installed_version_is_used():
    from importlib.metadata import version

    def missing(command, **kwargs):
        raise FileNotFoundError("git")

    assert docgen.git_version(Path("repo"), missing) == version("proxmox-cli")


def test_the_version_stylesheet_shows_the_version_and_hides_the_facts():
    css = docgen.version_css('0.0.5-42-g9be71b3"; } body { display: none')
    assert 'content: "0.0.5-42-g9be71b3bodydisplaynone";' in css  # nothing that could end the CSS string is kept
    assert ".md-source__facts {\n  display: none;" in css and "::after" in css


def test_the_version_stylesheet_is_written(tmp_path):
    path = docgen.write_version_css(tmp_path, "1.2.3")
    assert path == tmp_path / "stylesheets" / "version.css"
    assert 'content: "1.2.3";' in path.read_text(encoding="utf-8")
    assert 'content: "' in docgen.write_version_css(tmp_path).read_text(encoding="utf-8")  # the checkout's own


def test_the_header_links_to_the_repository():
    import tomllib

    project = tomllib.loads((docgen.ROOT / "zensical.toml").read_text(encoding="utf-8"))["project"]
    assert project["repo_url"] == "https://gitlab.com/thetre.dev/cli/proxmox/proxmox-cli"
    assert project["theme"]["icon"]["repo"] == "fontawesome/brands/gitlab"
    assert "stylesheets/version.css" in project["extra_css"]
