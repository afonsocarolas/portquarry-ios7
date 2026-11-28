"""The small SystemConfiguration helper session used by iOS 6 Wi-Fi settings."""

import plistlib
import struct

from unicorn import UC_PROT_READ, UC_PROT_WRITE, UcError


SERVICE = b'com.apple.SystemConfiguration.helper'
INIT = 22000
EXEC = 22001
NDR = b'\0\0\0\0\1\0\0\0'
HEADER = struct.Struct('<6I')
OOL = struct.Struct('<II4B')
PORT = struct.Struct('<IIIHBB')
INVALID_DATA = 0x10000002
SEND_TIMED_OUT = 0x10000004
SEND_NO_BUFFER = 0x1000000d

# SCHelper_client.h in Apple's configd-395.11.
AUTH = 1
PREFS_OPEN = 100
PREFS_ACCESS = 101
PREFS_LOCK = 102
PREFS_LOCKWAIT = 103
PREFS_COMMIT = 104
PREFS_APPLY = 105
PREFS_UNLOCK = 106
PREFS_CLOSE = 107
PREFS_SYNCHRONIZE = 108
EXIT = 9999

PREFERENCES = '/Library/Preferences/SystemConfiguration/preferences.plist'


def seed_host_wifi_service(filesystem):
    """Supply the AirPort service the original WiFiManager looks up."""
    if filesystem.path(PREFERENCES).exists():
        return
    base = filesystem.base_path(PREFERENCES, follow_final=True)
    relative = filesystem._writable_relative_path(base)
    overlay = filesystem.data_volume.writable_root()
    target = overlay / relative
    if not target.resolve().is_relative_to(overlay.resolve()):
        raise OSError('SystemConfiguration preferences escape the guest data volume')
    target.parent.mkdir(parents=True, exist_ok=True)
    service = 'PortQuarry'
    service_link = {'__LINK__': '/NetworkServices/' + service}
    network_set = {'Network': {'Service': {service: service_link}}}
    preferences = {
        'CurrentSet': '/Sets/PortQuarry',
        'NetworkServices': {service: {
            'Interface': {'DeviceName': 'en0', 'Hardware': 'AirPort', 'Type': 'Ethernet'},
            'IPv4': {'ConfigMethod': 'DHCP'},
        }},
        'Sets': {'PortQuarry': network_set},
    }
    target.write_bytes(plistlib.dumps(preferences, fmt=plistlib.FMT_BINARY))


class GuestSystemConfigurationHelper:
    def __init__(self, runtime):
        self.runtime = runtime
        self.port = runtime.allocate_port()
        self.sessions = {}

    def handles(self, port):
        return port == self.port or port in self.sessions

    def send(self, port, bits, local, message_id, data):
        mailbox = self.runtime.receive_rights.get(local)
        if mailbox is None:
            return INVALID_DATA
        if len(mailbox.messages) >= mailbox.queue_limit:
            return SEND_TIMED_OUT
        if port == self.port:
            if bits != 0x1513 or message_id != INIT or data:
                return INVALID_DATA
            session_port = self.runtime.allocate_port()
            self.runtime.send_rights[session_port] += 1
            self.sessions[session_port] = {'authorized': False, 'opened': False, 'locked': False}
            body = PORT.pack(1, session_port, 0, 0, 17, 0) + NDR + struct.pack('<I', 0)
            return self.reply(mailbox, local, message_id, body)
        if port not in self.sessions or bits != 0x80001513 or message_id != EXEC:
            return INVALID_DATA
        if len(data) == 48 and struct.unpack_from('<I', data)[0] == 2:
            # iOS 6 sends a second, empty OOL descriptor and a trailing pad.
            if (data[16:28] != OOL.pack(0, 0, 0, 1, 0, 1)
                    or data[28:36] != NDR or data[44:48] != b'\0' * 4):
                return INVALID_DATA
            command, declared = struct.unpack_from('<II', data, 36)
        elif len(data) == 32 and struct.unpack_from('<I', data)[0] == 1:
            if data[16:24] != NDR:
                return INVALID_DATA
            command, declared = struct.unpack_from('<II', data, 24)
        else:
            return INVALID_DATA
        address, size, deallocate, copy, _, kind = OOL.unpack_from(data, 4)
        if (kind != 1 or copy != 1 or deallocate > 1 or size != declared or size > 65536
                or (size and not address)):
            return INVALID_DATA
        try:
            payload = bytes(self.runtime.cpu.mem_read(address, size)) if size else b''
        except UcError:
            return INVALID_DATA
        state = self.sessions[port]
        status = 0
        if command == AUTH:
            if not payload:
                return INVALID_DATA
            state['authorized'] = True
        elif not state['authorized']:
            return INVALID_DATA
        elif command == PREFS_OPEN:
            try:
                info = plistlib.loads(payload)
            except (ValueError, TypeError):
                return INVALID_DATA
            if not isinstance(info, dict) or not isinstance(info.get('name'), str):
                return INVALID_DATA
            state['opened'] = True
        elif command in (PREFS_LOCK, PREFS_LOCKWAIT):
            if not state['opened']:
                return INVALID_DATA
            state['locked'] = True
        elif command == PREFS_UNLOCK:
            if not state['locked']:
                return INVALID_DATA
            state['locked'] = False
        elif command in (PREFS_SYNCHRONIZE, PREFS_APPLY, PREFS_CLOSE):
            if not state['opened']:
                return INVALID_DATA
            if command == PREFS_CLOSE:
                state['opened'] = False
                state['locked'] = False
        elif command == EXIT:
            del self.sessions[port]
        else:
            # Writes and access requests need full preference semantics.
            return INVALID_DATA
        descriptor = OOL.pack(0, 0, 1, 1, 0, 1)
        body = struct.pack('<I', 1) + descriptor + NDR + struct.pack('<II', status, 0)
        return self.reply(mailbox, local, message_id, body)

    def reply(self, mailbox, local, message_id, body):
        header = HEADER.pack(0x80001200, HEADER.size + len(body), 0, local, 0, message_id + 100)
        self.runtime.enqueue_mach_message(mailbox, header + body, kernel=True)
        return 0
