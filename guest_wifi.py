"""MobileWiFi power control for the guest's explicitly enabled host route."""
import plistlib
import struct
import guest_clock
from dataclasses import dataclass

from unicorn import UC_PROT_READ, UC_PROT_WRITE, UcError


WIFI_SERVICE = b'com.apple.wifi.manager'
WIFI_OPEN = 69690
WIFI_CLOSE = 69691
WIFI_COPY_DEVICES = 69692
WIFI_COPY_NETWORKS = 69693
WIFI_SET_ENABLE_STATE = 69702
WIFI_SET_POWER = 69703
WIFI_GET_POWER = 69704
WIFI_SET_CLIENT_TYPE = 69719
WIFI_SET_EVENT_MASK = 69720
WIFI_DEVICE_GET_POWER = 69726
WIFI_DEVICE_SET_POWER = 69727
WIFI_DEVICE_COPY_CURRENT_NETWORK = 69728
WIFI_DEVICE_SCAN_ASYNC = 69730
WIFI_DEVICE_JOIN_NETWORK = 69731
WIFI_DEVICE_SET_EVENT_MASK = 69736
WIFI_SCAN_RESULTS = 96961
WIFI_ASSOCIATION_RESULT = 96962
WIFI_DEVICE_EVENT = 96965

INTERFACE_NAME = 'en0'
HOST_NETWORK = {'SSID_STR': 'PortQuarry Host', 'SSID': b'PortQuarry Host',
                'BSSID': '02:50:51:00:00:01', 'RSSI': -40, 'CHANNEL': 1,
                'CAPABILITIES': 1}
DEVICE_POWER_MASK = 1
NDR = b'\0\0\0\0\x01\0\0\0'
MACH_HEADER = struct.Struct('<6I')
MACH_OOL = struct.Struct('<II4B')
INVALID_DATA = 0x10000002
SEND_TIMED_OUT = 0x10000004
SEND_NO_BUFFER = 0x1000000d
MIG_BAD_ID = -303


@dataclass
class WiFiClient:
    callback: int
    device_events: int = 0


