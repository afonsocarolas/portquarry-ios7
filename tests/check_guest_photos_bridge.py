"""Check the isolated two-task Gatekeeper relay without executing guest instructions."""

import hashlib
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator, MACH_SEND, MACH_SEND_INVALID_DATA, MACH_SEND_INVALID_DEST, MACH_SEND_INVALID_REPLY
from emulate import MSG_HEADER, MachPort
from firmware_profile import IOS5, IOS6
from guest_installation import XPC_CONNECT, XPC_DICTIONARY, XPC_MAGIC, XPC_MESSAGE, XPC_OBJECT_HEADER, XPC_VERSION
from guest_photo_privacy import ASSETSD_PATH, PHOTOS_EXECUTABLES, XPC_REPLY
from guest_photos_bridge import ASSETSD_SERVICES, GATEKEEPER_SERVICE, PHOTOS_PATH, GuestPhotosBridge


CONNECT = struct.Struct('<IIIHBBIIHBB')


def stock_fixture(root, path, data):
    host_path = root / path.lstrip('/')
    host_path.parent.mkdir(parents=True)
    host_path.write_bytes(data)
    return SimpleNamespace(path=host_path, data=data)


def message(bits, remote, local, identifier, body=b''):
    return MSG_HEADER.pack(bits, MSG_HEADER.size + len(body), remote, local, 0, identifier) + body


def inline(operation=None):
    payload = b'operation\0\0\0' + struct.pack('<IQ', 0x3000, operation) if operation is not None else b''
    return XPC_OBJECT_HEADER.pack(XPC_MAGIC, XPC_VERSION, XPC_DICTIONARY, 4 + len(payload), bool(payload)) + payload


def take(runtime, name):
    port = runtime.receive_rights[name]
    _, data, kernel = port.messages[0]
    runtime.dequeue_mach_message(port, data)
    return data, kernel


def assert_invalid(call):
    try:
        call()
    except ValueError:
        return
    raise AssertionError('accepted an invalid Photos bridge participant')


