import copy
import re
from pathlib import Path

import pytest

from fake_pve import FakeApi, alma_responses, alma_shell
from hcl_helpers import FULL_CT
from plan_samples import build
from proxmox import schema
from proxmox.ct import load_ct_config
from proxmox.ct_hcl import render_ct
from proxmox.ct_model import canonicalize, diff_config
from proxmox.ct_state import PveReader
from proxmox.plan_model import ACTION_NONE


def written(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "out.hcl"
    path.write_text(text, encoding="utf-8")
    return path


def file_state() -> dict:
    """What a CT with every option looks like on the node: the full sample, without what is only a file's."""
    canonical = canonicalize(load_ct_config_text())
    for key in (*schema.names(option for option in schema.TOP_LEVEL if option.tool), "bootstrap"):
        canonical.pop(key, None)
    for key in schema.names(option for option in schema.TOP_LEVEL if option.create_only):
        canonical.pop(key, None)
    return canonical


def load_ct_config_text() -> dict:
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "full.hcl"
        path.write_text(FULL_CT, encoding="utf-8")
        return load_ct_config(path)


@pytest.mark.parametrize("unique", [False, True])
@pytest.mark.parametrize("with_defaults", [False, True])
def test_every_option_survives_the_trip_to_hcl_and_back(tmp_path, unique, with_defaults):
    state = file_state()
    rendered = render_ct(state, vmid=105, unique=unique, with_defaults=with_defaults)
    assert rendered.skipped == []
    reloaded = canonicalize(load_ct_config(written(tmp_path, rendered.text)))
    assert reloaded.pop("vmid") == 105
    expected = copy.deepcopy(state)
    if unique:  # what makes the CT unique is not written
        for network in expected["networks"].values():
            network.pop("mac_address", None)
    # the same, in both directions: what is in one is in the other (defaults need not be written)
    assert diff_config(reloaded, expected, existing=True) == []
    assert diff_config(expected, reloaded, existing=True) == []
    assert set(reloaded) <= set(expected) | set(canonicalize({"memory": [{}]}))
    macs = {label for label, network in reloaded["networks"].items() if "mac_address" in network}
    assert macs == (set() if unique else {label for label, n in state["networks"].items() if "mac_address" in n})
    assert ("tags" in reloaded and "console" in reloaded) is with_defaults or not with_defaults


def test_the_generated_file_is_the_same_text_every_time(tmp_path):
    state = file_state()
    assert render_ct(state).text == render_ct(copy.deepcopy(state)).text


def test_defaults_and_generated_values_are_left_out():
    state = {
        "hostname": "a",
        "unprivileged": False,
        "console": True,
        "tags": [],
        "description": "",
        "memory": {"dedicated": 512, "swap": 512},
        "rootfs": {"volume": "ct:vm-1-disk-0", "storage": "ct", "size": "8G"},
        "networks": {"net0": {"name": "eth0", "bridge": "vmbr0", "type": "veth", "mac_address": "AA:BB:CC:00:00:01"}},
    }
    text = render_ct(state).text
    assert "unprivileged" not in text and "console" not in text and "tags" not in text and "memory" not in text
    assert "veth" not in text
    assert re.search(r'volume\s+= "ct:vm-1-disk-0"', text) and re.search(r'size\s+= "8G"', text)
    assert "storage" not in text and "AA:BB:CC:00:00:01" in text


def test_unique_leaves_out_mac_addresses_and_the_existing_volume():
    state = {
        "hostname": "a",
        "rootfs": {"volume": "ct:vm-1-disk-0", "storage": "ct", "size": "8G"},
        "mount_points": {"/m": {"volume": "ct:vm-1-disk-1", "storage": "ct", "size": "1G"}},
        "networks": {"net0": {"name": "eth0", "bridge": "vmbr0", "mac_address": "AA:BB:CC:00:00:01"}},
    }
    text = render_ct(state, unique=True).text
    assert "vm-1-disk" not in text and "AA:BB" not in text
    assert len(re.findall(r'storage\s+= "ct"', text)) == 2 and re.search(r'size\s+= "8G"', text)


def test_with_defaults_writes_every_default(tmp_path):
    text = render_ct({"hostname": "a", "networks": {"net0": {"name": "eth0", "bridge": "b"}}}, with_defaults=True).text
    config = load_ct_config(written(tmp_path, text))
    assert config["unprivileged"] is False and config["console"] is True and config["tags"] == []
    assert config["memory"] == [{"dedicated": 512, "swap": 512}]
    assert config["network"][0]["net0"]["type"] == "veth"
    assert "rootfs" not in config and "firewall" not in config  # nothing to add them to


def test_with_defaults_fills_blocks_and_items_that_exist():
    state = {
        "hostname": "a",
        "rootfs": {"storage": "ct", "size": "8G"},
        "mount_points": {"/m": {"storage": "ct", "size": "1G"}},
        "devices": {"/dev/x": {}},
        "firewall": {},
    }
    text = render_ct(state, with_defaults=True).text
    for pattern in (r"replicate\s+= true", r"backup\s+= false", r"deny_write\s+= false", r"macfilter\s+= true"):
        assert re.search(pattern, text), pattern


def test_a_volume_without_storage_keeps_its_volume():
    text = render_ct({"rootfs": {"volume": "/srv/root"}, "mount_points": {"/m": {"volume": "/srv/m"}}}).text
    assert 'volume = "/srv/root"' in text and 'mount_point "/m"' in text


def test_the_header_is_a_comment(tmp_path):
    rendered = render_ct({"hostname": "a"}, header=["Made by a test.", "", "Review it."])
    assert rendered.text.startswith("# Made by a test.\n#\n# Review it.\n\n")
    assert load_ct_config_for(tmp_path, rendered.text)["hostname"] == "a"


def load_ct_config_for(tmp_path: Path, text: str) -> dict:
    return load_ct_config(written(tmp_path, text))


def test_text_is_escaped(tmp_path):
    value = 'say "hi"\\ now\nnext\tline ${x}'
    text = render_ct({"hostname": "a", "description": value}).text
    assert load_ct_config_for(tmp_path, text)["description"] == value


def test_a_text_hcl_cannot_write_is_left_out_and_named(tmp_path):
    rendered = render_ct({"hostname": "a", "description": "x %{if} y", "tags": ["ok"]})
    assert rendered.skipped == ["description: the text contains '%{', which HCL2 cannot write literally"]
    assert "Left out (set it by hand" in rendered.text and "#   description:" in rendered.text
    config = load_ct_config_for(tmp_path, rendered.text)
    assert "description" not in config and config["tags"] == ["ok"]


def test_a_list_with_such_a_text_is_left_out():
    assert render_ct({"hostname": "a", "tags": ["a", "b%{"]}).skipped


def test_an_environment_with_such_a_value_loses_only_that_variable(tmp_path):
    rendered = render_ct({"hostname": "a", "environment": {"A": "1", "B": "%{x}"}})
    assert load_ct_config_for(tmp_path, rendered.text)["environment"] == {"A": "1"}
    assert len(rendered.skipped) == 1 and "environment.B" in rendered.skipped[0]


def test_an_environment_name_that_needs_quotes_is_quoted():
    assert '"B C" = "1"' in render_ct({"hostname": "a", "environment": {"B C": "1"}}).text


def test_an_option_this_tool_does_not_know_is_reported(tmp_path):
    rendered = render_ct({"hostname": "a", "features": {"nesting": True, "future_flag": True}})
    assert rendered.skipped == ["features.future_flag: not an option of this tool"]
    assert "nesting = true" in rendered.text


def test_empty_blocks_and_firewalls_are_not_written():
    text = render_ct({"hostname": "a", "features": {}, "firewall": {"options": {}, "rules": []}, "lxc": {}}).text
    assert "features" not in text and "firewall" not in text and "lxc" not in text


# --- a live CT: planning the written file finds nothing to change ------------------------------


@pytest.mark.parametrize("unique", [False, True])
@pytest.mark.parametrize("with_defaults", [False, True])
def test_the_live_ct_as_a_file_has_no_changes(tmp_path, unique, with_defaults):
    responses = alma_responses()
    reader = PveReader(FakeApi(dict(responses)), alma_shell())
    guest = reader.find_guest(100)
    assert guest is not None
    current = reader.read_ct(guest, with_firewall=True, with_lxc=True)

    rendered = render_ct(current.canonical, vmid=guest.vmid, unique=unique, with_defaults=with_defaults)
    config = load_ct_config(written(tmp_path, rendered.text))

    plan, _ = build(responses, config)
    assert rendered.skipped == []
    assert plan.action == ACTION_NONE and plan.changes == []
    assert plan.ok


def test_an_environment_without_a_writable_value_is_left_out():
    rendered = render_ct({"hostname": "a", "environment": {"B": "%{x}"}})
    assert "environment" not in rendered.text.split("Left out")[0] and len(rendered.skipped) == 1


def test_an_ip_set_without_a_comment(tmp_path):
    firewall = {"ipsets": {"lan": {"name": "lan", "entries": [{"cidr": "192.0.2.0/24"}]}}}
    text = render_ct({"hostname": "a", "firewall": firewall}).text
    assert "comment" not in text
    assert canonicalize(load_ct_config_for(tmp_path, text))["firewall"]["ipsets"] == firewall["ipsets"]


# --- several lines: a <<-EOT heredoc where it reads back unchanged -----------------------------


@pytest.mark.parametrize(
    "text",
    [
        "one\ntwo",
        "Title\n  indented\n\nlast ${x}",
        "\nstarts with an empty line\nend",
        "tab\n\there",
        "two\n\n\nblank lines",
        "trailing blank \nline",
    ],
)
def test_a_text_of_several_lines_is_a_heredoc_that_reads_back(tmp_path, text):
    rendered = render_ct({"hostname": "a", "description": text})
    assert "<<-EOT" in rendered.text and "\nEOT\n" in rendered.text
    assert load_ct_config_for(tmp_path, rendered.text)["description"] == text


def test_the_heredoc_is_indented_under_its_key():
    text = render_ct({"hostname": "a", "description": "one\ntwo"}).text
    assert text == 'hostname    = "a"\ndescription = <<-EOT\n  one\n  two\nEOT\n'


@pytest.mark.parametrize(
    "text",
    [
        'has "quotes"\nx',  # the HCL2 parser escapes quotes in a heredoc
        "has \\ backslash\nx",
        "  every line\n  is indented",  # <<- would remove the shared indentation
        "ends with a newline\n",
        "a\n \nwhitespace-only line",
        "a\r\nb",
        "one line",
    ],
)
def test_a_text_that_would_not_read_back_stays_quoted(tmp_path, text):
    rendered = render_ct({"hostname": "a", "description": text})
    assert "<<-" not in rendered.text
    assert load_ct_config_for(tmp_path, rendered.text)["description"] == text


def test_the_delimiter_is_not_a_line_of_the_text(tmp_path):
    text = "a\nEOT\nb"
    rendered = render_ct({"hostname": "a", "description": text})
    assert "<<-EOT_" in rendered.text
    assert load_ct_config_for(tmp_path, rendered.text)["description"] == text


def test_a_list_item_with_lines_is_quoted():
    assert '["a\\nb"]' in render_ct({"hostname": "a", "tags": ["a\nb"]}).text
