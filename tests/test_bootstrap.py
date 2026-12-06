import pytest
from fake_pve import FakeApi, alma_responses, forbidden
from proxmoxer import ResourceException

from proxmox.apply import ApplyError
from proxmox.bootstrap import (
    ENTER_TIMEOUT,
    InternetCheck,
    bootstrap_ct,
    internet_check,
    mounted_root,
    nspawn_command,
    pct_exec_command,
)
from proxmox.config import ConfigError
from proxmox.ct_state import Guest

CT = "nodes/pve/lxc/100"
MOUNT_OUTPUT = "mounted CT 100 in '/var/lib/lxc/100/rootfs'\n"


def guest(status="stopped"):
    return Guest(vmid=100, name="alma", node="pve", kind="lxc", status=status)


class Events:
    """One log of everything the API and the node's shell are asked to do, in order."""

    def __init__(self) -> None:
        self.log: list[str] = []


class Shell:
    """Stands in for NodeShell: answers by command prefix, records the commands."""

    def __init__(self, events: Events, answers=None, enter_after: int = 0) -> None:
        self.events = events
        self.answers = answers or {}
        self.enter_failures = enter_after  # `pct exec ... true` fails this many times first
        self.commands: list[list[str]] = []

    def run(self, command):
        self.commands.append(command)
        text = " ".join(command[:3])
        self.events.log.append(f"shell: {' '.join(command[:2])}")
        if command[:2] == ["pct", "mount"]:
            return self.answers.get("mount", (MOUNT_OUTPUT, "", 0))
        if command[:2] == ["pct", "unmount"]:
            return self.answers.get("unmount", ("", "", 0))
        if command[0] == "systemd-nspawn":
            return self.answers.get(command[-1], self.answers.get("nspawn", ("out\n", "", 0)))
        if command[:2] == ["pct", "exec"] and command[-1] == "true":
            if self.enter_failures > 0:
                self.enter_failures -= 1
                return "", "container 100 not running\n", 255
            return "", "", 0
        if command[:2] == ["pct", "exec"]:
            return self.answers.get(command[-1], self.answers.get("exec", ("done\n", "", 0)))
        raise AssertionError(f"unexpected command {text}")


def node(events, *, status="stopped", unprivileged=1):
    responses = alma_responses()
    responses["cluster/resources"][0]["status"] = status
    responses[f"{CT}/config"] = {"unprivileged": unprivileged, "hostname": "alma"}
    responses[f"POST {CT}/status/start"] = None
    responses[f"POST {CT}/status/shutdown"] = None
    responses[f"{CT}/status/current"] = {"status": "stopped"}

    def written(method, path, params):
        events.log.append(f"api: {method} {path.removeprefix(CT + '/')}")
        if path.endswith("/status/shutdown"):
            responses["cluster/resources"][0]["status"] = "stopped"
        if path.endswith("/status/start"):
            responses["cluster/resources"][0]["status"] = "running"

    return responses, FakeApi(responses, on_write=written)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def run(block, *, shell=None, status="stopped", unprivileged=1, enter_after=0, answers=None, clock=None):
    events = Events()
    responses, api = node(events, status=status, unprivileged=unprivileged)
    shell = shell or Shell(events, answers, enter_after)
    clock = clock or Clock()
    messages: list[str] = []
    bootstrap_ct(
        api, shell, guest(status), block, progress=messages.append,
        sleep=clock.sleep, monotonic=clock.monotonic,
    )
    return events, shell, messages, api


# --- the pieces ---------------------------------------------------------------------------


def test_nspawn_runs_the_script_not_booted():
    command = nspawn_command("/mnt/ct", "echo hi", unprivileged=False)
    assert command == [
        "systemd-nspawn", "--quiet", "--register=no", "--pipe", "-D", "/mnt/ct",
        "/bin/sh", "-e", "-c", "echo hi",
    ]
    assert "-b" not in command and "--boot" not in command


def test_nspawn_for_an_unprivileged_ct_uses_its_id_range_and_changes_no_owner():
    command = nspawn_command("/mnt/ct", "true", unprivileged=True)
    assert "--private-users=100000:65536" in command
    assert "--private-users-ownership=off" in command
    assert command[-4:] == ["/bin/sh", "-e", "-c", "true"]


def test_pct_exec_command():
    assert pct_exec_command(100, "a; b") == ["pct", "exec", "100", "--", "/bin/sh", "-e", "-c", "a; b"]