with TemporaryDirectory(prefix='portquarry-photos-bridge-test-') as temporary:
    root = Path(temporary)
    daemon_image = stock_fixture(root, ASSETSD_PATH, b'fixture assetsd')
    photos_image = stock_fixture(root, PHOTOS_PATH, b'fixture MobileSlideShow')
    daemon, photos = Emulator(root=root, pid=43), Emulator(root=root, pid=42)
    daemon.firmware = photos.firmware = IOS6
    daemon.process_path = ASSETSD_PATH.encode() + b'\0'
    photos.process_path = PHOTOS_PATH.encode() + b'\0'
    with patch.dict(PHOTOS_EXECUTABLES, {
        daemon.process_path: hashlib.sha256(daemon_image.data).hexdigest(),
        photos.process_path: hashlib.sha256(photos_image.data).hexdigest(),
    }):
        bridge = GuestPhotosBridge()
        assert_invalid(lambda: bridge.attach_photos(photos, photos_image))
        daemon.firmware = IOS5
        assert_invalid(lambda: bridge.attach_assetsd(daemon, daemon_image))
        daemon.firmware = IOS6
        assert_invalid(lambda: bridge.attach_assetsd(daemon, SimpleNamespace(path=daemon_image.path, data=b'altered')))
        assert_invalid(lambda: bridge.attach_assetsd(daemon, SimpleNamespace(path=photos_image.path, data=daemon_image.data)))
        bridge.attach_assetsd(daemon, daemon_image)
        for service in ASSETSD_SERVICES[:-1]:
            daemon.bootstrap_services[service] = daemon.allocate_receive_right()
        bridge.pump(daemon)
        assert not bridge.ready.is_set()
        daemon.bootstrap_services[ASSETSD_SERVICES[-1]] = daemon.allocate_receive_right()
        bridge.pump(daemon)
        assert bridge.ready.is_set()
        bridge.attach_photos(photos, photos_image)

    listener = daemon.bootstrap_services[GATEKEEPER_SERVICE]
    proxy = photos.bootstrap_services[GATEKEEPER_SERVICE]
    assert listener == proxy  # Numeric names are independent per Mach namespace.
    assert daemon.send_rights[listener] == 1
    photos.send_rights[proxy] = 1  # Acquired by the app's normal bootstrap lookup.
    outgoing, callback = photos.allocate_receive_right(), photos.allocate_receive_right()
    photos.send_rights[outgoing] = 1
    connect = CONNECT.pack(2, outgoing, 0, 0, 16, 0, callback, 0, 0, 20, 0)
    connect_message = message(0x80000013, proxy, 0, XPC_CONNECT, connect)
    assert bridge.send(daemon, connect_message, MACH_SEND) is None
    assert bridge.send(photos, connect_message, 0) is None
    wrong_size = MSG_HEADER.pack(0x80000013, 28, proxy, 0, 0, XPC_CONNECT)
    assert bridge.send(photos, wrong_size + connect, MACH_SEND) == MACH_SEND_INVALID_DATA
    assert bridge.send(photos, message(0x80000013, proxy, 0, XPC_CONNECT, connect[:-4]), MACH_SEND) == MACH_SEND_INVALID_DATA
    assert outgoing not in photos.transferred_receivers
    assert bridge.send(photos, connect_message, MACH_SEND) == 0
    assert bridge.send(photos, connect_message, MACH_SEND) == MACH_SEND_INVALID_DATA
    bridge.pump(daemon)
    native_connect, kernel = take(daemon, listener)
    assert not kernel
    right = CONNECT.unpack_from(native_connect, MSG_HEADER.size)
    native_requests, native_callbacks = right[1], right[6]
    assert (right[0], right[4], right[9]) == (2, 16, 17)
    assert bridge.sender_pid(daemon, native_connect) == photos.pid
    assert bridge.sender_pid(photos, native_connect) is None
    assert bridge.sender_pid(daemon, bytes(bytearray(native_connect))) is None
    bridge.forget_message(daemon, native_connect)
    assert bridge.sender_pid(daemon, native_connect) is None

    reply = photos.allocate_receive_right()

    def queue_request(number, endpoint=reply):
        data = message(0x1513 if endpoint else 0x13, outgoing, endpoint, XPC_MESSAGE, inline(number))
        assert bridge.send(photos, data, MACH_SEND) == 0

    def native_reply(request, *, identifier=XPC_REPLY):
        _, _, right, _, _, _ = MSG_HEADER.unpack_from(request)
        assert right in daemon.send_once
        data = message(0x12, right, 0, identifier, inline(760))
        assert daemon.send_local_mach(data, 0x12, right, 0, identifier, MACH_SEND) == 0
        assert right not in daemon.send_once

    assert bridge.send(photos, message(0x1513, outgoing, outgoing, XPC_MESSAGE, inline(9)),
                       MACH_SEND) == MACH_SEND_INVALID_REPLY
    assert bridge.send(photos, message(0x1513, outgoing, reply, XPC_MESSAGE, b'bad'),
                       MACH_SEND) == MACH_SEND_INVALID_DATA
    queue_request(9)
    bridge.pump(daemon)
    request, kernel = take(daemon, native_requests)
    assert not kernel and request[MSG_HEADER.size:] == inline(9)
    assert bridge.sender_pid(daemon, request) == photos.pid
    bridge.forget_message(daemon, request)
    native_reply(request)
    bridge.pump(daemon)
    bridge.pump(photos)
    actual, kernel = take(photos, reply)
    assert not kernel
    assert MSG_HEADER.unpack_from(actual) == (0x1200, len(actual), 0, reply, 0, XPC_REPLY)
    assert actual[MSG_HEADER.size:] == inline(760)
    assert bridge.sender_pid(photos, actual) == daemon.pid
    assert bridge.sender_pid(daemon, actual) is None
    bridge.forget_message(photos, actual)

    # Even a reused local name cannot receive a reply promised to a destroyed right.
    queue_request(12)
    bridge.pump(daemon)
    old_request, _ = take(daemon, native_requests)
    assert photos.destroy_port(reply) == 0
    photos.receive_rights[reply] = MachPort()
    native_reply(old_request)
    bridge.pump(daemon)
    bridge.pump(photos)
    assert not photos.receive_rights[reply].messages

    mailbox = daemon.receive_rights[native_requests]
    mailbox.queue_limit = 1
    queue_request(51, 0)
    queue_request(19, 0)
    bridge.pump(daemon)
    first, _ = take(daemon, native_requests)
    assert MSG_HEADER.unpack_from(first)[2] == 0 and first[MSG_HEADER.size:] == inline(51)
    bridge.pump(daemon)
    second, _ = take(daemon, native_requests)
    assert MSG_HEADER.unpack_from(second)[2] == 0 and second[MSG_HEADER.size:] == inline(19)
    assert not photos.receive_rights[reply].messages

    native_event = message(0x13, native_callbacks, 0, XPC_MESSAGE, inline(15))
    assert daemon.send_local_mach(native_event, 0x13, native_callbacks, 0, XPC_MESSAGE, MACH_SEND) == 0
    bridge.pump(daemon)
    bridge.pump(photos)
    event, kernel = take(photos, callback)
    assert not kernel and event[MSG_HEADER.size:] == inline(15)
    assert bridge.sender_pid(photos, event) == daemon.pid
    assert photos.destroy_port(callback) == 0
    bridge.port_closed(photos, callback)
    assert bridge.sender_pid(photos, event) is None

    # Reconnect after closing the application callback.
    outgoing, callback = photos.allocate_receive_right(), photos.allocate_receive_right()
    photos.send_rights[outgoing] = 1
    connect = CONNECT.pack(2, outgoing, 0, 0, 16, 0, callback, 0, 0, 20, 0)
    assert bridge.send(photos, message(0x80000013, proxy, 0, XPC_CONNECT, connect), MACH_SEND) == 0
    queue_request(33)
    bridge.pump(daemon)
    native_connect, _ = take(daemon, listener)
    fresh_request = CONNECT.unpack_from(native_connect, MSG_HEADER.size)[1]
    request, _ = take(daemon, fresh_request)
    # A native transport failure wakes a still-valid original reply right.
    native_reply(request, identifier=0x234)
    bridge.pump(daemon)
    bridge.pump(photos)
    death, kernel = take(photos, reply)
    assert kernel and MSG_HEADER.unpack_from(death) == (0x1200, 24, 0, reply, 0, 71)
    assert bridge.sender_pid(photos, death) is None

    queue_request(9)
    bridge.close(daemon)
    bridge.pump(photos)
    death, kernel = take(photos, reply)
    assert kernel and MSG_HEADER.unpack_from(death)[-1] == 71
    assert not bridge.ready.is_set() and daemon.send_rights[listener] == 0
    assert bridge.send(photos, message(0x13, outgoing, 0, XPC_MESSAGE, inline(51)), MACH_SEND) == MACH_SEND_INVALID_DEST
    bridge.close(photos)
    assert GATEKEEPER_SERVICE not in photos.bootstrap_services

print('PASS: Photos Mach relay preserves namespace, reply-right and sender audit ownership')
