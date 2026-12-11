import copy
from typing import Any

from fake_pve import DEBIAN_CONFIG, FakeApi, forbidden, vm_node_responses
from proxmox.ct_checks import Probe
from proxmox.ct_state import PveReader
from proxmox.plan_model import CHECK_FAILED, CHECK_OK, CHECK_UNCHECKED
from proxmox.vm_checks import run_checks
from proxmox.vm_model import complete_with_defaults, config_from_api, diff_config
from vm_helpers import canon

IMAGE = "local:import/debian-13-genericcloud-amd64.qcow2"


def checks_for(extra: str, responses=None, *, create: bool = True, config: dict | None = None, base=None):
    """Run all checks for creating (or, if ``create`` is False, updating) a VM."""
    desired = canon(extra) if base is None else canon(extra, base=base)
    api = FakeApi(vm_node_responses() if responses is None else responses)
    current: dict[str, Any] = {}
    if not create:
        current = config_from_api(copy.deepcopy(DEBIAN_CONFIG if config is None else config))[0]
        desired = complete_with_defaults(desired, current)
    changes = diff_config(desired, current, existing=not create)
    checks = run_checks(desired, current, changes, Probe(PveReader(api), "pve"), create=create)
    return {check.subject: check for check in checks}


def status(checks: dict, subject: str) -> str:
    return checks[subject].status


def test_a_disk_on_a_storage_that_takes_images_is_fine():
    checks = checks_for("")

    assert status(checks, "disk[scsi0].storage") == CHECK_OK
    assert "allows content of type 'images'" in checks["disk[scsi0].storage"].detail


def test_a_storage_that_does_not_exist_or_takes_no_images_fails():
    checks = checks_for('disk "scsi1" {\n  storage = "nowhere"\n  size = "1G"\n}\n')
    assert status(checks, "disk[scsi1].storage") == CHECK_FAILED
    assert "does not exist on the node" in checks["disk[scsi1].storage"].detail

    checks = checks_for('disk "scsi1" {\n  storage = "isos"\n  size = "1G"\n}\n')
    assert status(checks, "disk[scsi1].storage") == CHECK_FAILED
    assert "does not allow content of type 'images'" in checks["disk[scsi1].storage"].detail


def test_an_image_to_import_must_exist_on_a_storage_that_holds_images_to_import():
    checks = checks_for(f'disk "scsi1" {{\n  storage = "vmdata"\n  import_from = "{IMAGE}"\n}}\n')
    assert status(checks, "disk[scsi1].import_from") == CHECK_OK

    checks = checks_for('disk "scsi1" {\n  storage = "vmdata"\n  import_from = "local:import/other.qcow2"\n}\n')
    assert "does not exist" in checks["disk[scsi1].import_from"].detail
    assert status(checks, "disk[scsi1].import_from") == CHECK_FAILED

    checks = checks_for('disk "scsi1" {\n  storage = "vmdata"\n  import_from = "isos:import/x.qcow2"\n}\n')
    assert "does not allow content of type 'import'" in checks["disk[scsi1].import_from"].detail

    checks = checks_for('disk "scsi1" {\n  storage = "vmdata"\n  import_from = "gone:import/x.qcow2"\n}\n')
    assert status(checks, "disk[scsi1].import_from") == CHECK_FAILED


def test_an_existing_volume_must_exist():
    checks = checks_for('disk "scsi1" {\n  volume = "vmdata:vm-205-disk-1"\n}\n')
    assert checks["disk[scsi1].volume"].status == CHECK_OK

    checks = checks_for('disk "scsi1" {\n  volume = "vmdata:vm-999-disk-1"\n}\n')
    assert checks["disk[scsi1].volume"].detail == "volume vmdata:vm-999-disk-1 does not exist"

    checks = checks_for('disk "scsi1" {\n  volume = "nowhere:vm-1-disk-1"\n}\n')
    assert checks["disk[scsi1].volume"].status == CHECK_FAILED


def test_the_efi_disk_and_the_tpm_need_a_storage_that_takes_images():
    checks = checks_for('efi_disk {\n  storage = "vmdata"\n}\ntpm {\n  volume = "vmdata:vm-205-disk-2"\n}\n')

    assert status(checks, "efi_disk.storage") == CHECK_OK
    assert status(checks, "tpm.volume") == CHECK_OK
    assert status(checks_for('efi_disk {\n  storage = "isos"\n}\n'), "efi_disk.storage") == CHECK_FAILED


def test_a_bridge_must_exist():
    assert status(checks_for('network "net0" {\n  bridge = "vmbr0"\n}\n'), "network[net0].bridge") == CHECK_OK
    assert status(checks_for('network "net0" {\n  bridge = "vmbr9"\n}\n'), "network[net0].bridge") == CHECK_FAILED


