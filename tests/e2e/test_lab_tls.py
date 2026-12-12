"""The certificate of the Proxmox lab VM, checked each way the tool offers (``pytest --end-to-end``; developers only).

The lab's CA bundle and fingerprint come from ``PROXMOX_E2E_CA_BUNDLE`` and ``PROXMOX_E2E_SSL_FINGERPRINT``, which
``lab_env`` requires. Each test changes only the TLS variables it is about.
"""

import os

import pytest

from proxmox import cli

pytestmark = pytest.mark.filterwarnings("ignore::urllib3.exceptions.InsecureRequestWarning")

WRONG_FINGERPRINT = "00" * 32


def test_the_lab_certificate_is_checked_against_its_ca_bundle(lab_env, monkeypatch, capsys):
    monkeypatch.delenv("PROXMOX_SSL_FINGERPRINT")

    assert cli.main(["pve", "version"]) == 0
    assert os.environ["PROXMOX_CA_BUNDLE"] and capsys.readouterr().out.strip()


def test_the_lab_certificate_is_pinned_by_its_fingerprint_alone(lab_env, monkeypatch, capsys):
    monkeypatch.delenv("PROXMOX_CA_BUNDLE")

    assert cli.main(["pve", "version"]) == 0
    assert capsys.readouterr().out.strip()


def test_the_lab_certificate_is_checked_with_both(lab_env, capsys):
    assert cli.main(["pve", "version"]) == 0
    assert capsys.readouterr().out.strip()


def test_a_fingerprint_that_does_not_match_refuses_the_lab(lab_env, monkeypatch, capsys):
    monkeypatch.setenv("PROXMOX_SSL_FINGERPRINT", WRONG_FINGERPRINT)

    assert cli.main(["pve", "version"]) == 1
    assert "SSL" in capsys.readouterr().err


def test_the_system_trust_store_does_not_know_the_lab(lab_env, monkeypatch, capsys):
    monkeypatch.delenv("PROXMOX_CA_BUNDLE")
    monkeypatch.delenv("PROXMOX_SSL_FINGERPRINT")

    assert cli.main(["pve", "version"]) == 1
    assert "SSL" in capsys.readouterr().err
