# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Exercise the original iOS 6 SystemConfiguration helper MIG layout."""

import plistlib
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from guest_sc_helper import (AUTH, EXEC, HEADER, INIT, NDR, OOL, PORT, PREFS_LOCKWAIT,
                             PREFS_OPEN, PREFS_UNLOCK, PREFERENCES,
                             GuestSystemConfigurationHelper, seed_host_wifi_service)
from guest_files import GuestFiles
from check_guest_wifi_scan import Runtime


def execute(runtime, helper, session, command, payload=b''):
    address = runtime.cpu.allocate(payload) if payload else 0
    request = (struct.pack('<I', 2) + OOL.pack(address, len(payload), 0, 1, 0, 1)
               + OOL.pack(0, 0, 0, 1, 0, 1) + NDR
               + struct.pack('<III', command, len(payload), 0))
    assert helper.send(session, 0x80001513, 301, EXEC, request) == 0
    reply = runtime.receive_rights[301].messages.pop()
    assert HEADER.unpack_from(reply)[1:] == (56, 0, 301, 0, EXEC + 100)
    assert struct.unpack_from('<II', reply, 48) == (0, 0)


def check():
    with TemporaryDirectory() as directory:
        root = Path(directory) / 'firmware'
        (root / 'Library').mkdir(parents=True)
        (root / 'private/var/preferences').mkdir(parents=True)
        (root / 'Library/Preferences').symlink_to('../private/var/preferences')
        files = GuestFiles(root)
        try:
            seed_host_wifi_service(files)
            seeded = files.path(PREFERENCES)
            assert seeded.is_relative_to(Path(files.overlay.name))
            assert plistlib.loads(seeded.read_bytes())['NetworkServices']['PortQuarry']['Interface']['Hardware'] == 'AirPort'
            seeded.write_bytes(b'preserved guest data')
            seed_host_wifi_service(files)
            assert seeded.read_bytes() == b'preserved guest data'
        finally:
            files.close()
    runtime = Runtime()
    helper = GuestSystemConfigurationHelper(runtime)
    assert helper.send(helper.port, 0x1513, 301, INIT, b'') == 0
    reply = runtime.receive_rights[301].messages.pop()
    assert HEADER.unpack_from(reply)[1:] == (52, 0, 301, 0, INIT + 100)
    _, session, *_ = PORT.unpack_from(reply, 24)
    assert session in helper.sessions
    execute(runtime, helper, session, AUTH, b'test authorization')
    execute(runtime, helper, session, PREFS_OPEN, plistlib.dumps({'name': 'Wi-Fi'}))
    execute(runtime, helper, session, PREFS_LOCKWAIT)
    assert helper.sessions[session]['locked']
    execute(runtime, helper, session, PREFS_UNLOCK)
    assert not helper.sessions[session]['locked']


if __name__ == '__main__':
    check()
    print('SystemConfiguration helper MIG checks passed')
