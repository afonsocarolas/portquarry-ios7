"""Small iOS 6 configd dynamic store for the virtual host network."""

import plistlib
import re
import struct

from unicorn import UC_PROT_READ, UC_PROT_WRITE, UcError

from guest_wifi import HOST_NETWORK


CONFIGD_SERVICE = b'com.apple.SystemConfiguration.configd'
CONFIG_OPEN = 20000
CONFIG_CLOSE = 20001
CONFIG_GET = 20010
CONFIG_GET_MULTIPLE = 20018
CONFIG_NOTIFY_CHANGES = 20020
CONFIG_NOTIFY_VIA_PORT = 20021
CONFIG_NOTIFY_CANCEL = 20024
CONFIG_NOTIFY_SET = 20025
NDR = b'\0\0\0\0\1\0\0\0'
HEADER = struct.Struct('<6I')
OOL = struct.Struct('<II4B')
PORT = struct.Struct('<IIIHBB')
NO_KEY = 1004
INVALID_DATA = 0x10000002
SEND_TIMED_OUT = 0x10000004
SEND_NO_BUFFER = 0x1000000d


class GuestConfigd:
    def __init__(self, runtime, wifi):
        self.runtime = runtime
        self.wifi = wifi
        self.port = runtime.allocate_port()
        self.sessions = {}
        self.network_state = (wifi.powered, False)

    def handles(self, port):
        return port == self.port or port in self.sessions

    def send(self, port, bits, local, message_id, data):
        if local not in self.runtime.receive_rights:
            return INVALID_DATA
        destination = self.runtime.receive_rights[local]
        if len(destination.messages) >= destination.queue_limit:
            return SEND_TIMED_OUT

        if port == self.port:
            if message_id != CONFIG_OPEN or bits != 0x80001513:
                return self.error(destination, local, message_id, -303)
            values = self.ool_request(data, 2)
            if values is None or not values[0] or len(values[0]) > 512:
                return INVALID_DATA
            session = self.runtime.allocate_port()
            self.sessions[session] = {'name': values[0], 'callback': None,
                                      'keys': ([], []), 'pending': set(), 'queued': False}
            self.runtime.send_rights[session] += 1
            body = PORT.pack(1, session, 0, 0, 17, 0) + NDR + struct.pack('<i', 0)
            return self.reply(destination, local, message_id, body, complex=True)

        session = self.sessions[port]
        if message_id == CONFIG_NOTIFY_SET and bits == 0x80001513:
            values = self.ool_request(data, 2)
            if values is None:
                return INVALID_DATA
            try:
                keys = tuple(plistlib.loads(value) if value else [] for value in values)
            except (ValueError, TypeError):
                return INVALID_DATA
            if any(not isinstance(group, list) or not all(isinstance(key, str) for key in group)
                   for group in keys):
                return INVALID_DATA
            try:
                for pattern in keys[1]:
                    re.compile(pattern)
            except re.error:
                return INVALID_DATA
            session['keys'] = keys
            session['pending'].clear()
            session['queued'] = False
            return self.status(destination, local, message_id)
        if message_id == CONFIG_NOTIFY_VIA_PORT and bits == 0x80001513:
            if len(data) != 28 or struct.unpack_from('<I', data)[0] != 1 or data[16:24] != NDR:
                return INVALID_DATA
            count, callback, _, _, disposition, kind = PORT.unpack_from(data)
            if count != 1 or kind != 0 or disposition not in (17, 19, 20):
                return INVALID_DATA
            if callback not in self.runtime.receive_rights:
                return INVALID_DATA
            session['callback'] = callback
            session['message_id'] = struct.unpack_from('<i', data, 24)[0]
            self.send_notification(session)
            return self.status(destination, local, message_id)
        if message_id == CONFIG_GET and bits == 0x80001513:
            values = self.ool_request(data, 1)
            if values is None:
                return INVALID_DATA
            try:
                key = values[0].decode('utf-8')
            except UnicodeDecodeError:
                return INVALID_DATA
            value = self.value(key)
            return self.value_reply(destination, local, message_id, value)
        if message_id == CONFIG_GET_MULTIPLE and bits == 0x80001513:
            values = self.ool_request(data, 2)
            if values is None:
                return INVALID_DATA
            try:
                keys = tuple(plistlib.loads(value) if value else [] for value in values)
            except (ValueError, TypeError):
                return INVALID_DATA
            if any(not isinstance(group, list) or not all(isinstance(key, str) for key in group)
                   for group in keys):
                return INVALID_DATA
            try:
                matches = set(keys[0])
                for pattern in keys[1]:
                    compiled = re.compile(pattern)
                    matches.update(key for key in self.network_keys() if compiled.search(key))
            except re.error:
                return INVALID_DATA
            serialized = {key: plistlib.dumps(value, fmt=plistlib.FMT_BINARY)
                          for key in matches if (value := self.value(key)) is not None}
            return self.multiple_reply(destination, local, message_id, serialized)
        if message_id == CONFIG_NOTIFY_CHANGES and bits == 0x1513 and not data:
            changed = sorted(session['pending'])
            result = self.multiple_reply(destination, local, message_id, changed)
            if result == 0:
                session['pending'].clear()
                session['queued'] = False
            return result
        if message_id == CONFIG_NOTIFY_CANCEL and bits == 0x1513 and not data:
            session['callback'] = None
            session['queued'] = False
            return self.status(destination, local, message_id)
        if message_id == CONFIG_CLOSE and bits == 0x1513 and not data:
            del self.sessions[port]
            return self.status(destination, local, message_id)
        return self.error(destination, local, message_id, -303)

    def pump(self):
        connected = (self.wifi.powered and self.wifi.joined
                     and not self.wifi.pending_joins and not self.wifi.pending_links)
        state = (self.wifi.powered, connected)
        if state != self.network_state:
            self.network_state = state
            self.runtime.log(f'configd network state powered={state[0]} connected={state[1]}')
            changed = self.network_keys()
            for session in self.sessions.values():
                keys, patterns = session['keys']
                for key in changed:
                    legacy_airport_watch = ('State:/Network/Interface/[^/]+/AirPort' in keys
                                            and key == 'State:/Network/Interface/en0/AirPort')
                    if key in keys or legacy_airport_watch or any(re.search(pattern, key) for pattern in patterns):
                        session['pending'].add(key)
        for session in self.sessions.values():
            self.send_notification(session)

    def send_notification(self, session):
        callback = session['callback']
        if not callback or not session['pending'] or session['queued']:
            return
        mailbox = self.runtime.receive_rights.get(callback)
        if mailbox is None or len(mailbox.messages) >= mailbox.queue_limit:
            return
        header = HEADER.pack(0x1100, HEADER.size, 0, callback, 0,
                             session.get('message_id', 0))
        self.runtime.enqueue_mach_message(mailbox, header, kernel=True)
        session['queued'] = True
        self.runtime.log(f'configd notified {len(session["pending"])} network keys')

    def ool_request(self, data, count):
        expected = 4 + count * OOL.size + len(NDR) + count * 4
        if len(data) != expected or struct.unpack_from('<I', data)[0] != count:
            return None
        if data[4 + count * OOL.size:4 + count * OOL.size + 8] != NDR:
            return None
        lengths = struct.unpack_from(f'<{count}I', data, 4 + count * OOL.size + 8)
        values = []
        for index, declared in enumerate(lengths):
            address, size, deallocate, copy, _, kind = OOL.unpack_from(data, 4 + index * OOL.size)
            if kind != 1 or copy != 1 or deallocate > 1 or size != declared or size > 65536:
                return None
            if not size:
                values.append(b'')
                continue
            try:
                values.append(bytes(self.runtime.cpu.mem_read(address, size)))
            except UcError:
                return None
        return values

    def value(self, key):
        if key == 'State:/Network/Interface':
            return {'Interfaces': ['en0', 'lo0']}
        if key == 'Setup:/Network/Service/PortQuarry/Interface':
            return {'DeviceName': 'en0', 'Hardware': 'AirPort', 'Type': 'Ethernet'}
        if key == 'Setup:/Network/Service/PortQuarry/IPv4':
            return {'ConfigMethod': 'DHCP'}
        address = {'Addresses': ['192.0.2.2'], 'SubnetMasks': ['255.255.255.0'],
                   'Router': '192.0.2.1', 'InterfaceName': 'en0',
                   'ARPResolvedHardwareAddress': '02:50:51:00:00:01'}
        if not self.wifi.powered or not self.wifi.joined:
            return None
        if key == 'State:/Network/Interface/en0/IPv4':
            return address
        if key == 'State:/Network/Interface/en0/AirPort':
            return HOST_NETWORK
        if key == 'State:/Network/Global/IPv4':
            return {'PrimaryInterface': 'en0', 'PrimaryService': 'PortQuarry',
                    'Router': '192.0.2.1'}
        if key == 'State:/Network/Service/PortQuarry/IPv4':
            return address
        return None

    @staticmethod
    def network_keys():
        return ('State:/Network/Interface', 'State:/Network/Global/IPv4',
                'State:/Network/Interface/en0/AirPort',
                'State:/Network/Interface/en0/IPv4',
                'State:/Network/Service/PortQuarry/IPv4')

    def out_of_line(self, value):
        encoded = plistlib.dumps(value, fmt=plistlib.FMT_BINARY)
        address = self.runtime.map_anonymous(len(encoded), UC_PROT_READ | UC_PROT_WRITE)
        self.runtime.cpu.mem_write(address, encoded)
        return OOL.pack(address, len(encoded), 1, 1, 0, 1), len(encoded)

    def value_reply(self, destination, local, message_id, value):
        if value is None:
            descriptor, length, status = OOL.pack(0, 0, 1, 1, 0, 1), 0, NO_KEY
        else:
            try:
                descriptor, length = self.out_of_line(value)
            except OSError:
                return SEND_NO_BUFFER
            status = 0
        body = struct.pack('<I', 1) + descriptor + NDR + struct.pack('<III', length, 0, status)
        return self.reply(destination, local, message_id, body, complex=True)

    def multiple_reply(self, destination, local, message_id, value):
        try:
            descriptor, length = self.out_of_line(value)
        except OSError:
            return SEND_NO_BUFFER
        body = struct.pack('<I', 1) + descriptor + NDR + struct.pack('<II', length, 0)
        return self.reply(destination, local, message_id, body, complex=True)

    def status(self, destination, local, message_id):
        return self.reply(destination, local, message_id, NDR + struct.pack('<ii', 0, 0))

    def error(self, destination, local, message_id, error):
        return self.reply(destination, local, message_id, NDR + struct.pack('<i', error))

    def reply(self, destination, local, message_id, body, *, complex=False):
        bits = 0x80001200 if complex else 0x1200
        header = HEADER.pack(bits, HEADER.size + len(body), 0, local, 0, message_id + 100)
        self.runtime.enqueue_mach_message(destination, header + body, kernel=True)
        return 0
