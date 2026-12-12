import subprocess
from pathlib import Path

import pytest

from proxmox import cli, manual
from proxmox.cli import commands
from proxmox.config import ConfigError
from proxmox.manual import install_page, man_search_path, user_man_directory


@pytest.fixture
def page(tmp_path: Path) -> Path:
    path = tmp_path / "source" / "proxmox.1"
    path.parent.mkdir()
    path.write_text(".TH PROXMOX 1\n", encoding="utf-8")
    return path


def test_user_man_directory_follows_xdg(tmp_path):
    assert user_man_directory({}, tmp_path) == tmp_path / ".local" / "share" / "man"
    assert user_man_directory({"XDG_DATA_HOME": "/x"}, tmp_path) == Path("/x/man")


def test_a_user_installs_into_a_directory_man_already_searches(page, tmp_path):
    home = tmp_path / "home"
    wanted = home / ".local/share/man"
    target = install_page(
        page, search_path=lambda: [Path("/usr/share/man"), wanted], environ={}, home=home, is_root=False
    )
    assert target == wanted / "man1" / "proxmox.1"
    assert target.read_text(encoding="utf-8") == ".TH PROXMOX 1\n"
    assert target.stat().st_mode & 0o777 == 0o644


def test_a_user_directory_is_made_if_man_then_searches_it(page, tmp_path):
    home = tmp_path / "home"
    wanted = home / ".local/share/man"

    def search():  # man lists a directory only once it exists
        return [wanted] if (wanted / "man1").is_dir() else [Path("/usr/share/man")]

    target = install_page(page, search_path=search, environ={}, home=home, is_root=False)
    assert target.is_file()


def test_a_user_without_a_man_directory_is_told_to_run_as_root(page, tmp_path):
    home = tmp_path / "home"
    with pytest.raises(ConfigError, match="as root"):
        install_page(page, search_path=lambda: [Path("/usr/share/man")], environ={}, home=home, is_root=False)
    assert not (home / ".local/share/man/man1").exists()  # what was made for the test is removed again


def test_an_existing_man1_directory_is_kept_when_the_install_fails(page, tmp_path):
    home = tmp_path / "home"
    (home / ".local/share/man/man1").mkdir(parents=True)
    with pytest.raises(ConfigError):
        install_page(page, search_path=lambda: [], environ={}, home=home, is_root=False)
    assert (home / ".local/share/man/man1").is_dir()


def test_root_installs_below_usr_local(page, tmp_path, monkeypatch):
    monkeypatch.setattr(manual, "SYSTEM_MAN_DIRECTORY", tmp_path / "usr/local/share/man")
    target = install_page(page, search_path=lambda: [Path("/usr/share/man")], is_root=True)
    assert target == tmp_path / "usr/local/share/man/man1/proxmox.1"


def test_root_uses_the_local_directory_man_lists(page, tmp_path, monkeypatch):
    local = tmp_path / "usr/local/share/man"
    monkeypatch.setattr(manual, "SYSTEM_MAN_DIRECTORY", local)
    target = install_page(page, search_path=lambda: [local / "sub"], is_root=True)
    assert target == local / "sub/man1/proxmox.1"


def test_man_search_path_reads_manpath(monkeypatch):
    monkeypatch.setattr(manual.shutil, "which", lambda name: "/usr/bin/manpath")
    monkeypatch.setattr(
        manual.subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(command, 0, "/a:/b/c\n", "")
    )
    assert man_search_path() == [Path("/a"), Path("/b/c")]


def test_man_search_path_without_manpath(monkeypatch):
    monkeypatch.setattr(manual.shutil, "which", lambda name: None)
    with pytest.raises(ConfigError, match="manpath"):
        man_search_path()


@pytest.mark.parametrize("name", ["man", "doc"])
def test_the_command_installs_every_page(name, monkeypatch, capsys, tmp_path):
    seen = []
    monkeypatch.setattr(commands, "install_page", lambda source: seen.append(source.name) or tmp_path / source.name)
    assert cli.main([name, "install"]) == 0
    assert seen == ["proxmox.1", "proxmox.ct.1", "proxmox.vm.1"]
    err = capsys.readouterr().err
    assert "Installed the manual page as" in err and "`man proxmox.ct` shows it" in err


@pytest.mark.parametrize(("kind", "name"), [("cli", "proxmox.1"), ("ct", "proxmox.ct.1"), ("vm", "proxmox.vm.1")])
def test_the_command_installs_one_page(kind, name, monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(commands, "install_page", lambda source: seen.append(source.name) or tmp_path / source.name)
    assert cli.main(["man", kind, "install"]) == 0
    assert seen == [name]


def test_the_command_reports_the_root_hint(monkeypatch, capsys):
    def refuse(source):
        raise ConfigError("run `proxmox man install` as root")

    monkeypatch.setattr(commands, "install_page", refuse)
    assert cli.main(["man", "install"]) == 1
    assert "as root" in capsys.readouterr().err


def test_the_command_line_page_lists_the_install_commands():
    from proxmox.manpage import build_manpage

    page = build_manpage()
    assert '.SS "proxmox man install"' in page and '.SS "proxmox man cli install"' in page


def test_a_page_is_installed_under_its_own_file_name(page, tmp_path):
    ct_page = page.with_name("proxmox.ct.1")
    ct_page.write_text(".TH PROXMOX.CT 1\n", encoding="utf-8")
    wanted = tmp_path / "data" / "man"
    (wanted / "man1").mkdir(parents=True)

    target = install_page(
        ct_page,
        search_path=lambda: [wanted],
        environ={"XDG_DATA_HOME": str(tmp_path / "data")},
        home=tmp_path,
        is_root=False,
    )

    assert target == wanted / "man1" / "proxmox.ct.1"
