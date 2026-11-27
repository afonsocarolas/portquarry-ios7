"""IOKit power notifications for an externally powered virtual device."""
import plistlib
import struct


POWER_ROOT = b'IOPower:/IOPowerConnection/IOPMrootDomain'
ADD_INTEREST = 2850
THERMAL_PROFILE = '/System/Library/Watchdog/ThermalMonitor.bundle/N90AP.bundle/Info.plist'
THERMAL_STATUS = b'com.apple.system.thermalstatus'
THERMAL_LEVELS = (
    b'70percenttorch', b'70percentbacklight', b'50percenttorch', b'50percentbacklight',
    b'disabletorch', b'25percentbacklight', b'disablemapshalo', b'appterminate', b'devicerestart',
)


class GuestPower:
    def __init__(self):
        self.registrations = {}

    def remove_port(self, port):
        self.registrations.pop(port, None)
        for registration, recipient in tuple(self.registrations.items()):
            if port == recipient:
                del self.registrations[registration]

    def register(self, message, receive_rights, read_string, allocate_port):
        if len(message) < 36:
            return None
        count, recipient, _, _, disposition, kind = struct.unpack_from('<IIIHBB', message)
        if count != 1 or disposition != 20 or kind or recipient not in receive_rights:
            return None
        interest = read_string(message[16:], 128)
        if interest != b'IOAppPowerStateInterest':
            return None
        offset = 32 + ((len(interest) + 4) & -4)
        if len(message) != offset + 20:
            return None
        count, = struct.unpack_from('<I', message, offset)
        if count != 4:
            return None
        registration = allocate_port()
        self.registrations[registration] = recipient
        return registration

    @staticmethod
    def thermal_states(path):
        try:
            with path.open('rb') as source:
                profile = plistlib.load(source)
        except (OSError, ValueError, plistlib.InvalidFileException):
            return {}
        levels = profile.get('thermalMitigationLevels') if isinstance(profile, dict) else None
        if (not isinstance(levels, list) or len(levels) != 1 + len(THERMAL_LEVELS)
                or any(type(level) is not int or not 0 <= level <= 0xffffffff for level in levels)):
            return {}
        return {THERMAL_STATUS: 0, **{
            b'com.apple.system.thermalmitigation.' + name: level
            for name, level in zip(THERMAL_LEVELS, levels[1:])
        }}
