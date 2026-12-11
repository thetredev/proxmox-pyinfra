"""The command line's paths that the other end-to-end tests do not take: validation, scaffolding, show/import,
stored plans, power commands, exec through the node and destroy by host name (``pytest --end-to-end``; developers
only). Each container has its own ID (9101 ...), like the others.

Creating and booting a CT is what makes these tests slow, and without KVM (``--software``) much slower. There, a
test only makes a CT when it needs one (the tampered diff file gets none), tests that can share a CT do (show/import,
the password and exec of a stopped CT; the stored and the stale plan; the power commands, exec and destroy by host
name), the CT with many options is not booted by its bootstrap, and the commands run with ``--snapshots off``
(tests/e2e/test_lab_snapshots.py covers the snapshots). With KVM, every test has its own CT and the snapshots are on
(the default).
"""

import os
from pathlib import Path

import pytest

from proxmox import cli, remote, schema
from proxmox.schema import Kind

# TLS is never verified in these tests (like curl -k), so urllib3 warns on every request
pytestmark = pytest.mark.filterwarnings("ignore::urllib3.exceptions.InsecureRequestWarning")

SNIPPET = Path(__file__).resolve().parents[1] / "ct" / "snippet.hcl"  # every option the schema knows
MEMORY = "\nmemory {\n  dedicated = 256\n}\n"
TAGS = '\ntags = ["e2e", "lab"]\n'
CHANGED_MEMORY = "\nmemory {\n  dedicated = 384\n}\n"
MINIMAL = Path(__file__).resolve().parents[1] / "ct" / "minimal.hcl"
WRONG_VALUE = {  # a value of the wrong kind, per option kind
    Kind.BOOL: '"maybe"',
    Kind.INT: '"many"',
    Kind.NUMBER: '"many"',
    Kind.TEXT: "[1, 2]",
    Kind.LIST: '"not a list"',
    Kind.MAP: '"not a map"',
}


# --- offline: validate, init (no node) ----------------------------------------------------------


def test_the_full_definition_validates_as_json(capsys):
    assert cli.main(["ct", "validate", str(SNIPPET), "--json"]) == 0

    assert "full" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("vmid        = 205", "vmid        = 5"),  # below the range of IDs
        ('hostname    = "full"', 'hostname    = "not a name!"'),
        ("start           = true", 'start           = "yes please"'),
        ('tags        = ["web", "prod"]', "tags        = [1]"),
        ("cores = 2", "cores = 0"),
        ("dedicated = 1024", 'dedicated = "a lot"'),
        ('console_mode  = "tty"', 'console_mode  = "vt"'),
        ('timezone      = "Europe/Berlin"', "timezone      = 3"),
        ('ostype        = "debian"', 'ostype        = "plan9"'),
    ],
)
def test_a_bad_value_is_rejected(tmp_path, capsys, old, new):
    text = SNIPPET.read_text(encoding="utf-8")
    assert old in text, old
    path = tmp_path / "bad.hcl"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")

    assert cli.main(["ct", "validate", str(path)]) == 1
    assert "error" in capsys.readouterr().err.lower()


def test_an_unknown_option_is_rejected(tmp_path, capsys):
    path = tmp_path / "unknown.hcl"
    path.write_text(SNIPPET.read_text(encoding="utf-8") + "\nbogus_option = 1\n", encoding="utf-8")

    assert cli.main(["ct", "validate", str(path)]) == 1
    assert "bogus_option" in capsys.readouterr().err


@pytest.mark.parametrize(
    "name",
    [o.name for o in schema.TOP_LEVEL if o.kind in WRONG_VALUE and f"\n{o.name} " not in MINIMAL.read_text("utf-8")],
)
def test_an_option_of_the_wrong_kind_is_rejected(tmp_path, capsys, name):
    kind = next(o.kind for o in schema.TOP_LEVEL if o.name == name)
    path = tmp_path / "wrong.hcl"
    path.write_text(MINIMAL.read_text(encoding="utf-8") + f"\n{name} = {WRONG_VALUE[kind]}\n", encoding="utf-8")

    assert cli.main(["ct", "validate", str(path)]) == 1
    assert name in capsys.readouterr().err