def test_the_mount_point_is_read_from_the_output_or_guessed():
    assert mounted_root("mounted CT 7 in '/mnt/x y/rootfs'", 7) == "/mnt/x y/rootfs"
    assert mounted_root("", 7) == "/var/lib/lxc/7/rootfs"


# --- the flow -----------------------------------------------------------------------------


def test_initial_scripts_run_in_the_mounted_rootfs_then_the_ct_starts_then_booted_scripts_run():
    events, shell, messages, api = run(
        {"initial": ["echo one", "echo two"], "booted": ["systemctl enable x"]}
    )

    assert events.log == [
        "shell: pct mount",
        "shell: systemd-nspawn --quiet",
        "shell: systemd-nspawn --quiet",
        "shell: pct unmount",
        "api: POST status/start",
        "shell: pct exec",  # getting in
        "shell: pct exec",  # the script
    ]
    nspawns = [c for c in shell.commands if c[0] == "systemd-nspawn"]
    assert [c[-1] for c in nspawns] == ["echo one", "echo two"]
    assert all("/var/lib/lxc/100/rootfs" in c and "--private-users=100000:65536" in c for c in nspawns)
    assert shell.commands[-1] == pct_exec_command(100, "systemctl enable x")
    assert "Bootstrapping CT 100 - alma ..." in messages


def test_a_privileged_ct_gets_no_user_namespace():
    _, shell, _, _ = run({"initial": ["true"]}, unprivileged=0)
    (nspawn,) = [c for c in shell.commands if c[0] == "systemd-nspawn"]
    assert not any(arg.startswith("--private-users") for arg in nspawn)


def test_a_running_ct_is_shut_down_before_its_initial_scripts():
    events, _, messages, _ = run({"initial": ["true"]}, status="running")

    assert events.log[:3] == ["api: POST status/shutdown", "shell: pct mount", "shell: systemd-nspawn --quiet"]
    assert any("stopping it for the bootstrap (initial) scripts" in m for m in messages)


def test_without_initial_scripts_nothing_is_mounted_or_stopped():
    events, shell, _, _ = run({"booted": ["true"]}, status="running")
    assert not any(c[0] == "systemd-nspawn" or c[:2] == ["pct", "mount"] for c in shell.commands)
    assert not any("shutdown" in e for e in events.log)


def test_the_ct_is_started_even_without_scripts():
    events, shell, messages, _ = run({"initial": [], "booted": []})
    assert events.log == ["api: POST status/start"]
    assert shell.commands == []
    assert not any("Bootstrapping" in m for m in messages)


def test_a_running_ct_without_initial_scripts_is_left_running():
    events, _, messages, _ = run({}, status="running")
    assert events.log == []
    assert "CT 100 - alma is already running." in messages


def test_pct_exec_is_retried_until_it_gets_in_without_looking_at_the_network():
    events, shell, messages, api = run({"booted": ["true"]}, enter_after=3)

    assert [c for c in shell.commands if c[-1] == "true"] == [pct_exec_command(100, "true")] * 5
    assert messages.index("Bootstrapping CT 100 - alma ...") > messages.index("CT 100 - alma is running.")
    requested = [path for _, path, _ in api.requests]
    assert not any("interfaces" in path for path in requested)  # no address or internet check


def test_pct_exec_that_never_gets_in_is_an_error():
    clock = Clock()
    with pytest.raises(ApplyError, match=r"pct exec cannot get into CT 100 after 120 seconds: container 100 not running"):
        run({"booted": ["true"]}, enter_after=10**6, clock=clock)
    assert clock.now >= ENTER_TIMEOUT


def test_a_failing_enter_without_a_message():
    class Silent(Shell):
        def run(self, command):
            if command[:2] == ["pct", "exec"]:
                return "", "", 1
            return super().run(command)

    events = Events()
    _, api = node(events)
    with pytest.raises(ApplyError, match="exit status 1"):
        bootstrap_ct(api, Silent(events), guest(), {"booted": ["x"]}, progress=print,
                     enter_timeout=0, sleep=lambda s: None)


