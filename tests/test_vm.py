import hashlib
from pathlib import Path

import pytest

from proxmox.config import ConfigError
from proxmox.vm import load_vm_config, load_vm_config_with_digest
from samples import DEBIAN_SAMPLE


def write(name: str, text: str) -> Path:
    path = Path(name)
    path.write_text(text, encoding="utf-8")
    return path


def test_a_vm_definition_is_loaded_with_the_digest_of_its_bytes():
    data, digest = load_vm_config_with_digest(DEBIAN_SAMPLE)

    assert data["name"] == "debian"
    assert data["disk"] == [
        {"scsi0": {"storage": "vmdata", "size": "32G", "discard": True, "iothread": True}},
    ]
    assert digest == hashlib.sha256(DEBIAN_SAMPLE.read_bytes()).hexdigest()
    assert load_vm_config(DEBIAN_SAMPLE) == data


def test_an_invalid_definition_names_the_file():
    path = write("bad.hcl", 'name = "app"\nbogus = 1\n')

    with pytest.raises(ConfigError, match=r"^invalid config bad.hcl: config: unknown option\(s\): bogus"):
        load_vm_config(path)


def test_includes_merge_the_blocks_of_a_vm():
    write(
        "base.hcl",
        'name = "base"\ncpu {\n  cores = 2\n  numa = true\n}\n'
        'disk "scsi0" {\n  storage = "vmdata"\n  size = "8G"\n  ssd = true\n}\n'
        'network "net0" {\n  bridge = "vmbr0"\n}\n'
        'firewall {\n  enable = true\n  rule {\n    type = "in"\n    action = "ACCEPT"\n  }\n}\n',
    )
    path = write(
        "vm.hcl",
        'includes = ["base.hcl"]\nname = "app"\ncpu {\n  cores = 4\n}\n'
        'disk "scsi0" {\n  size = "16G"\n}\ndisk "scsi1" {\n  storage = "vmdata"\n  size = "1G"\n}\n'
        'network "net0" {\n  firewall = true\n}\n'
        'firewall {\n  rule {\n    type = "out"\n    action = "DROP"\n  }\n}\n',
    )

    data, digest = load_vm_config_with_digest(path)

    assert data["name"] == "app"
    assert data["cpu"] == [{"cores": 4, "numa": True}]
    assert data["disk"] == [
        {"scsi0": {"storage": "vmdata", "size": "16G", "ssd": True}},
        {"scsi1": {"storage": "vmdata", "size": "1G"}},
    ]
    assert data["network"] == [{"net0": {"bridge": "vmbr0", "firewall": True}}]
    assert [rule["type"] for rule in data["firewall"][0]["rule"]] == ["in", "out"]
    assert digest != hashlib.sha256(path.read_bytes()).hexdigest()  # every file counts


def test_an_include_loop_is_an_error():
    write("a.hcl", 'includes = ["b.hcl"]\n')
    path = write("b.hcl", 'includes = ["a.hcl"]\n')

    with pytest.raises(ConfigError, match="include loop"):
        load_vm_config(path)
