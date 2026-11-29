"""Ask the original iOS 6 checkpoint daemon to create its device cache."""
import hashlib
import plistlib
import struct
import time
from contextlib import closing

from emulate import MACH_SEND, MSG_HEADER
from guest_installation import XPC_CONNECT, XPC_MESSAGE, installation_xpc_message
from guest_plist15 import dumps
from macho import read_image


CHECKPOINTD = '/usr/libexec/checkpointd'
CHECKPOINT_SERVICE = b'com.apple.mobilecheckpoint.checkpointd'
CHECKPOINT_CACHE = '/var/mobile/Library/Caches/Checkpoint.plist'
CHECKPOINTD_SHA256 = '21422c65532601a738a2484da89d62e284ade0a3705b5592ad193fc7459db498'


def send_checkpoint_message(runtime, port, bits, message_id, body):
    header = MSG_HEADER.pack(bits, MSG_HEADER.size + len(body), port, 0, 0, message_id)
    if runtime.send_local_mach(header + body, bits, port, 0, message_id, MACH_SEND):
        raise ValueError('the iOS 6 checkpoint daemon rejected its cache request')


def prepare_checkpoint(runtime, dyld, instruction_limit, check_closed):
    executable = read_image(runtime.guest_path(CHECKPOINTD))
    if hashlib.sha256(executable.data).hexdigest() != CHECKPOINTD_SHA256:
        raise ValueError('Photos requires the original iPhone3,1 iOS 6 checkpoint daemon')
    # A data volume that was used before already holds the cache this daemon exists to write.
    try:
        with runtime.guest_path(CHECKPOINT_CACHE).open('rb') as source:
            if plistlib.load(source).get('PhotoVideosSupported'):
                runtime.log('the guest device cache is already in place')
                return
    except (OSError, ValueError, AttributeError, plistlib.InvalidFileException):
        pass
    runtime.checkpoint_signal_wait = True
    request = None
    sent = False
    with closing(runtime.run_steps(executable, dyld, [CHECKPOINTD], instruction_limit,
                                   seed_board_capabilities=True)) as steps:
        for ran in steps:
            check_closed()
            if sent:
                cache = runtime.guest_path(CHECKPOINT_CACHE)
                if cache.is_file():
                    with cache.open('rb') as source:
                        contents = plistlib.load(source)
                    if not isinstance(contents, dict) or not contents.get('PhotoVideosSupported'):
                        raise ValueError('the original checkpoint cache is missing the photo device capabilities')
                    runtime.log('original checkpointd generated the guest device cache')
                    return
            elif request is not None:
                body = installation_xpc_message(dumps({'command': 0}))
                send_checkpoint_message(runtime, request, 0x13, XPC_MESSAGE, body)
                sent = True
            else:
                listener = runtime.bootstrap_services.get(CHECKPOINT_SERVICE)
                if listener and runtime.send_rights[listener]:
                    request = runtime.allocate_receive_right()
                    events = runtime.allocate_receive_right()
                    runtime.send_rights[request] += 1
                    descriptors = struct.pack('<IIIHBBIIHBB', 2, request, 0, 0, 16, 0, events, 0, 0, 20, 0)
                    send_checkpoint_message(runtime, listener, 0x80000013, XPC_CONNECT, descriptors)
            if not ran:
                time.sleep(0.005)
    raise ValueError('the original checkpoint daemon exited before writing the device cache')
