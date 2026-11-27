"""Check the observed ARMv7 IOKit display query layouts."""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mobile_display import IO_BAD_ARGUMENT, IO_NOT_SUPPORTED, NDR, MobileDisplay


def call(selector, words, byte_count=0):
    return NDR + struct.pack('<13I', selector, 0, 0, 0, 0, 0, 0, byte_count, words, 0, 0, 0, 0)


display = MobileDisplay()
trace = lambda message: None
assert display.matches(b'<dict><key>IOProviderClass</key><string>AppleM2CLCD</string></dict>')
assert not display.matches(b'<dict><key>IOProviderClass</key><string>AppleWirelessDisplay</string></dict>')
reply = display.call(call(8, 2), trace)
assert reply[:8] == NDR
assert struct.unpack('<3I2QQ', reply[8:]) == (0, 0, 2, 640, 960, 0)
assert display.call(call(8, 1), trace) == NDR + struct.pack('<I', IO_BAD_ARGUMENT)
assert display.call(call(3, 1), trace) == NDR + struct.pack('<I', IO_NOT_SUPPORTED)

print('PASS: iPhone 4 display queries use the ARMv7 IOKit ABI')
