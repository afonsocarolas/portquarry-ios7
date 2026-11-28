# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Check the MobileWiFi scan reply and delayed callback consumed by iOS 6."""
import plistlib
import struct
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from guest_wifi import (GuestWiFi, HOST_NETWORK, INTERFACE_NAME, MACH_HEADER, MACH_OOL,
                        NDR, WIFI_DEVICE_COPY_CURRENT_NETWORK, WIFI_DEVICE_JOIN_NETWORK,
                        WIFI_DEVICE_SCAN_ASYNC, WIFI_SCAN_RESULTS, WIFI_ASSOCIATION_RESULT,
                        WIFI_DEVICE_EVENT,
                        WiFiClient)


@dataclass
class Mailbox:
    messages: list = field(default_factory=list)
    queue_limit: int = 16


class Memory:
    def __init__(self):
        self.regions = {}
        self.next_address = 0x100000

    def allocate(self, data=b''):
        address = self.next_address
        self.next_address += 0x1000
        self.regions[address] = bytes(data)
        return address

    def mem_read(self, address, size):
        return self.regions[address][:size]

    def mem_write(self, address, data):
        self.regions[address] = bytes(data)


class Runtime:
    def __init__(self):
        self.cpu = Memory()
        self.receive_rights = {301: Mailbox(), 302: Mailbox(), 303: Mailbox()}
        self.send_rights = defaultdict(int)
        self.next_port = 400

    def allocate_port(self):
        self.next_port += 1
        return self.next_port

    def map_anonymous(self, size, protection):
        return self.cpu.allocate()

    def enqueue_mach_message(self, mailbox, message, **kwargs):
        mailbox.messages.append(message)

    def log(self, message):
        pass


def two_plist_request(runtime, second):
    encoded = [plistlib.dumps(value, fmt=plistlib.FMT_BINARY) for value in (INTERFACE_NAME, second)]
    regions = [MACH_OOL.pack(runtime.cpu.allocate(value), len(value), 1, 1, 0, 1)
               for value in encoded]
    return struct.pack('<I', 2) + b''.join(regions) + NDR + struct.pack('<II', *(len(x) for x in encoded))


def interface_request(runtime):
    encoded = plistlib.dumps(INTERFACE_NAME, fmt=plistlib.FMT_BINARY)
    region = MACH_OOL.pack(runtime.cpu.allocate(encoded), len(encoded), 1, 1, 0, 1)
    return struct.pack('<I', 1) + region + NDR + struct.pack('<I', len(encoded))


def check():
    now = [10.0]
    runtime = Runtime()
    disconnected = []
    wifi = GuestWiFi(runtime, lambda: disconnected.append(True), clock=lambda: now[0])
    client = WiFiClient(callback=302)
    wifi.clients[402] = client
    wifi.clients[403] = WiFiClient(callback=303, device_events=2)
    assert wifi.query(client, 0x80001513, 301, WIFI_DEVICE_SCAN_ASYNC,
                      two_plist_request(runtime, {})) == 0
    reply = runtime.receive_rights[301].messages.pop()
    assert len(reply) == 40
    assert MACH_HEADER.unpack_from(reply)[1] == 40
    assert MACH_HEADER.unpack_from(reply)[5] == WIFI_DEVICE_SCAN_ASYNC + 100
    assert struct.unpack_from('<II', reply, 32) == (0, 0)
    wifi.pump()
    assert runtime.receive_rights[302].messages == []
    now[0] += 0.49
    wifi.pump()
    assert runtime.receive_rights[302].messages == []
    now[0] += 0.01
    wifi.pump()
    event, = runtime.receive_rights[302].messages
    bits, size, _, callback, _, message_id = MACH_HEADER.unpack_from(event)
    assert (bits, size, callback, message_id) == (0x80001100, 72, 302, WIFI_SCAN_RESULTS)
    assert struct.unpack_from('<I', event, 24)[0] == 2
    interface = MACH_OOL.unpack_from(event, 28)
    networks = MACH_OOL.unpack_from(event, 40)
    assert plistlib.loads(runtime.cpu.mem_read(interface[0], interface[1])) == INTERFACE_NAME
    assert plistlib.loads(runtime.cpu.mem_read(networks[0], networks[1])) == [HOST_NETWORK]
    wifi.pump()
    assert len(runtime.receive_rights[302].messages) == 1
    runtime.receive_rights[302].messages.clear()

    assert wifi.query(client, 0x80001513, 301, WIFI_DEVICE_SCAN_ASYNC,
                      two_plist_request(runtime, {})) == 0
    assert wifi.pending_scans
    runtime.receive_rights[301].messages.pop()
    join_record = {'SSID_STR': 'PortQuarry Host', 'SSID': HOST_NETWORK['SSID'],
                   'RSSI': -40, 'CAPABILITIES': 1}
    assert wifi.send(402, 0x80000013, 0, WIFI_DEVICE_JOIN_NETWORK,
                     two_plist_request(runtime, join_record)) == 0
    assert wifi.joined
    assert wifi.pending_joins
    assert wifi.query(client, 0x80001513, 301, WIFI_DEVICE_COPY_CURRENT_NETWORK,
                      interface_request(runtime)) == 0
    current = runtime.receive_rights[301].messages.pop()
    descriptor = MACH_OOL.unpack_from(current, 28)
    assert plistlib.loads(runtime.cpu.mem_read(descriptor[0], descriptor[1])) == HOST_NETWORK
    now[0] += 0.5
    wifi.pump()
    event = next(message for message in runtime.receive_rights[302].messages
                 if MACH_HEADER.unpack_from(message)[5] == WIFI_ASSOCIATION_RESULT)
    assert MACH_HEADER.unpack_from(event)[1] == 88
    assert struct.unpack_from('<I', event, 24)[0] == 3
    lengths = tuple(len(plistlib.dumps(value, fmt=plistlib.FMT_BINARY))
                    for value in (INTERFACE_NAME, HOST_NETWORK, {}))
    assert struct.unpack_from('<IIII', event, 72) == (*lengths, 0)
    for offset, value in zip((28, 40, 52), (INTERFACE_NAME, HOST_NETWORK, {})):
        pointer, size, *_ = MACH_OOL.unpack_from(event, offset)
        assert plistlib.loads(runtime.cpu.mem_read(pointer, size)) == value
    assert not wifi.pending_joins
    now[0] += 0.25
    wifi.pump()
    link = next(message for message in runtime.receive_rights[303].messages
                if MACH_HEADER.unpack_from(message)[5] == WIFI_DEVICE_EVENT)
    assert MACH_HEADER.unpack_from(link)[1] == 72
    assert struct.unpack_from('<III', link, 60) == (
        len(plistlib.dumps(INTERFACE_NAME, fmt=plistlib.FMT_BINARY)),
        1, len(plistlib.dumps({}, fmt=plistlib.FMT_BINARY)))
    assert not wifi.pending_links
    previous_events = (len(runtime.receive_rights[302].messages),
                       len(runtime.receive_rights[303].messages))
    assert wifi.set_power(0) == 0
    assert not wifi.joined
    now[0] += 1
    wifi.pump()
    assert (len(runtime.receive_rights[302].messages),
            len(runtime.receive_rights[303].messages)) == previous_events
    assert disconnected == [True]
    print('PASS: iOS 6 Wi-Fi scan, virtual route join, current network, and power-off cancellation')


if __name__ == '__main__':
    check()
