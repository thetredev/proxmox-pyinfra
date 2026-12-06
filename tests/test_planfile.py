import hashlib
import os
import stat
import struct
from pathlib import Path

import msgpack
import pytest
from plan_samples import build, drifted_responses, new_ct_responses

from proxmox.plan_model import PLAN_VERSION, Change, Check, Plan, Step
from proxmox.planfile import MAGIC, PlanFileError, dumps, loads, read_plan, write_plan


def sample_plans() -> list[Plan]:
    return [build(drifted_responses())[0], build(new_ct_responses())[0]]


@pytest.mark.parametrize("plan", sample_plans(), ids=["update", "create"])
def test_a_plan_survives_a_round_trip(plan):
    assert loads(dumps(plan)) == plan


def test_a_round_trip_keeps_odd_values():
    plan = build(new_ct_responses())[0]
    plan.desired["description"] = "ünïcode ✓ with\nnewlines\tand NUL \0 inside"
    plan.desired["rate"] = 12.5
    plan.desired["big"] = 2**40
    plan.changes.append(Change("x", "change", None, {"a": [1, 2.5, None, True]}, "note"))
    plan.steps.append(Step("POST", "x", {"env": "A=1\0B=2", "n": 0}, "odd"))
    plan.checks.append(Check("x", "unchecked", "why"))

    assert loads(dumps(plan)) == plan


def test_the_file_starts_with_a_magic_header_and_the_version():
    data = dumps(sample_plans()[0])

    assert data.startswith(MAGIC)
    (version,) = struct.unpack_from(">H", data, len(MAGIC))
    assert version == PLAN_VERSION


def test_the_file_is_binary_not_text():
    data = dumps(sample_plans()[0])

    with pytest.raises(UnicodeDecodeError):
        data.decode("utf-8")


def test_the_payload_is_messagepack():
    data = dumps(sample_plans()[0])
    payload = data[len(MAGIC) + 2 + 32 :]

    decoded = msgpack.unpackb(payload, raw=False)
    assert decoded["hostname"] == "alma"
    assert decoded["version"] == PLAN_VERSION


@pytest.mark.parametrize("data", [b"", b"nonsense", b"PVEPLAN", MAGIC, MAGIC + b"\x00\x01"])
def test_something_that_is_not_a_plan_is_rejected(data):
    with pytest.raises(PlanFileError, match="not a plan file"):
        loads(data)


def test_an_unsupported_version_is_rejected():
    data = bytearray(dumps(sample_plans()[0]))
    data[len(MAGIC) : len(MAGIC) + 2] = struct.pack(">H", PLAN_VERSION + 1)

    with pytest.raises(PlanFileError, match=f"version {PLAN_VERSION + 1} is not supported"):
        loads(bytes(data))


def test_a_damaged_file_is_detected_by_the_checksum():
    data = bytearray(dumps(sample_plans()[0]))
    data[-5] ^= 0xFF

    with pytest.raises(PlanFileError, match="checksum mismatch"):
        loads(bytes(data))


def test_a_truncated_file_is_detected():
    data = dumps(sample_plans()[0])

    with pytest.raises(PlanFileError, match="checksum mismatch"):
        loads(data[:-10])


def framed(payload: bytes) -> bytes:
    """A file with a valid header and checksum around an arbitrary payload."""
    header = struct.pack(">H32s", PLAN_VERSION, hashlib.sha256(payload).digest())
    return MAGIC + header + payload


def test_a_payload_that_is_not_messagepack_is_rejected():
    with pytest.raises(PlanFileError, match="damaged"):
        loads(framed(b"\xc1\xc1\xc1"))  # 0xc1 is never used by MessagePack


def test_a_payload_without_the_plan_fields_is_rejected():
    with pytest.raises(PlanFileError, match="damaged"):
        loads(framed(msgpack.packb({"version": PLAN_VERSION})))


def test_a_payload_with_malformed_entries_is_rejected():
    payload = sample_plans()[0].to_payload()
    payload["changes"] = [["too", "few"]]

    with pytest.raises(PlanFileError, match="damaged"):
        loads(framed(msgpack.packb(payload)))


# --- files -----------------------------------------------------------------------------


def test_write_and_read_plan(tmp_path: Path):
    plan = sample_plans()[0]
    path = tmp_path / "plan.bin"

    write_plan(plan, path)

    assert read_plan(path) == plan
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["plan.bin"]  # no temp files


def test_the_plan_file_is_private(tmp_path: Path):
    path = tmp_path / "plan.bin"

    write_plan(sample_plans()[0], path)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_writing_replaces_an_existing_file(tmp_path: Path):
    path = tmp_path / "plan.bin"
    path.write_bytes(b"old")

    write_plan(sample_plans()[1], path)

    assert read_plan(path) == sample_plans()[1]


def test_writing_into_a_missing_directory_fails(tmp_path: Path):
    with pytest.raises(PlanFileError, match="cannot write plan file"):
        write_plan(sample_plans()[0], tmp_path / "missing" / "plan.bin")


def test_a_failed_write_leaves_nothing_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def broken_replace(source, target):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", broken_replace)

    with pytest.raises(PlanFileError, match="No space left on device"):
        write_plan(sample_plans()[0], tmp_path / "plan.bin")

    assert list(tmp_path.iterdir()) == []


def test_reading_a_missing_file_fails(tmp_path: Path):
    with pytest.raises(PlanFileError, match="cannot read plan file"):
        read_plan(tmp_path / "missing.bin")


def test_reading_a_directory_fails(tmp_path: Path):
    with pytest.raises(PlanFileError, match="cannot read plan file"):
        read_plan(tmp_path)


def test_reading_a_file_that_is_not_a_plan_fails(tmp_path: Path):
    path = tmp_path / "plan.bin"
    path.write_text("hostname = 'x'")

    with pytest.raises(PlanFileError, match="not a plan file"):
        read_plan(path)
