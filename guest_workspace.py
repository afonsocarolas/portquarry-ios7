"""BackBoard workspace state for stock iOS 6 SpringBoard and applications."""
import struct
from dataclasses import dataclass, field

from guest_installation import XPC_DICTIONARY, XPC_MAGIC, XPC_OBJECT_HEADER, XPC_VERSION


WORKSPACE_SERVICE = b'com.apple.backboard.workspaceserverconnection'
SPRINGBOARD = 'com.apple.springboard'
SETTINGS = 'com.apple.Preferences'
SETTINGS_PROGRAM = '/Applications/Preferences.app/Preferences'
XPC_HEADER = struct.pack('<2I', XPC_MAGIC, XPC_VERSION)
XPC_NULL = struct.pack('<I', 0x1000)


def aligned(data):
    return data + bytes(-len(data) % 4)


def xpc_bool(value):
    return struct.pack('<2I', 0x2000, int(value))


def xpc_integer(value):
    return struct.pack('<Iq', 0x3000, value)


def xpc_string(value):
    data = value.encode('utf-8') + b'\0'
    return struct.pack('<2I', 0x9000, len(data)) + aligned(data)


def xpc_dictionary(fields):
    data = b''.join(aligned(key.encode('ascii') + b'\0') + value for key, value in fields.items())
    return struct.pack('<3I', XPC_DICTIONARY, 4 + len(data), len(fields)) + data


def workspace_message(operation, fields):
    return XPC_HEADER + xpc_dictionary({**fields, 'message': xpc_integer(operation)})


def read_workspace_message(payload):
    if not XPC_OBJECT_HEADER.size <= len(payload) <= 65536 or len(payload) % 4:
        raise ValueError('invalid workspace XPC length')
    magic, version, kind, length, count = XPC_OBJECT_HEADER.unpack_from(payload)
    if (magic, version, kind, length) != (XPC_MAGIC, XPC_VERSION, XPC_DICTIONARY, len(payload) - 16) or count > 128:
        raise ValueError('invalid workspace XPC dictionary')
    fields = {}
    offset = XPC_OBJECT_HEADER.size
    for _ in range(count):
        end = payload.find(b'\0', offset, min(len(payload), offset + 256))
        if end <= offset:
            raise ValueError('invalid workspace XPC key')
        key = payload[offset:end].decode('ascii')
        offset = (end + 4) & -4
        start = offset
        if key in fields or offset + 4 > len(payload):
            raise ValueError('duplicate key or truncated workspace XPC value')
        kind, = struct.unpack_from('<I', payload, offset)
        offset += 4
        if kind in (0x8000, 0x9000, 0xe000, XPC_DICTIONARY):
            if offset + 4 > len(payload):
                raise ValueError('truncated workspace XPC value length')
            size, = struct.unpack_from('<I', payload, offset)
            offset += 4
        else:
            size = {0x1000: 0, 0x2000: 4, 0x3000: 8, 0x4000: 8, 0x5000: 8, 0x6000: 8, 0xa000: 16}.get(kind)
            if size is None:
                raise ValueError('unknown workspace XPC value type')
        offset += (size + 3) & -4
        if offset > len(payload):
            raise ValueError('truncated workspace XPC value')
        fields[key] = payload[start:offset]
    if offset != len(payload):
        raise ValueError('trailing workspace XPC data')
    return fields


def read_string(cell):
    if len(cell) < 12:
        raise ValueError('missing workspace XPC string')
    kind, size = struct.unpack_from('<2I', cell)
    value = cell[8:8 + size]
    if kind != 0x9000 or len(value) != size or not value.endswith(b'\0') or b'\0' in value[:-1]:
        raise ValueError('invalid workspace XPC string')
    return value[:-1].decode('utf-8')


def read_object(field, class_name):
    values = read_workspace_message(XPC_HEADER + field)
    if values.get('encodedObjectClassName') != xpc_string(class_name):
        raise ValueError(f'invalid workspace {class_name}')
    return values


def activation_response(token, *, bundle=None, will_resume=False, failed=False):
    fields = {
        'willResume': xpc_bool(will_resume), 'launchFailed': xpc_bool(failed),
        'encodedObjectClassName': xpc_string('BKSWorkspaceActivationResponse'),
    }
    if bundle is not None:
        fields['bundleID'] = xpc_string(bundle)
    return workspace_message(27, {'activationResponse': xpc_dictionary(fields), 'activationToken': token})


