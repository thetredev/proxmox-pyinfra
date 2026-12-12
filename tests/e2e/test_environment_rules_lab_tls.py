"""The lab's certificate settings: the end-to-end tests need both its CA bundle and its fingerprint (developers only).

Like the other environment rules, these need no lab: they only read the settings (``pytest --end-to-end``).
"""

import pytest

from proxmox import lab
from proxmox.config import ConfigError


@pytest.mark.parametrize(
    ("settings", "missing"),
    [
        ({}, "PROXMOX_E2E_CA_BUNDLE and PROXMOX_E2E_SSL_FINGERPRINT"),
        ({"PROXMOX_E2E_CA_BUNDLE": "/ca.pem"}, "PROXMOX_E2E_SSL_FINGERPRINT"),
        ({"PROXMOX_E2E_SSL_FINGERPRINT": "00" * 32}, "PROXMOX_E2E_CA_BUNDLE"),
    ],
)
def test_the_end_to_end_tests_need_the_ca_bundle_and_the_fingerprint(settings, missing):
    with pytest.raises(ConfigError, match=missing):
        lab.tls_environment(lab.e2e_environment(None, settings))


def test_the_end_to_end_tests_check_the_lab_with_both_settings():
    settings = {"PROXMOX_E2E_CA_BUNDLE": "/ca.pem", "PROXMOX_E2E_SSL_FINGERPRINT": "00" * 32}

    assert lab.tls_environment(lab.e2e_environment(None, settings)) == {
        "PROXMOX_CA_BUNDLE": "/ca.pem",
        "PROXMOX_SSL_FINGERPRINT": "00" * 32,
    }
