"""``proxmox check --prepare-e2e``: it boots the lab VM itself and shuts it down again, so this file sorts before the
other end-to-end tests (they start the VM for the run; two VMs cannot listen on the same ports). It is also the
preflight check of docker/ci/e2e-cmd.sh, which therefore does not boot the VM for it once more.
"""

from proxmox import cli


def test_check_prepare_e2e_boots_the_lab_checks_it_and_shuts_it_down(capsys, software):
    # without KVM the check has to be told so, like the run: else it reports /dev/kvm as missing
    assert cli.main(["-v", "check", "--prepare-e2e", *(["--software"] if software else [])]) == 0

    text = capsys.readouterr()
    assert "[ok] ssh login" in text.out + text.err and "starting the lab VM" in text.err