class GuestWiFi:
    def __init__(self, runtime, disconnect, *, powered=True, save_power=None, clock=guest_clock.monotonic):
        self.runtime = runtime
        self.disconnect = disconnect
        self.port = runtime.allocate_port()
        self.clients = {}
        self.powered = powered
        self.save_power = save_power
        self.clock = clock
        self.pending_scans = {}
        self.pending_joins = {}
        self.pending_links = {}
        self.joined = False

    def handles(self, port):
        return port == self.port or port in self.clients

    def send(self, port, bits, local, message_id, data):
        if port == self.port:
            return self.open(bits, local, message_id, data)

        client = self.clients[port]
        if local and local not in self.runtime.receive_rights:
            return INVALID_DATA

        if message_id == WIFI_CLOSE and bits == 0x13 and not local and not data:
            self.pending_scans.pop(client.callback, None)
            self.pending_joins.pop(client.callback, None)
            self.pending_links.pop(client.callback, None)
            del self.clients[port]
            return 0
        if message_id == WIFI_DEVICE_JOIN_NETWORK and bits == 0x80000013 and not local:
            request = self.two_plist_request(data)
            if (self.powered and request is not None and request[0] == INTERFACE_NAME
                    and isinstance(request[1], dict)
                    and request[1].get('SSID') == HOST_NETWORK['SSID']):
                self.joined = True
                self.runtime.log('MobileWiFi joined PortQuarry Host virtual route')
                self.pending_joins[client.callback] = (client, self.clock() + 0.5)
                return 0
            return INVALID_DATA
        if local:
            return self.query(client, bits, local, message_id, data)
        if message_id == WIFI_SET_POWER and bits == 0x13 and len(data) == 12 and data[:8] == NDR:
            return self.set_power(int.from_bytes(data[8:], 'little'))
        if message_id in (WIFI_DEVICE_SET_POWER, WIFI_DEVICE_SET_EVENT_MASK):
            if bits != 0x80000013 or not self.interface_request(data, scalar=True):
                return INVALID_DATA
            value = int.from_bytes(data[-4:], 'little')
            if message_id == WIFI_DEVICE_SET_POWER:
                return self.set_power(value)
            client.device_events = value
            self.runtime.log(f'MobileWiFi device event mask {value:#x}')
            return 0
        if message_id in (WIFI_SET_ENABLE_STATE, WIFI_SET_CLIENT_TYPE, WIFI_SET_EVENT_MASK):
            if bits == 0x13 and len(data) == 12 and data[:8] == NDR:
                return 0
        return INVALID_DATA

    def open(self, bits, local, message_id, data):
        if (message_id != WIFI_OPEN or bits != 0x80001513 or
                local not in self.runtime.receive_rights or len(data) != 32):
            return INVALID_DATA
        count, callback, _, _, disposition, kind, ndr, _, _ = struct.unpack('<IIIHBB8sII', data)
        if (count != 1 or disposition != 17 or kind != 0 or ndr != NDR or
                callback not in self.runtime.receive_rights or not self.runtime.send_rights[callback]):
            return INVALID_DATA
        destination = self.runtime.receive_rights[local]
        if len(destination.messages) >= destination.queue_limit:
            return SEND_TIMED_OUT

        port = self.runtime.allocate_port()
        self.clients[port] = WiFiClient(callback)
        self.runtime.send_rights[port] += 1
        body = struct.pack('<IIIHBB', 1, port, 0, 0, 17, 0)
        return self.reply(destination, local, message_id, body, complex=True)

    def query(self, client, bits, local, message_id, data):
        destination = self.runtime.receive_rights[local]
        if len(destination.messages) >= destination.queue_limit:
            return SEND_TIMED_OUT

        if message_id == WIFI_COPY_DEVICES and bits == 0x1513 and not data:
            data = [{'VIRT_IF_NAME': INTERFACE_NAME, 'VIRT_IF_ROLE': 0}]
            return self.plist_reply(destination, local, message_id, data)
        if message_id == WIFI_COPY_NETWORKS and bits == 0x1513 and len(data) == 12 and data[:8] == NDR:
            return self.plist_reply(destination, local, message_id, [])
        if (message_id == WIFI_DEVICE_COPY_CURRENT_NETWORK and bits == 0x80001513
                and self.interface_request(data)):
            return self.plist_reply(destination, local, message_id,
                                    HOST_NETWORK if self.powered and self.joined else {})
        if (message_id == WIFI_DEVICE_SCAN_ASYNC and bits == 0x80001513
                and self.scan_request(data)):
            status = self.reply(destination, local, message_id, NDR + struct.pack('<II', 0, 0))
            if status == 0 and self.powered:
                self.pending_scans.setdefault(client.callback, (client, self.clock() + 0.5))
            return status
        if ((message_id == WIFI_GET_POWER and bits == 0x1513 and not data) or
                (message_id == WIFI_DEVICE_GET_POWER and bits == 0x80001513 and self.interface_request(data))):
            return self.reply(destination, local, message_id, NDR + struct.pack('<II', 0, self.powered))

        if bits in (0x1513, 0x80001513):
            return self.reply(destination, local, message_id, NDR + struct.pack('<i', MIG_BAD_ID))
        return INVALID_DATA

    def interface_request(self, data, scalar=False):
        if len(data) != (32 if scalar else 28) or data[16:24] != NDR:
            return False
        count, = struct.unpack_from('<I', data)
        pointer, size, dealloc, copy, _, kind = MACH_OOL.unpack_from(data, 4)
        declared, = struct.unpack_from('<I', data, 24)
        if count != 1 or kind != 1 or copy != 1 or dealloc > 1 or not 0 < size == declared <= 256:
            return False
        try:
            encoded = bytes(self.runtime.cpu.mem_read(pointer, size))
            return plistlib.loads(encoded, fmt=plistlib.FMT_BINARY) == INTERFACE_NAME
        except (ValueError, UcError):
            return False

    def two_plist_request(self, data):
        if len(data) != 44 or data[28:36] != NDR or struct.unpack_from('<I', data)[0] != 2:
            return None
        sizes = struct.unpack_from('<II', data, 36)
        decoded = []
        for offset, declared in zip((4, 16), sizes):
            pointer, size, dealloc, copy, _, kind = MACH_OOL.unpack_from(data, offset)
            if kind != 1 or copy != 1 or dealloc > 1 or not 0 < size == declared <= 4096:
                return None
            try:
                decoded.append(plistlib.loads(bytes(self.runtime.cpu.mem_read(pointer, size)),
                                             fmt=plistlib.FMT_BINARY))
            except (ValueError, UcError):
                return None
        return decoded

    def scan_request(self, data):
        decoded = self.two_plist_request(data)
        return decoded is not None and decoded[0] == INTERFACE_NAME and isinstance(decoded[1], dict)

    def set_power(self, powered):
        if powered not in (0, 1):
            return INVALID_DATA
        if powered == self.powered:
            return 0
        self.powered = bool(powered)
        if self.save_power is not None:
            self.save_power(self.powered)
        if not self.powered:
            self.pending_scans.clear()
            self.pending_joins.clear()
            self.pending_links.clear()
            self.joined = False
            self.disconnect()
        self.runtime.log(f'MobileWiFi virtual route power {"on" if self.powered else "off"}')
        self.notify_power()
        return 0

    def out_of_line(self, encoded):
        address = self.runtime.map_anonymous(len(encoded), UC_PROT_READ | UC_PROT_WRITE)
        self.runtime.cpu.mem_write(address, encoded)
        return MACH_OOL.pack(address, len(encoded), 1, 1, 0, 1)

    def plist_reply(self, destination, local, message_id, value):
        encoded = plistlib.dumps(value, fmt=plistlib.FMT_BINARY)
        try:
            region = self.out_of_line(encoded)
        except OSError:
            return SEND_NO_BUFFER
        body = struct.pack('<I', 1) + region + NDR + struct.pack('<I', len(encoded))
        return self.reply(destination, local, message_id, body, complex=True)

    def notify_power(self):
        interface = plistlib.dumps(INTERFACE_NAME, fmt=plistlib.FMT_BINARY)
        for client in self.clients.values():
            mailbox = self.runtime.receive_rights.get(client.callback)
            if not client.device_events & DEVICE_POWER_MASK or mailbox is None:
                continue
            if len(mailbox.messages) >= mailbox.queue_limit:
                continue
            try:
                region = self.out_of_line(interface)
            except OSError:
                continue
            body = struct.pack('<I', 2) + region + MACH_OOL.pack(0, 0, 1, 1, 0, 1)
            body += NDR + struct.pack('<III', len(interface), 0, 0)
            header = MACH_HEADER.pack(0x80001100, MACH_HEADER.size + len(body), 0, client.callback, 0,
                                      WIFI_DEVICE_EVENT)
            self.runtime.enqueue_mach_message(mailbox, header + body)

    def notify_scan(self, client):
        mailbox = self.runtime.receive_rights.get(client.callback)
        if mailbox is None or len(mailbox.messages) >= mailbox.queue_limit:
            return False
        interface = plistlib.dumps(INTERFACE_NAME, fmt=plistlib.FMT_BINARY)
        networks = plistlib.dumps([HOST_NETWORK], fmt=plistlib.FMT_BINARY)
        try:
            interface_region = self.out_of_line(interface)
            networks_region = self.out_of_line(networks)
        except OSError:
            return False
        body = struct.pack('<I', 2) + interface_region + networks_region + NDR
        body += struct.pack('<III', len(interface), len(networks), 0)
        header = MACH_HEADER.pack(0x80001100, MACH_HEADER.size + len(body), 0, client.callback, 0,
                                  WIFI_SCAN_RESULTS)
        self.runtime.enqueue_mach_message(mailbox, header + body)
        self.runtime.log('MobileWiFi delivered virtual route scan results')
        return True

    def notify_join(self, client):
        mailbox = self.runtime.receive_rights.get(client.callback)
        if mailbox is None or len(mailbox.messages) >= mailbox.queue_limit:
            return False
        encoded = tuple(plistlib.dumps(value, fmt=plistlib.FMT_BINARY)
                        for value in (INTERFACE_NAME, HOST_NETWORK, {}))
        try:
            regions = tuple(self.out_of_line(value) for value in encoded)
        except OSError:
            return False
        body = struct.pack('<I', 3) + b''.join(regions) + NDR
        body += struct.pack('<IIII', *(len(value) for value in encoded), 0)
        header = MACH_HEADER.pack(0x80001100, MACH_HEADER.size + len(body), 0, client.callback, 0,
                                  WIFI_ASSOCIATION_RESULT)
        self.runtime.enqueue_mach_message(mailbox, header + body)
        self.runtime.log('MobileWiFi delivered virtual route association result')
        return True

    def notify_link(self, client):
        mailbox = self.runtime.receive_rights.get(client.callback)
        if mailbox is None or len(mailbox.messages) >= mailbox.queue_limit:
            return False
        interface = plistlib.dumps(INTERFACE_NAME, fmt=plistlib.FMT_BINARY)
        details = plistlib.dumps({}, fmt=plistlib.FMT_BINARY)
        try:
            interface_region = self.out_of_line(interface)
            details_region = self.out_of_line(details)
        except OSError:
            return False
        body = struct.pack('<I', 2) + interface_region + details_region + NDR
        body += struct.pack('<III', len(interface), 1, len(details))
        header = MACH_HEADER.pack(0x80001100, MACH_HEADER.size + len(body), 0, client.callback, 0,
                                  WIFI_DEVICE_EVENT)
        self.runtime.enqueue_mach_message(mailbox, header + body)
        self.runtime.log('MobileWiFi delivered virtual route link event')
        return True

    def pump(self):
        if not self.powered:
            self.pending_scans.clear()
            self.pending_joins.clear()
            self.pending_links.clear()
            return
        now = self.clock()
        for callback, (client, deadline) in tuple(self.pending_scans.items()):
            if callback not in self.runtime.receive_rights or client not in self.clients.values():
                self.pending_scans.pop(callback, None)
            elif now >= deadline and self.notify_scan(client):
                self.pending_scans.pop(callback, None)
        for callback, (client, deadline) in tuple(self.pending_joins.items()):
            if callback not in self.runtime.receive_rights or client not in self.clients.values():
                self.pending_joins.pop(callback, None)
            elif now >= deadline and self.notify_join(client):
                self.pending_joins.pop(callback, None)
                for registered in self.clients.values():
                    if registered.device_events & 2:
                        self.pending_links[registered.callback] = (registered, now + 0.25)
        for callback, (client, deadline) in tuple(self.pending_links.items()):
            if callback not in self.runtime.receive_rights or client not in self.clients.values():
                self.pending_links.pop(callback, None)
            elif now >= deadline and self.notify_link(client):
                self.pending_links.pop(callback, None)

    def reply(self, destination, local, message_id, body, *, complex=False):
        bits = 0x80001200 if complex else 0x1200
        header = MACH_HEADER.pack(bits, MACH_HEADER.size + len(body), 0, local, 0, message_id + 100)
        self.runtime.enqueue_mach_message(destination, header + body, kernel=True)
        return 0
