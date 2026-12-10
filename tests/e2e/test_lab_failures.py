"""The lab says no: a plan whose checks fail creates nothing, a disk cannot shrink, a missing CT and a damaged diff
file are reported (``pytest --end-to-end``; developers only). Each test uses its own container ID (9111 ...).
"""

import pytest

from proxmox import cli

# TLS is never verified in these tests (like curl -k), so urllib3 warns on every request
pytestmark = pytest.mark.filterwarnings("ignore::urllib3.exceptions.InsecureRequestWarning")


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ('\npool = "no-such-pool"\n', "pool"),
        ('\nnetwork "net0" {\n  name   = "eth0"\n  bridge = "vmbr9"\n}\n', "vmbr9"),
    ],
)
def test_a_plan_with_a_failed_check_creates_nothing(cts, capsys, extra, message):
    config = cts.file(9111, extra)
    diff = cts.directory / "failed9111.bin"
    capsys.readouterr()

    assert cli.main(["ct", "plan", str(config), "--yes", "--output", str(diff)]) == 1  # a failed check
    text = capsys.readouterr()
    assert "[FAILED]" in text.out + text.err and message in text.out + text.err
    assert not diff.exists()  # not stored: it cannot be applied
    assert cli.main(["ct", "list", "-j"]) == 0


def test_a_disk_cannot_shrink(cts, capsys, software):
    if software:  # every CT takes minutes there: the CT of test_off_takes_no_snapshot has grown to 2G already
        pytest.skip("without KVM: test_lab_snapshots.test_off_takes_no_snapshot checks it")
    big = cts.file(9112, size="2G")
    cts.created.append(9112)
    diff = cts.directory / "big9112.bin"
    assert cli.main(["ct", "plan", str(big), "--yes", "--output", str(diff)]) == 0
    assert cli.main(["ct", "apply", str(diff), "--yes"]) == 0

    small = cts.file(9112, size="1G")  # the same CT with a smaller root disk: planned, refused
    capsys.readouterr()
    assert cli.main(["ct", "plan", str(small), "--yes"]) == 1
    text = capsys.readouterr()
    assert "cannot shrink 2G to 1G" in text.out + text.err


def test_a_missing_ct_is_reported_by_each_command_that_needs_one(lab_env, capsys):
    assert cli.main(["ct", "show", "9199"]) == 1
    assert cli.main(["ct", "start", "9199", "--yes"]) == 1
    assert cli.main(["ct", "snapshot", "9199"]) == 1
    assert "9199" in capsys.readouterr().err


def test_a_damaged_diff_file_is_reported(tmp_path, capsys):
    diff = tmp_path / "damaged.bin"
    diff.write_bytes(b"not a plan at all")

    assert cli.main(["ct", "diff", str(diff)]) == 1
    assert "diff file" in capsys.readouterr().err
