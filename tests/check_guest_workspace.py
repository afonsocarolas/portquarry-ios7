"""Exercise the ARM32 BackBoard workspace exchange without firmware."""
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from display_frame import DisplayFrame, read_bgra_frame
from emulate import Emulator, MACH_SEND, MACH_SEND_INVALID_DATA, MSG_HEADER, XPC_CONNECT, XPC_MESSAGE, XPC_REPLY
from guest_workspace import (
    SETTINGS, SETTINGS_PROGRAM, SPRINGBOARD, XPC_HEADER, GuestWorkspace, read_workspace_message,
    workspace_message, xpc_bool, xpc_dictionary, xpc_integer, xpc_string,
)


launches = []


def launch(label, program, _memory):
    launches.append((label, program))
    return 43


runtime = Emulator(launch_job=launch)
runtime.workspace = GuestWorkspace(runtime.allocate_port(), runtime.send_workspace_message,
                                   runtime.launch_workspace_application, runtime.log)
server = runtime.allocate_receive_right()
receiver = runtime.allocate_receive_right()
runtime.send_rights[runtime.workspace.port] = runtime.send_rights[server] = 1
queued = runtime.receive_rights[receiver].messages


def mach(port, message_id, bits, payload):
    header = MSG_HEADER.pack(bits, MSG_HEADER.size + len(payload), port, 0, 0, message_id)
    return runtime.send_mach_message(header + payload, MACH_SEND)


def request(operation, fields):
    return mach(server, XPC_MESSAGE, 0x13, workspace_message(operation, fields))


def read(operation, *, make_reply=False):
    _, message, _ = queued.popleft()
    bits, header_size, reply, local, voucher, identifier = MSG_HEADER.unpack_from(message)
    assert (header_size, local, voucher, identifier) == (len(message), receiver, 0, XPC_MESSAGE)
    assert bits == (0x1112 if make_reply else 0x1100) and bool(reply) == make_reply
    fields = read_workspace_message(message[MSG_HEADER.size:])
    assert fields.pop('message') == xpc_integer(operation)
    return fields, reply


def record(class_name, **fields):
    return xpc_dictionary({'encodedObjectClassName': xpc_string(class_name), **fields})


hello = struct.pack('<IIIHBBIIHBB', 2, server, 0, 0, 16, 0, receiver, 0, 0, 20, 0)
assert mach(runtime.workspace.port, XPC_CONNECT, 0x80000013, hello) == 0
assert request(16, {'bundleIdentifier': xpc_string('com.example.wrong')}) == MACH_SEND_INVALID_DATA
assert request(16, {'bundleIdentifier': xpc_string(SPRINGBOARD)}) == 0

deactivation = record('BKSApplicationDeactivationSettings')
activation = record('BKSApplicationActivationSettings', suspendedEventsOnly=xpc_bool(False))
token = record('BKSWorkspaceActivationToken', timestamp=struct.pack('<IQ', 0x5000, 12345))
home = {'activationSettings': activation, 'activationToken': token}
settings = {**home, 'bundleIdentifier': xpc_string(SETTINGS), 'deactivationSettings': deactivation}
assert request(4, {'locked': xpc_bool(True)}) == 0
assert request(2, {'deactivationSettings': deactivation}) == 0
assert read(26)[0] == {'suspended': xpc_bool(True)}
assert request(1, settings) == 0
failure, _ = read(27)
assert failure['activationToken'] == token and not launches
assert read_workspace_message(XPC_HEADER + failure['activationResponse'])['launchFailed'] == xpc_bool(True)
assert request(4, {'locked': xpc_bool(False)}) == 0
assert request(1, home) == 0
resume, _ = read(27)
assert read_workspace_message(XPC_HEADER + resume['activationResponse'])['willResume'] == xpc_bool(True)
offer, alias = read(17, make_reply=True)
assert offer == {'activationToken': token} and not queued
assert mach(alias, XPC_REPLY, 18, XPC_HEADER + xpc_dictionary({})) == 0
assert read(18)[0] == {'willResume': xpc_bool(True)}
assert read(26)[0] == {'suspended': xpc_bool(False)}
assert runtime.workspace.take_home_snapshot() is None

assert request(1, settings) == 0
assert launches == [(f'UIKitApplication:{SETTINGS}[backboard]', SETTINGS_PROGRAM)]
assert read_workspace_message(XPC_HEADER + read(21)[0]['processInfo'])['pid'] == xpc_integer(43)
runtime.app_ready(44)
assert not queued
runtime.app_ready(43)
assert read(22)[0]['bundleIdentifier'] == xpc_string(SETTINGS)
assert read(18)[0] == {'to': xpc_string(SETTINGS), 'willResume': xpc_bool(False)}
assertion_identifier = xpc_string('activation-assertion')
assert request(7, {'bundleIdentifier': xpc_string(SETTINGS), 'uniqueID': assertion_identifier,
                   'name': xpc_string('SpringBoard test assertion')}) == 0
assert request(8, {'uniqueID': assertion_identifier}) == 0
assert not queued

assert request(1, {'activationToken': token, 'deactivationSettings': deactivation}) == 0
assert read(18)[0] == {'from': xpc_string(SETTINGS), 'willResume': xpc_bool(False)}
assert runtime.workspace.take_home_snapshot() == 43
assert runtime.workspace.take_home_snapshot() is None
assert request(1, settings) == 0
assert not queued and len(launches) == 2
runtime.app_ready(43)
read(22)
assert read(18)[0]['to'] == xpc_string(SETTINGS)

assert request(1, settings) == 0
assert request(1, home) == 0
assert read(27)[0]['activationToken'] == token
assert runtime.workspace.take_home_snapshot() is None
_, alias = read(17, make_reply=True)
runtime.app_ready(43)
assert not queued
runtime.destroy_port(receiver)
assert alias not in runtime.send_once and alias not in runtime.workspace.handoffs

with TemporaryDirectory() as directory:
    path = Path(directory) / '43.png'
    pixels = bytes.fromhex('010203ff 112233ff 405060ff 8090a0ff')
    assert DisplayFrame(path).capture_bgra(0, 2, 2, 8, lambda _address, size: pixels[:size])
    assert read_bgra_frame(path, 2, 2) == pixels
    raw = path.read_bytes()
    path.write_bytes(raw[:41] + bytes((raw[41] ^ 1,)) + raw[42:])
    try:
        read_bgra_frame(path, 2, 2)
    except ValueError:
        pass
    else:
        raise AssertionError('workspace display frame accepted a corrupt IDAT payload')

print('PASS: stock iOS 6 workspace suspend, Home handoff, Settings launch and reuse, and cancellation')