def test_a_failing_initial_script_stops_everything_but_still_unmounts():
    with pytest.raises(ApplyError, match="bootstrap initial script 2 failed with exit status 3"):
        events = Events()
        _, api = node(events)
        shell = Shell(events, {"bad": ("", "boom\n", 3)})
        bootstrap_ct(api, shell, guest(), {"initial": ["good", "bad", "never"], "booted": ["x"]}, progress=print)
    assert events.log[-1] == "shell: pct unmount"
    assert not any(c[-1] == "never" for c in shell.commands)
    assert "api: POST status/start" not in events.log


def test_a_failing_booted_script_is_an_error():
    with pytest.raises(ApplyError, match="bootstrap booted script 2 failed with exit status 1"):
        events = Events()
        _, api = node(events)
        shell = Shell(events, {"bad": ("", "", 1)})
        bootstrap_ct(api, shell, guest(), {"booted": ["good", "bad", "never"]}, progress=print)
    assert not any(c[-1] == "never" for c in shell.commands)


def test_the_output_of_the_scripts_is_shown(capsys):
    run({"initial": ["a"], "booted": ["b"]}, answers={"nspawn": ("from nspawn\n", "err line\n", 0), "exec": ("from exec\n", "", 0)})
    out = capsys.readouterr().out
    assert "  | from nspawn" in out and "  | err line" in out and "  | from exec" in out


def test_a_failed_mount_is_an_error_and_nothing_is_unmounted():
    events = Events()
    _, api = node(events)
    shell = Shell(events, {"mount": ("", "CT is locked\n", 1)})
    with pytest.raises(ApplyError, match="pct mount 100 failed: CT is locked"):
        bootstrap_ct(api, shell, guest(), {"initial": ["a"]}, progress=print)
    assert "shell: pct unmount" not in events.log


def test_a_failed_unmount_is_only_a_warning():
    events = Events()
    _, api = node(events)
    shell = Shell(events, {"unmount": ("", "busy\n", 1)})
    messages: list[str] = []
    bootstrap_ct(api, shell, guest(), {"initial": ["a"]}, progress=messages.append)
    assert "warning: pct unmount 100 failed: busy" in messages
    assert "api: POST status/start" in events.log


def test_an_unreadable_config_is_an_error():
    events = Events()
    responses, api = node(events)
    responses[f"{CT}/config"] = forbidden()
    with pytest.raises(ApplyError, match="cannot read the config of CT 100"):
        bootstrap_ct(api, Shell(events), guest(), {"initial": ["a"]}, progress=print)


def test_a_ct_that_vanished_is_an_error():
    events = Events()
    responses, api = node(events, status="running")
    responses["cluster/resources"] = []
    with pytest.raises(ApplyError, match="CT 100 no longer exists"):
        bootstrap_ct(api, Shell(events), guest("running"), {"initial": ["a"]}, progress=print)


def test_bootstrap_needs_the_ssh_login_to_the_node():
    events = Events()
    _, api = node(events)
    with pytest.raises(ConfigError, match="set PROXMOX_SSH_PUBKEY"):
        bootstrap_ct(api, None, guest(), {"booted": ["a"]}, progress=print)
    assert api.requests == []


# --- the internet check -------------------------------------------------------------------


class PingShell(Shell):
    """A Shell whose `ping` (run as `timeout 30 pct exec ... ping ...`) fails `failures` times first."""

    def __init__(self, events, failures=0):
        super().__init__(events)
        self.ping_failures = failures
        self.pings = 0

    def run(self, command):
        if command[0] != "timeout":
            return super().run(command)
        self.commands.append(command)
        self.events.log.append("shell: ping")
        self.pings += 1
        if self.ping_failures > 0:
            self.ping_failures -= 1
            return "", "ping: connect: Network is unreachable\n", 2
        return "", "", 0


def run_with_internet(internet, *, failures=0, confirm=None, block=None):
    events = Events()
    _, api = node(events)
    shell = PingShell(events, failures)
    clock = Clock()
    messages: list[str] = []
    asked: list[str] = []

    def confirm_offline(problem):
        asked.append(problem)
        return confirm

    try:
        bootstrap_ct(
            api, shell, guest(), block or {"booted": ["echo hi"]}, progress=messages.append,
            internet=internet, confirm_offline=confirm_offline if confirm is not None else None,
            sleep=clock.sleep, monotonic=clock.monotonic,
        )
    finally:
        run_with_internet.last = (events, shell, clock, messages, asked)
    return run_with_internet.last


