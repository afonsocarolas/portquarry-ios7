"""Check the routing-socket interface list that the guest's getifaddrs() parses."""
import socket
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guest_interfaces import RTM_IFINFO, RTM_NEWADDR, interface_list  # noqa: E402


def messages(data):
    offset = 0
    while offset < len(data):
        length, version, kind = struct.unpack_from('<HBB', data, offset)
        assert version == 5 and length >= 20 and length % 4 == 0 and offset + length <= len(data), (offset, length)
        yield kind, data[offset:offset + length]
        offset += length


def summary(data):
    found = []
    for kind, message in messages(data):
        if kind == RTM_IFINFO:
            flags, index = struct.unpack_from('<iH', message, 8)
            link = message[112:]
            assert link[0] == len(link) and link[1] == 18, 'the link address must fill the rest of the message'
            name_length, hardware_length = link[5], link[6]
            name = link[8:8 + name_length]
            hardware = link[8 + name_length:8 + name_length + hardware_length]
            found.append(('interface', index, name, flags & 1, hardware))
        else:
            assert kind == RTM_NEWADDR
            addrs, _, index = struct.unpack_from('<iiH', message, 4)
            assert addrs == 0xa4 and len(message) == 20 + 3 * 16
            netmask, local, broadcast = (socket.inet_ntoa(message[20 + 16 * n + 4:20 + 16 * n + 8]) for n in range(3))
            found.append(('address', index, local, netmask, broadcast))
    return found


online = summary(interface_list(True))
assert online == [
    ('interface', 1, b'lo0', 1, b''), ('address', 1, '127.0.0.1', '255.0.0.0', '127.0.0.1'),
    ('interface', 2, b'en0', 1, bytes.fromhex('02504f525451')),
    ('address', 2, '192.0.2.2', '255.255.255.0', '192.0.2.255'),
], online
offline = summary(interface_list(False))
assert [entry[:4] for entry in offline] == [
    ('interface', 1, b'lo0', 1), ('address', 1, '127.0.0.1', '255.0.0.0'), ('interface', 2, b'en0', 0),
], offline
assert not any(entry[0] == 'address' for entry in summary(interface_list(True, family=30)))
print('PASS: guest interface list has lo0 and en0, with the virtual address only while online')
