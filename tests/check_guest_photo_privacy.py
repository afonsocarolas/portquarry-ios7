"""Check the original iOS 6 Photos preflight and scoped database write query."""
import errno
import struct
import sys
from pathlib import Path

from unicorn import UC_PROT_ALL, UC_PROT_READ, UC_PROT_WRITE

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator, MACH_SEND, MACH_SEND_INVALID_DATA, MSG_HEADER
from guest_installation import XPC_CONNECT, XPC_MESSAGE
from guest_photo_privacy import GuestPhotoPrivacy, PHOTOS_EXECUTABLES, entitled_to_guest_photos


REQUEST = bytes.fromhex(
    '214350580300000000f000007800000004000000'
    '707265666c696768740000000020000001000000'
    '66756e6374696f6e0000000000900000110000005443434163636573735265717565737400000000'
    '7461726765745f746f6b656e0000000000100000'
    '736572766963650000900000120000006b5443435365727669636550686f746f73000000'
)
APPROVED = bytes.fromhex('214350580300000000f000001400000001000000726573756c7400000020000001000000')
DENIED = APPROVED[:-4] + bytes(4)

runtime = Emulator()
service = runtime.allocate_port()
runtime.photo_privacy = GuestPhotoPrivacy(service)
channel = runtime.allocate_receive_right()
receiver = runtime.allocate_receive_right()
reply_port = runtime.allocate_receive_right()
runtime.send_rights[service] = runtime.send_rights[channel] = 1


def send(bits, remote, local, message_id, body):
    header = MSG_HEADER.pack(bits, MSG_HEADER.size + len(body), remote, local, 0, message_id)
    return runtime.send_mach_message(header + body, MACH_SEND)


descriptors = struct.pack('<IIIHBBIIHBB', 2, channel, 0, 0, 16, 0, receiver, 0, 0, 20, 0)
assert send(0x80000013, service, 0, XPC_CONNECT, descriptors) == 0
port = runtime.receive_rights[reply_port]
for request, response in ((REQUEST, APPROVED), (REQUEST.replace(b'Photos', b'Camera'), DENIED)):
    assert send(0x1513, channel, reply_port, XPC_MESSAGE, request) == 0
    _, reply, _ = port.messages.popleft()
    assert MSG_HEADER.unpack_from(reply) == (0x1200, len(reply), 0, reply_port, 0, 0x20000000)
    assert reply[MSG_HEADER.size:] == response
assert send(0x1513, channel, reply_port, XPC_MESSAGE, REQUEST[:-4]) == MACH_SEND_INVALID_DATA
assert not port.messages
assert all(not entitled_to_guest_photos(path, b'changed executable') for path in PHOTOS_EXECUTABLES)
print('PASS: only the scoped Photos preflight receives a positive synchronous XPC reply')

cpu = runtime.cpu
cpu.mem_map(0x1000, 0x1000, UC_PROT_ALL)
cpu.mem_map(0x2000, 0x1000, UC_PROT_ALL)
cpu.mem_write(0x2000, b'\x99' * 8)
cpu.mem_protect(0x2000, 0x1000, UC_PROT_READ)
policy, operation, database = 0x1100, 0x1200, 0x1300
request, decision = 0x1400, 0x1430
cpu.mem_write(policy, b'Sandbox\0')
cpu.mem_write(operation, b'file-write-data\0')
path = b'/var/mobile/Media/PhotoData/Photos.sqlite'
cpu.mem_write(database, path + b'\0')
native_arguments = (decision, runtime.pid, operation, 1, database, 1)


def check_write(fields, *, address=request, operation_number=2):
    cpu.mem_write(address, struct.pack('<Qq4Q', *fields))
    return runtime.bsd(381, [policy, operation_number, address])


cpu.mem_write(decision, b'\xff' * 8)
assert check_write(native_arguments) == (errno.ENOSYS, True)  # Photos preflight capacity alone is insufficient.
runtime.photo_privacy = GuestPhotoPrivacy(service, assetsd=True)
for malformed in (
    (decision, runtime.pid + 1, operation, 1, database, 1),
    (decision, runtime.pid, operation, 0, database, 1),
    (decision, runtime.pid, operation, 1, database, 2),
    (decision + 8, runtime.pid, operation, 1, database, 1),
    (decision, runtime.pid, 1 << 32, 1, database, 1),
    (decision, runtime.pid, operation, 1, 0x3000, 1),
):
    assert check_write(malformed) == (errno.ENOSYS, True)
assert runtime.bsd(381, [policy, 2, 0x3000]) == (errno.ENOSYS, True)
assert check_write(native_arguments, operation_number=1) == (errno.ENOSYS, True)
for unrelated in (path + b'-wal', path + b'.aside', b'/private' + path, b'/AppleInternal'):
    cpu.mem_write(database, unrelated + b'\0')
    assert check_write(native_arguments) == (errno.ENOSYS, True)
cpu.mem_write(database, path + b'\0')
cpu.mem_write(operation, b'file-read-data\0')
assert check_write(native_arguments) == (errno.ENOSYS, True)
cpu.mem_write(operation, b'file-write-data\0')
assert cpu.mem_read(decision, 8) == b'\xff' * 8
assert check_write((0x2000, *native_arguments[1:]), address=0x1fd0) == (errno.EFAULT, True)
assert cpu.mem_read(0x2000, 8) == b'\x99' * 8
assert check_write(native_arguments) == (0, False)
assert cpu.mem_read(decision, 8) == bytes(8)
print('PASS: only the verified stock assetsd query allows its isolated Photos database write')

cpu.mem_map(0x3000, 0x1000, UC_PROT_WRITE)
attributes = 0x1fd0
cpu_policy = [1, 10, 4, 3, attributes, runtime.pid, 0]
for parameters in ((5, 100, 120, 0), (5, 0xfe, 0, 0)):
    record = struct.pack('<IIQQ', *parameters)
    cpu.mem_write(attributes, record)
    assert runtime.bsd(323, cpu_policy) == (errno.ENOTSUP, True)
    assert bytes(cpu.mem_read(attributes, len(record))) == record
assert runtime.bsd(100, [3, 0]) == (0, False)
assert runtime.bsd(323, [*cpu_policy[:5], runtime.pid + 1, 0]) == (errno.ESRCH, True)
for unreadable in (0, 0x3000, 0x2ff8, 0x4000):
    assert runtime.bsd(323, [*cpu_policy[:4], unreadable, runtime.pid, 0]) == (errno.EFAULT, True)
cpu.mem_write(attributes, struct.pack('<IIQQ', 6, 100, 120, 0))
assert runtime.bsd(323, cpu_policy) == (errno.EINVAL, True)
print('PASS: the stock Photos CPU monitor requests return ENOTSUP without changing guest priority')
