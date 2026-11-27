"""Check the original iOS 6 Photos XPC preflight and its synchronous reply."""
import struct
import sys
from pathlib import Path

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