def test_a_pool_must_exist():
    assert status(checks_for('pool = "prod"\n'), "pool") == CHECK_OK
    assert status(checks_for('pool = "nope"\n'), "pool") == CHECK_FAILED


def test_what_the_token_cannot_see_is_unchecked():
    responses = {**vm_node_responses(), "nodes/pve/storage": forbidden(), "pools": forbidden()}

    checks = checks_for('pool = "prod"\nefi_disk {\n  storage = "vmdata"\n}\n', responses)

    for subject in ("disk[scsi0]", "pool", "efi_disk"):
        assert status(checks, subject) == CHECK_UNCHECKED
        assert "could not be checked" in checks[subject].detail


def test_firewall_references_name_a_vm():
    base = 'name = "app"\nnetwork "net0" {\n  bridge = "vmbr0"\n}\n'
    rule = 'firewall {\n  rule {\n    type = "in"\n    action = "ACCEPT"\n    source = "nolan"\n  }\n}\n'

    checks = checks_for(rule, base=base)

    assert status(checks, "firewall.rule[0].source") == CHECK_FAILED
    local = (
        'firewall {\n  alias "lan" {\n    cidr = "192.0.2.0/24"\n  }\n'
        '  rule {\n    type = "in"\n    action = "ACCEPT"\n    source = "lan"\n  }\n}\n'
    )
    assert "is defined for this VM" in checks_for(local, base=base)["firewall.rule[0].source"].detail
    guest = 'firewall {\n  rule {\n    type = "in"\n    action = "ACCEPT"\n    source = "guest/lan"\n  }\n}\n'
    assert "is not defined for this VM" in checks_for(guest, base=base)["firewall.rule[0].source"].detail


# --- an existing VM --------------------------------------------------------------------


def test_nothing_is_checked_that_does_not_change():
    assert checks_for("", create=False, base='name = "debian"\n') == {}


def test_a_disk_may_grow_but_not_shrink_or_move():
    base = 'name = "debian"\n'

    grow = checks_for(
        'disk "scsi0" {\n  storage = "vmdata"\n  size = "64G"\n  discard = true\n  iothread = true\n}\n',
        create=False,
        base=base,
    )
    assert status(grow, "disk[scsi0].size") == CHECK_OK
    assert grow["disk[scsi0].size"].detail == "grows from 32G to 64G"

    shrink = checks_for(
        'disk "scsi0" {\n  storage = "vmdata"\n  size = "8G"\n  discard = true\n  iothread = true\n}\n',
        create=False,
        base=base,
    )
    assert status(shrink, "disk[scsi0].size") == CHECK_FAILED
    assert shrink["disk[scsi0].size"].detail == "cannot shrink 32G to 8G"

    move = checks_for(
        'disk "scsi0" {\n  storage = "isos"\n  size = "32G"\n  discard = true\n  iothread = true\n}\n',
        create=False,
        base=base,
    )
    assert status(move, "disk[scsi0].storage") == CHECK_FAILED
    assert "use qm disk move" in move["disk[scsi0].storage"].detail

    replaced = checks_for(
        'disk "scsi0" {\n  volume = "vmdata:vm-205-disk-1"\n  discard = true\n  iothread = true\n}\n',
        create=False,
        base=base,
    )
    assert status(replaced, "disk[scsi0].volume") == CHECK_FAILED


def test_a_new_disk_is_checked_like_a_new_vms():
    checks = checks_for(
        'disk "scsi1" {\n  storage = "isos"\n  size = "1G"\n}\n', create=False, base='name = "debian"\n'
    )

    assert status(checks, "disk[scsi1].storage") == CHECK_FAILED


def test_a_new_efi_disk_is_checked_and_an_existing_one_cannot_change():
    config = {k: v for k, v in DEBIAN_CONFIG.items() if k != "efidisk0"}
    checks = checks_for('efi_disk {\n  storage = "isos"\n}\n', create=False, config=config, base='name = "debian"\n')
    assert status(checks, "efi_disk.storage") == CHECK_FAILED

    changed = checks_for('efi_disk {\n  storage = "vmdata"\n  type = "2m"\n}\n', create=False, base='name = "debian"\n')
    assert status(changed, "efi_disk.type") == CHECK_FAILED
    assert changed["efi_disk.type"].detail == "cannot be changed after the disk was created"
    assert not any(subject.startswith("efi_disk.storage") for subject in changed)  # the storage is the same


def test_a_bridge_that_changes_is_checked():
    base = 'name = "debian"\n'
    checks = checks_for('network "net0" {\n  bridge = "vmbr9"\n  firewall = true\n}\n', create=False, base=base)

    assert status(checks, "network[net0].bridge") == CHECK_FAILED
