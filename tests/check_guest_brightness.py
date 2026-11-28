"""Verify the original BackBoard brightness MIG contract and local persistence."""
import math
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import (BACKBOARD_BRIGHTNESS_GET, BACKBOARD_BRIGHTNESS_SET,
                     BACKBOARD_BRIGHTNESS_TRANSACTION, MACH_SEND_INVALID_DATA,
                     MSG_HEADER, NDR, Emulator)
from guest_files import GuestDataVolume


with TemporaryDirectory(prefix='portquarry-brightness-test-') as temporary:
    workspace = Path(temporary)
    firmware = workspace / 'firmware'
    firmware.mkdir()
    data = workspace / 'device'
    volume = GuestDataVolume(firmware, persistent_directory=data)
    guest = Emulator(root=firmware, data_volume=volume)
    guest.backboard_hid_port = guest.allocate_port()
    guest.send_rights[guest.backboard_hid_port] = 1
    try:
        get = guest.mig_reply(guest.backboard_hid_port, 0x203, BACKBOARD_BRIGHTNESS_GET, b'')
        assert get is not None
        assert struct.unpack_from('<if', get, MSG_HEADER.size + 8) == (0, 1.0)
        receiver = guest.allocate_receive_right()
        transaction = struct.pack('<IIIHBB', 1, receiver, 0, 0, 20, 0)
        reply = guest.mig_reply(guest.backboard_hid_port, 0x203,
                                BACKBOARD_BRIGHTNESS_TRANSACTION, transaction)
        assert reply is not None and reply[MSG_HEADER.size:] == NDR + bytes(4)
        assert guest.backboard_brightness_set(NDR + struct.pack('<fB3x', 0.37, 1)) == 0
        assert math.isclose(volume.brightness, 0.37, rel_tol=0, abs_tol=1e-6)
        assert guest.backboard_brightness_set(NDR + struct.pack('<fB3x', 1.5, 1)) == MACH_SEND_INVALID_DATA
        assert guest.backboard_brightness_set(NDR + struct.pack('<fB3x', float('nan'), 1)) == MACH_SEND_INVALID_DATA
        volume.persistent_directory = workspace / 'missing'
        assert guest.backboard_brightness_set(NDR + struct.pack('<fB3x', 0.75, 1)) == MACH_SEND_INVALID_DATA
        assert math.isclose(volume.brightness, 0.37, rel_tol=0, abs_tol=1e-6)
        volume.persistent_directory = data
    finally:
        guest.filesystem.close()
        volume.close()
    reopened = GuestDataVolume(firmware, persistent_directory=data)
    assert math.isclose(reopened.brightness, 0.37, rel_tol=0, abs_tol=1e-6)
    reopened.close()

print('PASS: iOS 6 brightness GET, transaction, SET and restart persistence')