def receiver_change(operation, previous, target, fields):
    receivers = {}
    if previous is not None:
        receivers['from'] = xpc_string(previous)
    if target is not None:
        receivers['to'] = xpc_string(target)
    return workspace_message(operation, {**receivers, **fields})


def process_info(bundle, pid):
    # BKSApplicationProcessInfo encodes CF strings/numbers and the ARM bool flags.
    return xpc_dictionary({'bundleId': xpc_string(bundle), 'pid': xpc_integer(pid),
                           'suspended': xpc_bool(False), 'classic': xpc_bool(False)})


@dataclass
class WorkspaceState:
    locked: bool = False
    suspended: bool = False
    front: str | None = None
    front_pid: int | None = None
    snapshot_pid: int | None = None
    pending_launch: tuple[int, bytes, str] | None = None
    handoff: int | None = None
    assertions: dict[str, str] = field(default_factory=dict)


class GuestWorkspace:
    def __init__(self, port, emit, launch, trace):
        self.port = port
        self.emit = emit
        self.launch = launch
        self.trace = trace
        self.channels = {}
        self.states = {}
        self.handoffs = {}
        self.ready = {}

    def close_channel(self, channel):
        self.channels.pop(channel, None)
        state = self.states.pop(channel, None)
        if state is not None:
            self.handoffs.pop(state.handoff, None)
            return state.handoff
        return None

    def send(self, channel, operation, fields):
        self.emit(channel, workspace_message(operation, fields))

    def set_suspended(self, channel, state, suspended):
        if state.suspended != suspended:
            self.send(channel, 26, {'suspended': xpc_bool(suspended)})
            state.suspended = suspended

    def change_receiver(self, channel, state, target, will_resume, pid=None):
        self.emit(channel, receiver_change(18, state.front, target, {'willResume': xpc_bool(will_resume)}))
        state.front = target
        state.front_pid = pid
        self.trace(f'BackBoard workspace receiver is {target or "Home"}')
        if will_resume:
            self.set_suspended(channel, state, False)

    def request(self, channel, payload):
        fields = read_workspace_message(payload)
        operation = fields.pop('message', XPC_NULL)
        if operation == xpc_integer(16) and fields == {'bundleIdentifier': xpc_string(SPRINGBOARD)}:
            self.states.setdefault(channel, WorkspaceState())
            self.trace('BackBoard workspace registered SpringBoard')
            return
        state = self.states.get(channel)
        if state is None:
            raise ValueError('unregistered workspace client')
        if operation == xpc_integer(4) and fields.get('locked') in (xpc_bool(True), xpc_bool(False)):
            state.locked = fields['locked'] == xpc_bool(True)
        elif operation in (xpc_integer(2), xpc_integer(3)):
            suspend = operation == xpc_integer(2)
            key = 'deactivationSettings' if suspend else 'activationSettings'
            cell = fields.get(key, XPC_NULL)
            if cell != XPC_NULL:
                name = 'BKSApplicationDeactivationSettings' if suspend else 'BKSApplicationActivationSettings'
                read_object(cell, name)
            self.set_suspended(channel, state, suspend)
        elif operation == xpc_integer(1):
            self.activate(channel, state, fields)
        elif operation == xpc_integer(7) and set(fields) == {'bundleIdentifier', 'uniqueID', 'name'}:
            bundle = read_string(fields['bundleIdentifier'])
            assertion = read_string(fields['uniqueID'])
            name = read_string(fields['name'])
            self.trace(f'BackBoard workspace acquired activation assertion {name!r} for {bundle}')
            if bundle == SETTINGS:
                state.assertions[assertion] = name
        elif operation == xpc_integer(8) and set(fields) == {'uniqueID'}:
            assertion = read_string(fields['uniqueID'])
            if state.assertions.pop(assertion, None) is not None:
                self.trace('BackBoard workspace released a Settings activation assertion')
        else:
            number = struct.unpack('<Iq', operation)[1] if len(operation) == 12 else None
            raise ValueError(f'unsupported workspace operation {number!r} with keys {sorted(fields)}')

    def activate(self, channel, state, fields):
        token = fields.get('activationToken', b'')
        token_fields = read_object(token, 'BKSWorkspaceActivationToken')
        if 'timestamp' not in token_fields:
            raise ValueError('workspace activation without a timestamp')
        target = fields.get('bundleIdentifier', XPC_NULL)
        activation = fields.get('activationSettings', XPC_NULL)
        settings = {}
        if target != XPC_NULL or activation != XPC_NULL:
            settings = read_object(activation, 'BKSApplicationActivationSettings')
        deactivation = fields.get('deactivationSettings', XPC_NULL)
        if deactivation != XPC_NULL:
            read_object(deactivation, 'BKSApplicationDeactivationSettings')
        if target == XPC_NULL:
            if state.handoff is None:
                self.return_home(channel, state, token, settings, deactivation)
            return
        state.snapshot_pid = None
        bundle = read_string(target)
        if state.locked or state.suspended or state.pending_launch is not None:
            self.emit(channel, activation_response(token, bundle=bundle, failed=True))
            return
        # SpringBoard starts some apps by itself, suspended, so that they can fetch in the background
        # (Mail after every unlock). Nothing runs in the background here, and the host shows
        # whatever was launched last, so such a launch is reported as failed.
        if settings.get('suspended') == xpc_bool(True):
            self.trace(f'BackBoard declined the background launch of {bundle}')
            self.emit(channel, activation_response(token, bundle=bundle, failed=True))
            return
        pid = self.launch(bundle)
        if not 0 < pid <= 32767:
            self.emit(channel, activation_response(token, bundle=bundle, failed=True))
            return
        state.pending_launch = (pid, token, bundle)
        if pid not in self.ready:
            self.send(channel, 21, {'processInfo': process_info(bundle, pid)})

    def return_home(self, channel, state, token, settings, deactivation):
        if state.pending_launch is not None:
            _, pending_token, pending_bundle = state.pending_launch
            self.emit(channel, activation_response(pending_token, bundle=pending_bundle, failed=True))
            state.pending_launch = None
        will_resume = state.suspended and settings.get('suspendedEventsOnly') != xpc_bool(True)
        if will_resume:
            self.emit(channel, activation_response(token, will_resume=True))
        if deactivation != XPC_NULL:
            state.snapshot_pid = state.front_pid
            self.change_receiver(channel, state, None, will_resume)
            return
        request = receiver_change(17, state.front, None, {'activationToken': token})
        alias = self.emit(channel, request, with_reply=True)
        self.handoffs[alias] = channel, will_resume
        state.handoff = alias

    def take_home_snapshot(self):
        for state in self.states.values():
            if state.snapshot_pid is not None:
                pid, state.snapshot_pid = state.snapshot_pid, None
                return pid
        return None

    def finish_handoff(self, alias, payload):
        channel, will_resume = self.handoffs.pop(alias)
        state = self.states[channel]
        state.handoff = None
        fields = read_workspace_message(payload)
        if set(fields) - {'deactivationSettings'}:
            raise ValueError('unsupported SpringBoard receiver reply')
        if fields.get('deactivationSettings', XPC_NULL) != XPC_NULL:
            read_object(fields['deactivationSettings'], 'BKSApplicationDeactivationSettings')
        self.change_receiver(channel, state, None, will_resume)

    def app_ready(self, pid):
        for channel, state in self.states.items():
            if state.pending_launch is None or state.pending_launch[0] != pid:
                continue
            _, _, bundle = state.pending_launch
            self.send(channel, 22, {'bundleIdentifier': xpc_string(bundle), 'processInfo': process_info(bundle, pid)})
            self.change_receiver(channel, state, bundle, False, pid)
            state.pending_launch = None
            self.ready[pid] = bundle
            self.trace(f'BackBoard activated original {bundle} (pid {pid})')

    def app_exit(self, pid, status):
        bundle = self.ready.pop(pid, None)
        for channel, state in self.states.items():
            if state.snapshot_pid == pid:
                state.snapshot_pid = None
            if state.pending_launch is not None and state.pending_launch[0] == pid:
                _, token, pending_bundle = state.pending_launch
                state.pending_launch = None
                self.emit(channel, activation_response(token, bundle=pending_bundle, failed=True))
            if bundle is not None:
                was_receiver = state.front_pid == pid
                if was_receiver:
                    self.change_receiver(channel, state, None, False)
                state.assertions.clear()
                info = xpc_dictionary({'status': xpc_integer(status), 'wasReceiver': xpc_bool(was_receiver),
                                       'terminationReason': xpc_integer(0)})
                self.send(channel, 23, {'bundleIdentifier': xpc_string(bundle), 'exitInfo': info})
