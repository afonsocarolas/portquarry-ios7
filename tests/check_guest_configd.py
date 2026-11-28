# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Check the iOS 6 configd MIG layouts and virtual network values."""

import plistlib
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from guest_configd import (CONFIG_GET, CONFIG_GET_MULTIPLE, CONFIG_NOTIFY_CHANGES,
                           CONFIG_NOTIFY_SET, CONFIG_NOTIFY_VIA_PORT,
                           CONFIG_OPEN, HEADER, NDR, NO_KEY, OOL, PORT, GuestConfigd)
from check_guest_wifi_scan import Runtime


def request(runtime, *values):
    descriptors = []
    for value in values:
        address = runtime.cpu.allocate(value) if value else 0
        descriptors.append(OOL.pack(address, len(value), 1, 1, 0, 1))
    return (struct.pack('<I', len(values)) + b''.join(descriptors) + NDR
            + struct.pack(f'<{len(values)}I', *(len(value) for value in values)))


def check():
    runtime = Runtime()
    wifi = SimpleNamespace(powered=True, joined=False, pending_joins={}, pending_links={})
    configd = GuestConfigd(runtime, wifi)
    assert configd.value('Setup:/Network/Service/PortQuarry/Interface')['DeviceName'] == 'en0'
    assert configd.value('Setup:/Network/Service/PortQuarry/IPv4')['ConfigMethod'] == 'DHCP'
    assert configd.send(configd.port, 0x80001513, 301, CONFIG_OPEN,
                        request(runtime, b'Preferences', b'')) == 0
    reply = runtime.receive_rights[301].messages.pop()
    assert HEADER.unpack_from(reply)[1:] == (52, 0, 301, 0, CONFIG_OPEN + 100)
    _, session, *_ = PORT.unpack_from(reply, 24)
    assert session in configd.sessions

    keys = plistlib.dumps(['State:/Network/Global/IPv4'], fmt=plistlib.FMT_BINARY)
    assert configd.send(session, 0x80001513, 301, CONFIG_NOTIFY_SET,
                        request(runtime, keys, b'')) == 0
    reply = runtime.receive_rights[301].messages.pop()
    assert len(reply) == 40 and struct.unpack_from('<ii', reply, 32) == (0, 0)

    callback = PORT.pack(1, 302, 0, 0, 17, 0) + NDR + struct.pack('<i', 0)
    assert configd.send(session, 0x80001513, 301, CONFIG_NOTIFY_VIA_PORT, callback) == 0
    runtime.receive_rights[301].messages.pop()
    assert configd.sessions[session]['callback'] == 302

    key = b'State:/Network/Global/IPv4'
    assert configd.send(session, 0x80001513, 301, CONFIG_GET, request(runtime, key)) == 0
    reply = runtime.receive_rights[301].messages.pop()
    assert len(reply) == 60 and struct.unpack_from('<III', reply, 48) == (0, 0, NO_KEY)

    wifi.joined = True
    assert configd.send(session, 0x80001513, 301, CONFIG_GET, request(runtime, key)) == 0
    reply = runtime.receive_rights[301].messages.pop()
    address, size, *_ = OOL.unpack_from(reply, 28)
    value = plistlib.loads(runtime.cpu.mem_read(address, size))
    assert value['PrimaryInterface'] == 'en0' and value['Router'] == '192.0.2.1'
    assert struct.unpack_from('<III', reply, 48) == (size, 0, 0)

    requested = plistlib.dumps([key.decode()], fmt=plistlib.FMT_BINARY)
    assert configd.send(session, 0x80001513, 301, CONFIG_GET_MULTIPLE,
                        request(runtime, requested, b'')) == 0
    reply = runtime.receive_rights[301].messages.pop()
    address, size, *_ = OOL.unpack_from(reply, 28)
    nested = plistlib.loads(runtime.cpu.mem_read(address, size))
    assert plistlib.loads(nested[key.decode()])['Router'] == '192.0.2.1'

    configd.pump()
    notification = runtime.receive_rights[302].messages.pop()
    assert HEADER.unpack_from(notification)[1:] == (24, 0, 302, 0, 0)
    assert configd.send(session, 0x1513, 301, CONFIG_NOTIFY_CHANGES, b'') == 0
    reply = runtime.receive_rights[301].messages.pop()
    address, size, *_ = OOL.unpack_from(reply, 28)
    assert plistlib.loads(runtime.cpu.mem_read(address, size)) == [key.decode()]

    airport_watch = plistlib.dumps(['State:/Network/Interface/[^/]+/AirPort'],
                                   fmt=plistlib.FMT_BINARY)
    assert configd.send(session, 0x80001513, 301, CONFIG_NOTIFY_SET,
                        request(runtime, airport_watch, b'')) == 0
    runtime.receive_rights[301].messages.pop()
    wifi.joined = False
    configd.pump()
    assert len(runtime.receive_rights[302].messages) == 1
    runtime.receive_rights[302].messages.pop()
    assert configd.send(session, 0x1513, 301, CONFIG_NOTIFY_CHANGES, b'') == 0
    reply = runtime.receive_rights[301].messages.pop()
    address, size, *_ = OOL.unpack_from(reply, 28)
    assert plistlib.loads(runtime.cpu.mem_read(address, size)) == [
        'State:/Network/Interface/en0/AirPort']

    wifi.powered = False
    assert configd.value('State:/Network/Global/IPv4') is None
    print('PASS: iOS 6 configd session, notifications, missing keys, and virtual IPv4 state')


if __name__ == '__main__':
    check()