def test_init_writes_a_definition_that_validates_and_never_overwrites(tmp_path):
    assert cli.main(["ct", "init", "-n", "lab-web", str(tmp_path)]) == 0
    assert cli.main(["ct", "validate", str(tmp_path / "lab-web.hcl")]) == 0
    assert cli.main(["ct", "init", "-n", "lab-web", str(tmp_path)]) == 1  # the file exists
    assert cli.main(["vm", "init", "-n", "lab-vm", str(tmp_path)]) == 0
    assert cli.main(["vm", "validate", str(tmp_path / "lab-vm.hcl")]) == 0
    assert cli.main(["vm", "init", "-n", "lab-vm", str(tmp_path)]) == 1  # the file exists


# --- the lab: show, import, plans, power, exec, destroy ----------------------------------------


@pytest.fixture
def snapshots(software):
    """The --snapshots option of the commands that change a CT: off without KVM (two tasks less per change)."""
    return ("--snapshots", "off") if software else ()


THIRD_MEMORY = "\nmemory {\n  dedicated = 448\n}\n"
PASSWORD_ENV = '\npassword_env = "E2E_CT_PASSWORD"\n'
SECRET = "not-in-the-output-of-the-tests"
KVM_ONLY = "without KVM it shares a CT with others: test_{}"
SOFTWARE_ONLY = "with KVM each part has its own CT and test"


def test_a_container_is_shown_imported_and_compared_with_its_own_definition(
    cts, lab_api, capsys, tmp_path, snapshots, software
):
    if software:
        pytest.skip(KVM_ONLY.format("show_import_password_and_a_stopped_exec_share_one_ct"))
    status, _ = cts.create(9101, MEMORY + TAGS, *snapshots)
    assert status == 0
    _show_and_import(9101, lab_api, capsys, tmp_path)


def test_a_password_from_the_environment_is_used_and_never_shown(cts, capsys, monkeypatch, snapshots, software):
    if software:
        pytest.skip(KVM_ONLY.format("show_import_password_and_a_stopped_exec_share_one_ct"))
    monkeypatch.setenv("E2E_CT_PASSWORD", SECRET)
    status, config = cts.create(9108, PASSWORD_ENV, *snapshots)
    assert status == 0
    _password_is_never_shown(config, capsys)


def test_exec_is_refused_for_a_stopped_ct(cts, lab_ssh_env, capsys, snapshots, software):
    if software:
        pytest.skip(KVM_ONLY.format("show_import_password_and_a_stopped_exec_share_one_ct"))
    status, _ = cts.create(9109, MEMORY, *snapshots)
    assert status == 0
    _exec_is_refused_while_stopped(9109, capsys)


def test_show_import_password_and_a_stopped_exec_share_one_ct(
    cts, lab_api, lab_ssh_env, capsys, tmp_path, monkeypatch, snapshots, software
):
    if not software:
        pytest.skip(SOFTWARE_ONLY)
    monkeypatch.setenv("E2E_CT_PASSWORD", SECRET)
    status, config = cts.create(9101, MEMORY + TAGS + PASSWORD_ENV, *snapshots)
    assert status == 0
    _password_is_never_shown(config, capsys)
    _exec_is_refused_while_stopped(9101, capsys)
    _show_and_import(9101, lab_api, capsys, tmp_path)


def _show_and_import(vmid, lab_api, capsys, tmp_path):
    ct, name = str(vmid), f"e2e-ct-{vmid}"
    capsys.readouterr()
    assert cli.main(["ct", "show", ct]) == 0
    shown = capsys.readouterr().out
    assert "memory" in shown and "vmid" in shown
    lab_api.wait_until_listed_as(name)  # the cluster list shows the default name for a while
    assert cli.main(["ct", "show", name, "-u", "-d"]) == 0  # by host name, unique and with defaults
    assert capsys.readouterr().out

    imported = tmp_path / "imported.hcl"
    assert cli.main(["ct", "import", ct, "-o", str(imported)]) == 0
    assert cli.main(["ct", "import", ct, "-o", str(imported)]) == 1  # never overwrites
    assert cli.main(["ct", "validate", str(imported)]) == 0
    assert cli.main(["ct", "plan", str(imported), "--yes"]) == 0  # the definition the CT already has
    assert cli.main(["ct", "list"]) == 0
    assert ct in capsys.readouterr().out


