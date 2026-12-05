import pytest

from proxmox.config import ConfigError, PveConfig

VALID_ENV = {
    "PROXMOX_HOST": "pve.example.invalid",
    "PROXMOX_USER": "root@pam",
    "PROXMOX_TOKEN_NAME": "proxmox-cli",
    "PROXMOX_TOKEN_VALUE": "secret",
}


def test_from_env_reads_required_variables():
    config = PveConfig.from_env(VALID_ENV)

    assert config == PveConfig(
        host="pve.example.invalid",
        user="root@pam",
        token_name="proxmox-cli",
        token_value="secret",
        verify_ssl=True,
    )


@pytest.mark.parametrize("name", list(VALID_ENV))
def test_from_env_reports_missing_variable(name):
    environ = {key: value for key, value in VALID_ENV.items() if key != name}

    with pytest.raises(ConfigError, match=name):
        PveConfig.from_env(environ)


def test_from_env_reports_all_missing_variables():
    with pytest.raises(ConfigError) as exc_info:
        PveConfig.from_env({})

    for name in VALID_ENV:
        assert name in str(exc_info.value)


def test_from_env_treats_empty_variable_as_missing():
    with pytest.raises(ConfigError, match="PROXMOX_HOST"):
        PveConfig.from_env({**VALID_ENV, "PROXMOX_HOST": ""})


@pytest.mark.parametrize("value", ["1", "true", "TRUE", " yes ", "on"])
def test_verify_ssl_true_values(value):
    config = PveConfig.from_env({**VALID_ENV, "PROXMOX_VERIFY_SSL": value})

    assert config.verify_ssl is True


@pytest.mark.parametrize("value", ["0", "false", "False", "no", "OFF"])
def test_verify_ssl_false_values(value):
    config = PveConfig.from_env({**VALID_ENV, "PROXMOX_VERIFY_SSL": value})

    assert config.verify_ssl is False


def test_verify_ssl_rejects_unknown_value():
    with pytest.raises(ConfigError, match="PROXMOX_VERIFY_SSL"):
        PveConfig.from_env({**VALID_ENV, "PROXMOX_VERIFY_SSL": "maybe"})


def test_from_env_defaults_to_os_environ(monkeypatch):
    for name, value in VALID_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("PROXMOX_VERIFY_SSL", raising=False)

    assert PveConfig.from_env().host == "pve.example.invalid"
