"""Exercise a captured iOS 6 ARM32 vm_remap request through the Mach dispatcher."""

import struct
import sys
from pathlib import Path

from unicorn import UC_PROT_ALL, UC_PROT_READ

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator, MACH_SEND, MACH_SEND_INVALID_DATA, MSG_HEADER, NDR, TASK_PORT


# Original assetsd sends a fixed 4 KiB page copy during singleton repair.
REQUEST = bytes.fromhex(
    '131500808b292d360b0100004f02000000000050e60e0000'
    '010000000b0100000020000000001300'
    '0000000001000000'
    '00d0e853001000000000000000000000005001310100000000000000'
)
SOURCE = 0x31015000
TARGET = 0x53e8d000
PAGE_SIZE = 0x1000
runtime = Emulator()
cpu = runtime.cpu
reply_port = runtime.allocate_receive_right()
messages = runtime.receive_rights[reply_port].messages


def send(message):
    data = bytearray(message)
    struct.pack_into('<I', data, 12, reply_port)
    return runtime.send_mach_message(bytes(data), MACH_SEND)


cpu.mem_map(SOURCE, PAGE_SIZE, UC_PROT_ALL)
content = b'native guest page' + bytes(PAGE_SIZE - len(b'native guest page'))
cpu.mem_write(SOURCE, content)
cpu.mem_protect(SOURCE, PAGE_SIZE, UC_PROT_READ)
assert len(REQUEST) == 76
assert send(REQUEST) == 0
_, reply, _ = messages.popleft()
assert MSG_HEADER.unpack_from(reply) == (0x1200, 48, 0, reply_port, 0, 3914)
assert reply[MSG_HEADER.size:] == NDR + struct.pack('<4I', 0, TARGET, UC_PROT_READ, UC_PROT_ALL)
assert bytes(cpu.mem_read(TARGET, PAGE_SIZE)) == content
cpu.mem_write(SOURCE, b'X')
assert bytes(cpu.mem_read(TARGET, 1)) == b'n'

assert send(REQUEST) == 0  # No overwrite flag, so a second fixed request cannot replace the mapping.
_, reply, _ = messages.popleft()
assert reply[MSG_HEADER.size:] == NDR + struct.pack('<I', 3)  # KERN_NO_SPACE
assert bytes(cpu.mem_read(TARGET, PAGE_SIZE)) == content

foreign = bytearray(REQUEST)
struct.pack_into('<I', foreign, MSG_HEADER.size + 4, TASK_PORT + 4)
assert send(foreign) == 0
_, reply, _ = messages.popleft()
assert reply[MSG_HEADER.size:] == NDR + struct.pack('<I', 4)  # KERN_INVALID_ARGUMENT
assert send(REQUEST[:-4]) == MACH_SEND_INVALID_DATA
assert not messages

other_target = TARGET + PAGE_SIZE
wide_body = struct.pack('<IIIHBB8s3QIQ2I', 1, TASK_PORT, 0, 0, 19, 0, NDR,
                        other_target, PAGE_SIZE, 0, 0, SOURCE, 1, 0)
wide_message = MSG_HEADER.pack(0x80001513, MSG_HEADER.size + len(wide_body), TASK_PORT, reply_port, 0, 4813)
assert send(wide_message + wide_body) == 0
_, reply, _ = messages.popleft()
assert MSG_HEADER.unpack_from(reply) == (0x1200, 52, 0, reply_port, 0, 4913)
assert reply[MSG_HEADER.size:] == NDR + struct.pack('<IQ2I', 0, other_target, UC_PROT_READ, UC_PROT_ALL)
assert bytes(cpu.mem_read(other_target, 1)) == b'X'

print('PASS: stock ARM32 vm_remap copies an isolated guest page and preserves the 64-bit reply ABI')

shared, error = runtime.bsd(197, [0, PAGE_SIZE, UC_PROT_ALL, 0x1001, 0xffffffff, 0, 0])
assert not error
cpu.mem_write(shared, b'wallpaper buffer')
assert bytes(cpu.mem_read(shared, 16)) == b'wallpaper buffer'
print('PASS: anonymous shared mappings provide writable guest wallpaper buffers')