def _password_is_never_shown(config, capsys):
    capsys.readouterr()
    assert cli.main(["ct", "plan", str(config), "--yes"]) == 0
    out_err = capsys.readouterr()

    assert SECRET not in out_err.out + out_err.err
    assert "no changes needed" in out_err.out


def _exec_is_refused_while_stopped(vmid, capsys):
    capsys.readouterr()
    assert cli.main(["ct", "exec", str(vmid), "--via", "pct", "--", "true"]) == 1
    assert f"start it with `proxmox ct start {vmid}`" in capsys.readouterr().err


def test_a_stored_plan_is_printed_again_and_compared_with_the_node(cts, capsys, snapshots, software):
    if software:
        pytest.skip(KVM_ONLY.format("the_stored_and_the_stale_plan_share_one_ct"))
    status, _ = cts.create(9102, MEMORY, *snapshots)
    assert status == 0
    _stored_plan(cts, capsys, 9102, snapshots)


def test_a_plan_of_a_node_that_changed_is_refused_until_it_is_planned_again(cts, lab_api, capsys, snapshots, software):
    if software:
        pytest.skip(KVM_ONLY.format("the_stored_and_the_stale_plan_share_one_ct"))
    status, _ = cts.create(9106, MEMORY, *snapshots)
    assert status == 0
    _stale_plan(cts, lab_api, capsys, 9106, CHANGED_MEMORY, "384", snapshots)


def test_the_stored_and_the_stale_plan_share_one_ct(cts, lab_api, capsys, snapshots, software):
    if not software:
        pytest.skip(SOFTWARE_ONLY)
    status, _ = cts.create(9102, MEMORY, *snapshots)
    assert status == 0
    _stored_plan(cts, capsys, 9102, snapshots)  # leaves it at 384
    _stale_plan(cts, lab_api, capsys, 9102, THIRD_MEMORY, "448", snapshots)


def _stored_plan(cts, capsys, vmid, snapshots):
    """The CT has MEMORY: a stored plan to CHANGED_MEMORY, printed, compared with the node, then applied."""
    changed = cts.file(vmid, CHANGED_MEMORY)
    diff = cts.directory / f"change{vmid}.bin"
    assert cli.main(["ct", "plan", str(changed), "--yes", "--output", str(diff)]) == 0
    capsys.readouterr()

    assert cli.main(["ct", "diff", str(diff)]) == 0
    assert "memory" in capsys.readouterr().out
    assert cli.main(["ct", "diff", str(diff), "--live"]) == 0  # merged with the node: nothing is applied
    assert "nothing is applied" in capsys.readouterr().err
    assert cli.main(["ct", "apply", str(changed), "--plan", "--yes", *snapshots]) == 0  # plan and apply at once
    assert cli.main(["ct", "diff", str(diff), "--live"]) == 0  # now the change is in place
    assert "already in place" in capsys.readouterr().err


def _stale_plan(cts, lab_api, capsys, vmid, memory, expected, snapshots):
    """A stored plan to ``memory``, then the node changes: refused, then applied with --replan."""
    changed = cts.file(vmid, memory)
    diff = cts.directory / f"stale{vmid}.bin"
    assert cli.main(["ct", "plan", str(changed), "--yes", "--output", str(diff)]) == 0
    lab_api.set_config(vmid, memory=512)  # the node changes after the plan was made
    capsys.readouterr()

    assert cli.main(["ct", "apply", str(diff), "--yes", *snapshots]) == 1  # like git push: refused
    assert cli.main(["ct", "apply", str(diff), "--yes", "--replan", *snapshots]) == 0  # planned again, then applied
    assert str(lab_api.config(vmid)["memory"]) == expected


def test_a_tampered_diff_file_is_refused(cts, capsys, software, snapshots):
    # the signature is checked when the file is read, before the node is asked anything: without KVM the plan to
    # create a CT that does not exist is enough, and nothing is created
    if not software:
        status, _ = cts.create(9107, MEMORY)
        assert status == 0
    planned = cts.file(9107, MEMORY if software else CHANGED_MEMORY)
    diff = cts.directory / "tampered9107.bin"
    assert cli.main(["ct", "plan", str(planned), "--yes", "--output", str(diff)]) == 0
    data = bytearray(diff.read_bytes())
    data[-1] ^= 0x01  # one bit of the signed plan
    diff.write_bytes(bytes(data))
    capsys.readouterr()

    assert cli.main(["ct", "apply", str(diff), "--yes", *snapshots]) == 1
    assert "diff file" in capsys.readouterr().err  # damaged or not signed: named as such


