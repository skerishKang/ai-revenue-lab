"""#9124 A2: the helper's folder trust check accepts the folder the installer really makes.

The installer names the signed-in user on the helper's folder with read and execute (0x1200a9: the
helper has to run from it), and the handoff names Users the same way on the direct settings file.
The first A2 attempt on a real PC was refused with folder_untrusted because the check only let such
an account read. These tests pin what the check lets another account hold and what it refuses, with
the descriptors the installer and the handoff really write.
"""
from __future__ import annotations

import json

import pytest

from claw_connect import helper_direct_handoff as handoff
from claw_connect import helper_direct_settings as settings

USER = "S-1-5-21-101-202-303-1001"
SYSTEM = "S-1-5-18"
ADMINISTRATORS = "S-1-5-32-544"
USERS = "S-1-5-32-545"
READ = 0x120089
READ_EXECUTE = 0x1200A9

#: Each bit that changes something, on its own: write data, append, write extended attributes, delete
#: child, write attributes, delete, change permissions, take ownership, and the generic and full forms.
CHANGE_BITS = {
    "write_data": 0x2, "append": 0x4, "write_extended_attributes": 0x10, "delete_child": 0x40,
    "write_attributes": 0x100, "delete": 0x10000, "change_permissions": 0x40000,
    "take_ownership": 0x80000, "generic_write": 0x40000000, "generic_all": 0x10000000,
    "full_control": 0x1F01FF,
}


def installer_folder(user: str = USER, owner: str = ADMINISTRATORS) -> str:
    """The descriptor the installer's own folder function writes: SYSTEM and Administrators in full, the user read and execute."""
    return (f"O:{owner}D:PAI(A;OICI;FA;;;{SYSTEM})(A;OICI;FA;;;{ADMINISTRATORS})"
            f"(A;OICI;{hex(READ_EXECUTE)};;;{user})")


class Security:
    def __init__(self, descriptor: str, *, link: bool = False):
        self.descriptor = descriptor
        self.link = link

    def describe(self, _path):
        return self.descriptor

    def owner_sid(self, _path):
        return self.descriptor.split("D:", 1)[0].split("O:", 1)[1]

    def is_link(self, _path):
        return self.link


def folder_with(account_mask: int, *, account: str = USER, owner: str = ADMINISTRATORS) -> Security:
    return Security(f"O:{owner}D:PAI(A;OICI;FA;;;{SYSTEM})(A;OICI;FA;;;{ADMINISTRATORS})"
                    f"(A;OICI;{hex(account_mask)};;;{account})")


def settings_with(account_mask: int, tmp_path, *, owner: str = SYSTEM) -> tuple:
    (tmp_path / settings.SETTINGS_NAME).write_text(json.dumps(
        {"version": 1, "door_origin": "https://door.invalid", "report_origin": "https://chat.invalid"}),
        encoding="utf-8")
    return tmp_path, Security(f"O:{owner}D:PAI(A;;FA;;;{SYSTEM})(A;;FA;;;{ADMINISTRATORS})"
                              f"(A;;{hex(account_mask)};;;{USERS})")


def test_the_folder_the_installer_makes_is_trusted(tmp_path):
    handoff._trusted_folder(Security(installer_folder()), tmp_path)


@pytest.mark.parametrize("mask", [READ, READ_EXECUTE])
def test_the_user_may_read_or_read_and_execute_the_folder(mask, tmp_path):
    handoff._trusted_folder(folder_with(mask), tmp_path)


@pytest.mark.parametrize("bit", sorted(CHANGE_BITS))
def test_any_bit_that_changes_something_on_the_folder_is_refused(bit, tmp_path):
    with pytest.raises(handoff.HandoffRefused) as refused:
        handoff._trusted_folder(folder_with(READ_EXECUTE | CHANGE_BITS[bit]), tmp_path)
    assert refused.value.code == "folder_untrusted"
    with pytest.raises(handoff.HandoffRefused):
        handoff._trusted_folder(folder_with(CHANGE_BITS[bit]), tmp_path)


@pytest.mark.parametrize("owner", [USER, USERS, "S-1-1-0"])
def test_a_folder_an_ordinary_account_owns_is_refused(owner, tmp_path):
    with pytest.raises(handoff.HandoffRefused) as refused:
        handoff._trusted_folder(Security(installer_folder(owner=owner)), tmp_path)
    assert refused.value.code == "folder_untrusted"


def test_an_entry_that_denies_or_is_not_an_allow_is_refused(tmp_path):
    # A deny with a harmless right: it is refused for being a deny, not for what it names.
    descriptor = installer_folder() + f"(D;OICI;{hex(READ)};;;{USERS})"
    with pytest.raises(handoff.HandoffRefused):
        handoff._trusted_folder(Security(descriptor), tmp_path)


def test_a_link_is_refused_even_with_the_installer_descriptor(tmp_path):
    with pytest.raises(handoff.HandoffRefused):
        handoff._trusted_folder(Security(installer_folder(), link=True), tmp_path)


def test_the_key_file_is_still_held_to_plain_read(tmp_path):
    handoff._trusted_key_file(folder_with(READ), tmp_path)
    with pytest.raises(handoff.HandoffRefused) as refused:
        handoff._trusted_key_file(folder_with(READ_EXECUTE), tmp_path)
    assert refused.value.code == "key_untrusted"


def test_without_a_stated_allowance_the_check_still_means_plain_read(tmp_path):
    assert settings._administrators_only(folder_with(READ), tmp_path)
    assert not settings._administrators_only(folder_with(READ_EXECUTE), tmp_path)
    assert settings._administrators_only(folder_with(READ_EXECUTE), tmp_path, allowed=READ_EXECUTE)


def test_the_settings_file_the_handoff_writes_is_read_back_as_trusted(tmp_path):
    folder, security = settings_with(READ_EXECUTE, tmp_path)
    found = settings.read_direct_settings(folder, security=security)
    assert (found.door_host, found.report_host) == ("door.invalid", "chat.invalid")


@pytest.mark.parametrize("bit", sorted(CHANGE_BITS))
def test_any_bit_that_changes_something_on_the_settings_file_is_refused(bit, tmp_path):
    folder, security = settings_with(READ_EXECUTE | CHANGE_BITS[bit], tmp_path)
    with pytest.raises(settings.DirectSettingsRefused) as refused:
        settings.read_direct_settings(folder, security=security)
    assert refused.value.code == "direct_settings_untrusted"


def test_a_settings_file_an_ordinary_account_owns_is_refused(tmp_path):
    folder, security = settings_with(READ_EXECUTE, tmp_path, owner=USER)
    with pytest.raises(settings.DirectSettingsRefused):
        settings.read_direct_settings(folder, security=security)
