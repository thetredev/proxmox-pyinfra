import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from proxmox import cli, manpage
from proxmox.cli import commands
from proxmox.cli.parser import build_parser, parse_arguments
from proxmox.config import ConfigError
from proxmox.plan_model import CHECK_FAILED, CHECK_OK, Check
from proxmox.plan_render import render_checks


def test_the_committed_page_is_up_to_date():
    assert manpage.PAGE.read_text(encoding="utf-8") == manpage.build_manpage(), (
        "run `uv run python -m proxmox.manpage` and commit src/proxmox/data/proxmox.1"
    )


def test_the_command_uses_the_generated_page():
    assert commands.MANUAL == manpage.PAGE


def test_every_command_and_every_option_is_in_the_page():
    page = manpage.build_manpage()
    for leaf in manpage._walk(build_parser()):
        assert f'.SS "{leaf.prog}"' in page
    for option in ("\\-\\-output", "\\-\\-bootstrap\\-internet", "\\-\\-wait\\-timeout", "\\-\\-hostname"):
        assert option in page


def test_the_page_has_the_global_options_once_and_the_configuration_reference():
    page = manpage.build_manpage()
    assert page.count("\\fB\\-\\-log\\-file\\fR") == 1
    assert ".SH OPTIONS OF EVERY COMMAND" in page
    assert '.SH "CONFIGURATION FILE ct.hcl"' in page
    assert '.SS "bootstrap { }  \\- shell commands' in page
    assert "PROXMOX_SSH_PUBKEY" in page


def test_the_configuration_comes_from_the_files_of_the_directory(tmp_path):
    (tmp_path / "vm.hcl").write_text(
        "## =====\n## vm.hcl - a title\n## =====\n##\n## .dot and \\\\ and -dash\n#   example = 1\nplain = 2\n",
        encoding="utf-8",
    )
    page = manpage.build_manpage(tmp_path)
    assert '.SH "CONFIGURATION FILE vm.hcl"' in page
    assert '.SS "vm.hcl \\- a title"' in page
    assert "\\&.dot and \\e\\e and \\-dash" in page
    assert "#   example = 1" in page and "plain = 2" in page
    assert "ct.hcl" not in page


def test_escape_protects_roff():
    assert manpage.escape("a-b\\c") == "a\\-b\\ec"
    assert manpage.escape(".x") == "\\&.x"
    assert manpage.escape("'x") == "\\&'x"


def test_main_writes_the_page(tmp_path, monkeypatch, capsys):
    target = tmp_path / "out" / "proxmox.1"
    monkeypatch.setattr(manpage, "PAGE", target)
    assert manpage.main() == 0
    assert target.read_text(encoding="utf-8").startswith('.\\"')
    assert "wrote" in capsys.readouterr().err


# --- doc / man --------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["doc", "man"])
def test_doc_and_man_are_the_same_command(name):
    assert parse_arguments([name]).run == "doc"


def test_doc_runs_man_on_the_page(monkeypatch):
    calls = []
    monkeypatch.setattr(commands.shutil, "which", lambda name: "/usr/bin/man")

    def fake_run(command, check):
        calls.append(command)
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(commands.subprocess, "run", fake_run)
    assert cli.main(["man"]) == 3
    assert calls == [["/usr/bin/man", "-l", str(commands.MANUAL)]]


def test_doc_without_man_is_an_error(monkeypatch, capsys):
    monkeypatch.setattr(commands.shutil, "which", lambda name: None)
    assert cli.main(["doc"]) == 1
    assert "`man` is not installed" in capsys.readouterr().err
    assert Path(commands.MANUAL).is_file()


def test_render_checks_lines():
    text = render_checks([Check("a", CHECK_OK, "fine"), Check("b", CHECK_FAILED, "bad")])
    assert text == "  [ok] a: fine\n  [FAILED] b: bad"
    assert ConfigError  # imported for the error type used by the command


def test_the_help_lists_doc_with_its_alias_on_a_line_of_its_own(capsys):
    with pytest.raises(SystemExit):
        cli.main(["-h"])
    lines = capsys.readouterr().out.splitlines()
    position = next(i for i, line in enumerate(lines) if line.lstrip().startswith("doc "))
    assert lines[position].split() == ["doc", "Show", "the", "manual", "page", "(proxmox(1))", "with", "man"]
    assert lines[position + 1].strip() == "Alias: man"
    assert "doc (man)" not in "\n".join(lines)


def test_only_the_names_are_coloured_in_the_alias_line(monkeypatch):
    from proxmox.cli.parser import _Formatter

    formatter = _Formatter(prog="proxmox")
    monkeypatch.setattr(type(formatter), "_theme", property(lambda self: SimpleNamespace(action="<", reset=">")))
    assert formatter._split_lines("Show it\nAlias: [[man]], [[x]]", 80) == ["Show it", "Alias: <man>, <x>"]
