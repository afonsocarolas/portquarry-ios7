"""Check the observed ARMv7 IOKit display query layouts."""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mobile_display import IO_BAD_ARGUMENT, IO_NOT_SUPPORTED, NDR, MobileDisplay


def call(selector, words, data=b''):
    return (NDR + struct.pack('<3I', selector, 0, len(data)) + data + bytes(-len(data) % 4)
            + bytes(16) + struct.pack('<2I', 0, words) + bytes(16))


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

print('PASS: iPhone 4 display queries and frame swaps use the ARMv7 IOKit ABI')
