"""Check the observed ARMv7 IOKit display query layouts."""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guest_surfaces import BGRA, GuestSurfaces, Surface
from mobile_display import IO_ASYNC_COMPLETION_32, IO_BAD_ARGUMENT, IO_NOT_SUPPORTED, NDR, VSYNC_INTERVAL_NS, MobileDisplay


def call(selector, words, data=b'', *, bytes_out=0, scalars=()):
    return (NDR + struct.pack(f'<2I{len(scalars)}QI', selector, len(scalars), *scalars, len(data))
            + data + bytes(-len(data) % 4)
            + bytes(16) + struct.pack('<2I', bytes_out, words) + bytes(16))


display = MobileDisplay()
trace = lambda message: None
assert display.matches(b'<dict><key>IOProviderClass</key><string>AppleM2CLCD</string></dict>')
assert not display.matches(b'<dict><key>IOProviderClass</key><string>AppleWirelessDisplay</string></dict>')
reply = display.call(call(8, 2), trace)
assert reply[:8] == NDR
assert struct.unpack('<3I2QQ', reply[8:]) == (0, 0, 2, 640, 960, 0)
assert display.call(call(8, 1), trace) == NDR + struct.pack('<I', IO_BAD_ARGUMENT)
assert display.call(call(3, 1), trace) == NDR + struct.pack('<I', IO_NOT_SUPPORTED)

presented = []


def present(ids):
    presented.append(ids)
    return True


display = MobileDisplay(lambda: 1, present)
reply = display.call(call(4, 1), trace)
assert struct.unpack('<3I2Q', reply[8:]) == (0, 0, 1, 1, 0)
swap = bytearray(0xd8)
struct.pack_into('<4I', swap, 0, 2, 12, 15, 16)
struct.pack_into('<2I', swap, 0xb8, 5, 5)
assert display.call(call(5, 0, swap), trace) == NDR + struct.pack('<I', IO_NOT_SUPPORTED)
assert not presented
struct.pack_into('<I', swap, 0, 1)
assert display.call(call(5, 0, swap), trace) == NDR + bytes(20)
assert presented == [(12, 16)]

display = MobileDisplay(vsync=True)
connection, receiver = 0x337, 0x33b
registration = struct.pack('<IIIHBB8sII', 1, receiver, 0x01234567, 0, 20, 0, NDR, 0, 0)
invalid = NDR + struct.pack('<I', IO_BAD_ARGUMENT)
assert display.notification_port(connection, registration, lambda _: False) == invalid
assert display.notification_port(connection, registration, lambda port: port == receiver) == NDR + bytes(4)
callback, refcon = 0x37484f3d, 0x5050a000
enable = call(9, 0, scalars=(callback, refcon))
assert display.call(enable, trace, connection=connection + 4) == invalid
assert display.call(enable, trace, connection=connection) == NDR + bytes(20)
deadline = display.vsync[connection].deadline
frames = []
assert list(display.refresh_deadlines()) == [deadline / 1_000_000_000]
display.refresh(deadline - 1, lambda *frame: frames.append(frame) or True)
assert not frames
now = deadline + VSYNC_INTERVAL_NS * 4 + 7
display.refresh(now, lambda *frame: frames.append(frame) or True)
assert len(frames) == 1 and frames[0][0] == receiver
assert struct.unpack('<11I3Q', frames[0][1]) == (
    28, IO_ASYNC_COMPLETION_32, receiver, callback, refcon, 0, 0, 0, 0, 0, 0,
    (now - 7) // VSYNC_INTERVAL_NS, now - 7, VSYNC_INTERVAL_NS,
)
assert display.call(call(9, 0, scalars=(0, 0)), trace, connection=connection) == NDR + bytes(20)
assert not list(display.refresh_deadlines())
display.refresh(now + VSYNC_INTERVAL_NS, lambda *_: sys.exit('disabled display emitted a tick'))
display.call(enable, trace, connection=connection)
display.refresh(display.vsync[connection].deadline, lambda *_: False)
assert not display.vsync

surface = Surface(9, 0x50507000, 2457600, 640, 960, 2560, 4, BGRA, 0x50760000)
old = surface.client_info()
assert len(old) == 0x540 and struct.unpack_from('<3I', old, 0) == (surface.address, 0, 9)
wide = surface.client_info(wide_addresses=True)
assert len(wide) == 0x548
assert struct.unpack_from('<2Q7I', wide, 0) == (
    surface.address, surface.shared_info, 9, 2457600, 640, 960, 2560, 0, BGRA,
)
assert struct.unpack_from('<H2B', wide, 0x38) == (4, 1, 1)

owner = 0x10b
open_body = struct.pack('<IIIHBB', 2, owner, 0, 0, 19, 0) + struct.pack('<II4B', 0, 0, 0, 0, 0, 1)
open_body += NDR + struct.pack('<I', surface.identifier) + NDR + bytes(4)
assert MobileDisplay.open_type(open_body, owner) == surface.identifier
assert MobileDisplay.open_type(open_body, owner + 4) is None

surfaces = GuestSurfaces(None, None, wide_addresses=True)
surfaces.surfaces[surface.identifier] = surface
shared = surfaces.export_port(surface.identifier)
assert shared is not None
assert surfaces.export_port(0) is None
assert shared.call(call(0, 0, bytes_out=len(wide)), trace) == (
    NDR + struct.pack('<2I', 0, len(wide)) + wide + bytes(12)
)

print('PASS: iPhone 4 display queries, VSync notifications, frame swaps, and IOSurface ports use the ARMv7 IOKit ABI')
