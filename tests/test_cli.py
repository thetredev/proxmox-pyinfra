import json

import pytest
import requests
from proxmoxer import ResourceException

from proxmox import cli

# The smallest valid CT config: hostname and rootfs are required.
MINIMAL_CT = 'hostname = "app"\n\nrootfs {\n  storage = "ct"\n  size    = "8G"\n}\n\n'


def test_version_prints_pve_version(pve_env, fake_proxmox_api, capsys):
    assert cli.main(["version"]) == 0

    assert capsys.readouterr().out == "8.2.4\n"


def test_version_reads_credentials_from_dotenv(isolated_cwd, fake_proxmox_api, monkeypatch, capsys):
    for name in ("PROXMOX_HOST", "PROXMOX_USER", "PROXMOX_TOKEN_NAME", "PROXMOX_TOKEN_VALUE"):
        monkeypatch.delenv(name, raising=False)
    (isolated_cwd / ".env").write_text(
        "PROXMOX_HOST=pve.example.invalid\n"
        "PROXMOX_USER=root@pam\n"
        "PROXMOX_TOKEN_NAME=proxmox-cli\n"
        "PROXMOX_TOKEN_VALUE=from-dotenv\n"
    )

    assert cli.main(["version"]) == 0

    assert capsys.readouterr().out == "8.2.4\n"
    assert fake_proxmox_api.instances[0].kwargs["token_value"] == "from-dotenv"


def test_version_uses_env_credentials(pve_env, fake_proxmox_api):
    cli.main(["version"])

    client = fake_proxmox_api.instances[0]
    assert client.host == "pve.example.invalid"
    assert client.kwargs["user"] == "root@pam"
    assert client.kwargs["token_name"] == "proxmox-cli"
    assert client.kwargs["token_value"] == "00000000-0000-0000-0000-000000000000"
    assert client.kwargs["verify_ssl"] is True


def test_version_honours_verify_ssl_env(pve_env, fake_proxmox_api, monkeypatch):
    monkeypatch.setenv("PROXMOX_VERIFY_SSL", "false")

    cli.main(["version"])

    assert fake_proxmox_api.instances[0].kwargs["verify_ssl"] is False


def test_version_fails_without_configuration(monkeypatch, capsys):
    for name in ("PROXMOX_HOST", "PROXMOX_USER", "PROXMOX_TOKEN_NAME", "PROXMOX_TOKEN_VALUE"):
        monkeypatch.delenv(name, raising=False)

    assert cli.main(["version"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "missing required environment variables" in captured.err


def test_version_reports_api_error(pve_env, fake_proxmox_api, capsys):
    fake_proxmox_api.error = ResourceException(401, "Unauthorized", "no valid token")

    assert cli.main(["version"]) == 1

    assert "error: 401 Unauthorized" in capsys.readouterr().err


def test_version_reports_connection_error(pve_env, fake_proxmox_api, capsys):
    fake_proxmox_api.error = requests.ConnectionError("host unreachable")

    assert cli.main(["version"]) == 1

    assert "host unreachable" in capsys.readouterr().err


def test_ct_prints_parsed_config_as_json(isolated_cwd, capsys):
    (isolated_cwd / "app.hcl").write_text(
        f'{MINIMAL_CT}cpu {{\n  cores = 2\n}}\n\nnetwork "net0" {{\n'
        f'  name   = "eth0"\n  bridge = "vmbr0"\n}}\n'
    )

    assert cli.main(["ct", "app.hcl"]) == 0

    out = capsys.readouterr().out
    assert json.loads(out) == {
        "hostname": "app",
        "rootfs": [{"storage": "ct", "size": "8G"}],
        "cpu": [{"cores": 2}],
        "network": [{"net0": {"name": "eth0", "bridge": "vmbr0"}}],
    }


def test_ct_reports_missing_file(isolated_cwd, capsys):
    assert cli.main(["ct", "missing.hcl"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "cannot read config file" in captured.err


def test_ct_reports_invalid_dns_block(isolated_cwd, capsys):
    (isolated_cwd / "app.hcl").write_text(MINIMAL_CT + 'dns {\n  servers = ["not-an-ip"]\n}\n')

    assert cli.main(["ct", "app.hcl"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "dns: invalid IPv4 or IPv6 address 'not-an-ip'" in captured.err


def test_ct_reports_missing_required_options(isolated_cwd, capsys):
    (isolated_cwd / "app.hcl").write_text('hostname = "app"\n')

    assert cli.main(["ct", "app.hcl"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "missing required option(s): rootfs" in captured.err


def test_ct_requires_config_file(capsys):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["ct"])

    assert exc_info.value.code == 2


def test_main_requires_a_command():
    with pytest.raises(SystemExit) as exc_info:
        cli.main([])

    assert exc_info.value.code == 2


def test_main_rejects_unknown_command():
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["bogus"])

    assert exc_info.value.code == 2
