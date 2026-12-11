import pytest

from proxmox.config import ConfigError
from proxmox.validation_common import check_description, check_size, check_storage_id, check_tags


def test_a_description_is_text_of_at_most_8192_characters():
    assert check_description("vm", "x" * 8192) == "x" * 8192
    with pytest.raises(ConfigError, match=r"^vm: description must be at most 8192 characters, got 8193$"):
        check_description("vm", "x" * 8193)
    with pytest.raises(ConfigError, match=r"^vm: description must be a string"):
        check_description("vm", 1)


def test_tags_are_a_list_of_simple_words():
    assert check_tags("vm", ["web", "a+b.c-d_1"]) == ["web", "a+b.c-d_1"]
    with pytest.raises(ConfigError, match=r"^vm: tags entry must be letters"):
        check_tags("vm", ["no space"])
    with pytest.raises(ConfigError, match=r"^vm: tags must not contain duplicates"):
        check_tags("vm", ["a", "a"])


def test_a_storage_is_a_storage_id():
    assert check_storage_id('disk "scsi0"', "local-lvm") == "local-lvm"
    with pytest.raises(ConfigError, match=r'^disk "scsi0": storage must be a storage ID like local-lvm'):
        check_storage_id('disk "scsi0"', "local lvm")


@pytest.mark.parametrize("size", ["8G", "512M", "0.5T", "1024"])
def test_a_size_is_positive(size):
    assert check_size("rootfs", size) == size


@pytest.mark.parametrize("size", ["0", "0G", "8X", "-1G", ""])
def test_a_size_that_is_not_positive_is_refused(size):
    with pytest.raises(ConfigError, match=r"^rootfs: size must be a positive size like 8G or 512M"):
        check_size("rootfs", size)
