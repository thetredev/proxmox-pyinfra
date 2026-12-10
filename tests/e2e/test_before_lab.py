"""``proxmox check --prepare-e2e``: it boots the lab VM itself and shuts it down again, so this file sorts before the
other end-to-end tests (they start the VM for the run; two VMs cannot listen on the same ports).
"""

from proxmox import cli


def test_check_prepare_e2e_boots_the_lab_checks_it_and_shuts_it_down(capsys):
    assert cli.main(["check", "--prepare-e2e"]) == 0

    text = capsys.readouterr()
    assert "[ok] ssh login" in text.out + text.err and "starting the lab VM" in text.err
