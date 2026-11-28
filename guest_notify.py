"""The Darwin 11 libnotify protocol in the guest's Mach namespace."""
import struct
from dataclasses import dataclass


NOTIFY_SERVICE = b'com.apple.system.notification_center'
NOTIFY_BASE = 78_945_668
NDR = b'\0\0\0\0\1\0\0\0'
INVALID_NAME = 1
INVALID_TOKEN = 2
INVALID_PORT = 3


@dataclass
class Subscription:
    name: bytes
    port: int = 0
    token: int = 0
    changed: bool = True


class GuestNotify:
    def __init__(self, on_post=None):
        self.next_id = 1
        self.subscriptions = {}
        self.states = {}
        self.on_post = on_post

    def remove_port(self, port):
        self.subscriptions = {key: item for key, item in self.subscriptions.items() if item.port != port}

    def publish(self, name, post, trace):
        if name in self.states:
            trace(f'notify published state {name!r} = {self.states[name]}')
        for item in self.subscriptions.values():
            if item.name == name:
                item.changed = True
                if item.port:
                    post(item.port, item.token)
        if self.on_post is not None:
            self.on_post(name)

    def request(self, identifier, body, read, ports, post, trace):
        operation = identifier - NOTIFY_BASE
        if operation in (0, 1, 2, 5):
            return self.named_request(operation, body, read, ports, post, trace)
        if operation in (11, 12, 13, 14):
            required = 20 if operation == 14 else 12
            if len(body) != required or body[:8] != NDR:
                return None
            client, = struct.unpack_from('<I', body, 8)
            item = self.subscriptions.get(client)
            status = 0 if item is not None else INVALID_TOKEN
            if operation == 12:  # check
                changed = 0
                if item is not None:
                    changed = int(item.changed)
                    item.changed = False
                return NDR + struct.pack('<3I', 0, changed, status)
            if operation == 13:  # get_state
                value = self.states.get(item.name, 0) if item is not None else 0
                return NDR + struct.pack('<IQI', 0, value, status)
            if item is not None:
                if operation == 11:
                    del self.subscriptions[client]
                else:
                    self.states[item.name], = struct.unpack_from('<Q', body, 12)
            return NDR + struct.pack('<2I', 0, status)
        return NDR + struct.pack('<i', -303)  # MIG_BAD_ID

    def named_request(self, operation, body, read, ports, post, trace):
        has_port = operation == 5
        ndr_offset = 28 if has_port else 16
        if len(body) != (44 if has_port else 28) or body[ndr_offset:ndr_offset + 8] != NDR:
            return None
        descriptor_count, address, length = struct.unpack_from('<3I', body)
        if descriptor_count != (2 if has_port else 1) or body[15] != 1:
            return None
        declared, = struct.unpack_from('<I', body, ndr_offset + 8)
        name = bytes(read(address, length)).partition(b'\0')[0] if 0 < length == declared <= 512 else b''
        port = 0
        token = 0
        if has_port:
            port, = struct.unpack_from('<I', body, 16)
            token, = struct.unpack_from('<i', body, ndr_offset + 12)
        status = INVALID_NAME if not name else INVALID_PORT if has_port and port not in ports else 0
        trace(f'notify operation {operation}, name={name!r}, port=0x{port:x}')
        if operation == 0:
            if not status:
                self.publish(name, post, trace)
            return NDR + struct.pack('<2I', 0, status)
        client = 0
        if not status:
            client = self.next_id
            self.next_id += 1
            self.subscriptions[client] = Subscription(name, port, token)
        if operation == 2:  # register_check, using RPC rather than a check-count slot.
            return NDR + struct.pack('<Iii2I', 0, -1, -1, client, status)
        return NDR + struct.pack('<3I', 0, client, status)