def test_the_settings_default_to_no_check():
    assert internet_check({}) == InternetCheck(check=False, host="google.com", timeout=300)
    assert internet_check({"internet": {}}) == InternetCheck(False, "google.com", 300)


def test_the_settings_come_from_the_block_and_the_command_line_wins():
    block = {"internet": {"check": True, "host": "a.example", "timeout": 9}}
    assert internet_check(block) == InternetCheck(True, "a.example", 9)
    assert internet_check(block, check=False, host="b.example") == InternetCheck(False, "b.example", 9)
    assert internet_check({}, check=True) == InternetCheck(True, "google.com", 300)


@pytest.mark.parametrize(
    ("internet", "message"),
    [
        ({"check": "yes"}, "check must be true or false"),
        ({"host": "-f"}, "host must be a host name or address"),
        ({"host": 3}, "host must be a host name or address"),
        ({"timeout": -1}, "timeout must be a number of seconds"),
        ({"timeout": True}, "timeout must be a number of seconds"),
        ({"timeout": "5"}, "timeout must be a number of seconds"),
    ],
)
def test_settings_from_an_edited_plan_are_checked_again(internet, message):
    with pytest.raises(ConfigError, match=message):
        internet_check({"internet": internet})


def test_without_a_check_nothing_is_pinged():
    _, shell, _, _, _ = run_with_internet(None)
    assert not any(c[0] == "timeout" for c in shell.commands)
    _, shell, _, _, _ = run_with_internet(InternetCheck(check=False))
    assert not any(c[0] == "timeout" for c in shell.commands)


def test_the_ct_has_to_ping_before_the_booted_scripts_run():
    events, shell, _, messages, _ = run_with_internet(InternetCheck(True, "example.org", 60))

    assert events.log[-3:] == ["shell: pct exec", "shell: ping", "shell: pct exec"]
    ping = next(c for c in shell.commands if c[0] == "timeout")
    assert ping[-4:] == ["ping", "-c", "3", "example.org"]
    assert shell.commands[-1] == pct_exec_command(100, "echo hi")
    assert "CT 100 - alma can reach example.org" in messages


def test_the_ping_is_repeated_until_it_works():
    _, shell, clock, messages, asked = run_with_internet(InternetCheck(True, "example.org", 60), failures=3)

    assert shell.pings == 4
    assert clock.sleeps == [2.0, 2.0, 2.0]
    assert asked == []
    reasons = [m for m in messages if m.startswith("Waiting for internet access")]
    assert len(reasons) == 1  # the same reason is only said once
    assert "ping example.org failed (ping: connect: Network is unreachable)" in reasons[0]
    assert shell.commands[-1][-1] == "echo hi"


def test_a_timeout_without_a_way_to_ask_is_an_error_and_no_script_runs():
    with pytest.raises(ApplyError, match=r"CT 100 - alma has no internet access after 5 seconds: .*did not run"):
        run_with_internet(InternetCheck(True, "example.org", 5), failures=10**6)
    _, shell, clock, _, _ = run_with_internet.last
    assert clock.now == 5  # the last wait is cut short by the deadline
    assert not any(c[-1] == "echo hi" for c in shell.commands)


def test_a_timeout_of_zero_looks_once():
    with pytest.raises(ApplyError, match="after 0 seconds"):
        run_with_internet(InternetCheck(True, "example.org", 0), failures=10**6)
    _, shell, clock, _, _ = run_with_internet.last
    assert shell.pings == 1 and clock.sleeps == []


def test_the_user_can_run_the_scripts_without_internet():
    _, shell, _, messages, asked = run_with_internet(InternetCheck(True, "example.org", 0), failures=10**6, confirm=True)

    assert len(asked) == 1 and "no internet access yet: ping example.org failed" in asked[0]
    assert "warning: running the booted scripts without internet access" in messages
    assert shell.commands[-1][-1] == "echo hi"


def test_the_user_can_say_no():
    with pytest.raises(ApplyError, match="the booted scripts did not run"):
        run_with_internet(InternetCheck(True, "example.org", 0), failures=10**6, confirm=False)
    _, shell, _, _, asked = run_with_internet.last
    assert len(asked) == 1
    assert not any(c[-1] == "echo hi" for c in shell.commands)


def test_no_booted_scripts_means_no_check():
    _, shell, _, _, _ = run_with_internet(InternetCheck(True, "example.org", 0), failures=10**6, block={"initial": ["a"]})
    assert shell.pings == 0