# The power commands, exec in a running CT and destroy by host name: with KVM each on its own CT, without KVM all
# on one (each CT and each boot takes minutes there).


def test_the_power_commands_follow_the_state_of_the_ct(cts, capsys, software):
    if software:
        pytest.skip("without KVM: test_power_exec_and_destroy_by_host_name_share_one_ct")
    status, _ = cts.create(9103, MEMORY)
    assert status == 0
    _power_commands(9103, capsys)


def test_exec_runs_a_command_in_a_running_ct_through_the_node(cts, lab_ssh_env, monkeypatch, software):
    if software:
        pytest.skip("without KVM: test_power_exec_and_destroy_by_host_name_share_one_ct")
    status, _ = cts.create(9104, MEMORY)
    assert status == 0
    _exec_in_the_running_ct(9104, monkeypatch)


def test_destroy_by_host_name_removes_the_ct_once(cts, lab_api, capsys, software):
    if software:
        pytest.skip("without KVM: test_power_exec_and_destroy_by_host_name_share_one_ct")
    status, _ = cts.create(9105, MEMORY)
    assert status == 0
    _destroy_by_host_name(9105, lab_api, capsys)


def test_power_exec_and_destroy_by_host_name_share_one_ct(cts, lab_api, lab_ssh_env, capsys, monkeypatch, software):
    if not software:
        pytest.skip("with KVM each has its own CT (the three tests above)")
    status, _ = cts.create(9103, MEMORY, "--snapshots", "off")
    assert status == 0
    _exec_in_the_running_ct(9103, monkeypatch, "--snapshots", "off")
    # emulated, the CT's systemd takes minutes to boot, and a clean shutdown (also the one of a restart) during the
    # boot does not end within Proxmox's 60 s: wait until it has booted, and give the shutdowns more time
    _power_commands(
        9103, capsys, "--snapshots", "off", until_booted=lambda: _wait_until_booted(9103), clean=("--timeout", "300")
    )  # the first start finds it running: nothing to do
    _destroy_by_host_name(9103, lab_api, capsys)


def _power_commands(vmid, capsys, *options, until_booted=lambda: None, clean=()):
    """start, start again, restart, shutdown, stop again; ``until_booted`` after each boot, ``clean`` for the clean
    shutdowns (restart, shutdown)."""
    ct = str(vmid)
    assert cli.main(["ct", "start", ct, "--yes", *options]) == 0
    until_booted()
    assert cli.main(["ct", "start", ct, "--yes", *options]) == 0  # already running: nothing to do
    assert cli.main(["ct", "restart", ct, "--yes", *options, *clean]) == 0
    until_booted()
    assert cli.main(["ct", "shutdown", ct, "--yes", *options, *clean]) == 0
    assert cli.main(["ct", "stop", ct, "--yes", *options]) == 0  # already stopped
    assert ct in capsys.readouterr().err


def _wait_until_booted(vmid):
    """Until the CT's systemd has finished booting (``degraded`` is common in a CT and fine: true), at most 10 min."""
    wait = "timeout 600 systemctl is-system-running --wait; true"
    assert cli.main(["ct", "exec", str(vmid), "--via", "pct", "--", "sh", "-c", wait]) == 0


def _exec_in_the_running_ct(vmid, monkeypatch, *options):
    assert cli.main(["ct", "start", str(vmid), "--yes", *options]) == 0
    _use_the_lab_host_key(monkeypatch)
    assert cli.main(["ct", "exec", str(vmid), "--via", "pct", "--", "true"]) == 0  # the command's exit status


def _destroy_by_host_name(vmid, lab_api, capsys):
    name = f"e2e-ct-{vmid}"
    lab_api.wait_until_listed_as(name)  # the cluster list shows the default name for a while
    assert cli.main(["ct", "destroy", "--hostname", name, "--force"]) == 0
    capsys.readouterr()
    assert cli.main(["ct", "destroy", "--hostname", name, "--force"]) == 0  # nothing left: not an error
    assert "nothing to destroy" in capsys.readouterr().err


