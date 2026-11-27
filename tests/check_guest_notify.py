"""Check the old Darwin notify registration and delivery messages."""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guest_notify import GuestNotify, NDR, NOTIFY_BASE


notify = GuestNotify()
name = b'com.portquarry.probe\0'
destination = 0x205
sent = []
payload = struct.pack('<I', 2) + struct.pack('<II4B', 0x50000000, len(name), 0, 1, 0, 1)
port = struct.pack('<IIHBB', destination, 0, 0, 17, 0)
args = (lambda address, size: name[:size], {destination}, lambda *values: sent.append(values), lambda msg: None)
answer = notify.request(NOTIFY_BASE + 5, payload + port + NDR + struct.pack('<II', len(name), 42), *args)
assert answer == NDR + struct.pack('<3I', 0, 1, 0)
post = struct.pack('<I', 1) + payload[4:] + NDR + struct.pack('<I', len(name))
assert notify.request(NOTIFY_BASE, post, *args) == NDR + bytes(8)
assert sent == [(destination, 42)]
notify.remove_port(destination)
assert notify.request(NOTIFY_BASE, post, *args) == NDR + bytes(8)
assert sent == [(destination, 42)]

print('PASS: Darwin notify registration and guest Mach delivery')