def _use_the_lab_host_key(monkeypatch):
    """ssh finds known_hosts through the password database, not $HOME: point it at the test's copy of the lab's keys."""
    known_hosts = Path(os.environ["HOME"]) / ".ssh" / "known_hosts"
    original = remote.build_ssh_argv

    def with_known_hosts(*args, **options):
        argv = original(*args, **options)
        return [argv[0], "-o", f"UserKnownHostsFile={known_hosts}", *argv[1:]]

    monkeypatch.setattr(remote, "build_ssh_argv", with_known_hosts)


# --- a CT with many options of the schema that this lab can hold: applied, read back, reset ---------------

BIG_CT = """hostname    = "e2e-ct-9110"
vmid        = 9110
ostemplate  = "{template}"
password    = "change-me-9110"
tags        = ["e2e", "lab"]
description = <<-EOT
  Uses many options of the schema, on the lab.
EOT

ostype        = "ubuntu"
architecture  = "amd64"
unprivileged  = true
start_on_boot = true
protection    = false
console       = true
console_mode  = "tty"
tty           = 2
timezone      = "Europe/Berlin"

features {{
  nesting = true
}}

cpu {{
  cores = 1
  units = 1024
}}

memory {{
  dedicated = 1024
  swap      = 128
}}

startup {{
  order = 2
  up    = 5
  down  = 5
}}

rootfs {{
  storage = "{storage}"
  size    = "1G"
  acl     = true
  quota   = false
}}

mount_point "/srv" {{
  storage       = "{storage}"
  size          = "1G"
  backup        = true
  mount_options = ["nosuid"]
}}

device "/dev/fuse" {{
  mode = "0660"
  uid  = 100
  gid  = 100
}}

dns {{
  domain  = ["example.local"]
  servers = ["192.0.2.53"]
}}

network "net0" {{
  name       = "eth0"
  bridge     = "vmbr0"
  firewall   = true
  mtu        = 1500
  ip         = "192.0.2.10/24"
  gateway    = "192.0.2.1"
  vlan_tag   = 100
  rate_limit = 12.5
}}

firewall {{
  enable     = true
  policy_in  = "DROP"
  policy_out = "ACCEPT"

  alias "lan" {{
    cidr    = "192.0.2.0/24"
    comment = "LAN"
  }}

  ipset "trusted" {{
    comment = "trusted hosts"

    entry {{
      cidr = "192.0.2.1"
    }}
  }}

  rule {{
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "22"
    comment = "ssh"
  }}
}}

lxc {{
  cgroup2 {{
    devices_allow = ["c 10:200 rwm"]
  }}
}}

bootstrap {{
  timeout   = 300
  variables = {{ GREETING = "not booted" }}
  chroot    = ["true"]{boot}
}}
"""

SMALL_CT = """hostname   = "e2e-ct-9110"
vmid       = 9110
ostemplate = "{template}"

rootfs {{
  storage = "{storage}"
  size    = "1G"
}}
"""


def test_a_container_with_many_options_is_applied_read_back_and_reset(
    cts, lab_api, lab_ssh_env, capsys, snapshots, software
):
    big = cts.directory / "big9110.hcl"
    boot = "" if software else '\n  boot      = ["true"]'  # without KVM: test_lab_snapshots boots in bootstrap
    big.write_text(BIG_CT.format(template=cts.template, storage=cts.storage, boot=boot), encoding="utf-8")
    diff = cts.directory / "big9110.bin"
    cts.created.append(9110)
    assert cli.main(["ct", "plan", str(big), "--yes", "--output", str(diff)]) == 0
    assert cli.main(["ct", "apply", str(diff), "--yes", *snapshots]) == 0
    assert lab_api.config(9110)["memory"] == 1024

    imported = cts.directory / "imported9110.hcl"  # the CT as it is now, written by the tool, planned again
    assert cli.main(["ct", "import", "9110", "-u", "-d", "-o", str(imported)]) == 0
    assert cli.main(["ct", "validate", str(imported)]) == 0
    assert cli.main(["ct", "plan", str(imported), "--yes"]) == 0

    small = cts.directory / "small9110.hcl"  # what the file leaves out goes back to the defaults
    small.write_text(SMALL_CT.format(template=cts.template, storage=cts.storage), encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["ct", "apply", str(small), "--plan", "--yes", *snapshots]) == 0
    config = lab_api.config(9110)
    assert config["memory"] == 512 and "net0" not in config  # the LXC default
