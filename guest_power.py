"""Power state and IOKit notifications for the virtual iPhone."""
import argparse
import plistlib
import struct
from dataclasses import dataclass


POWER_ROOT = b'IOPower:/IOPowerConnection/IOPMrootDomain'
BATTERY_CLASS = b'IOPMPowerSource'
GET_PROPERTIES = 2811
ADD_MATCHING_NOTIFICATION = 2849
ADD_INTEREST = 2850
THERMAL_PROFILE = '/System/Library/Watchdog/ThermalMonitor.bundle/N90AP.bundle/Info.plist'
THERMAL_STATUS = b'com.apple.system.thermalstatus'
THERMAL_LEVELS = (
    b'70percenttorch', b'70percentbacklight', b'50percenttorch', b'50percentbacklight',
    b'disabletorch', b'25percentbacklight', b'disablemapshalo', b'appterminate', b'devicerestart',
)
BATTERY_STATES = ('unplugged', 'charging', 'plugged')


@dataclass(frozen=True)
class Battery:
    level: int = 100
    state: str = 'unplugged'
    show_percentage: bool = False

    def __post_init__(self):
        if type(self.level) is not int or not 0 <= self.level <= 100:
            raise ValueError('battery level must be an integer from 0 to 100')
        if self.state not in BATTERY_STATES:
            raise ValueError('invalid battery state')
        if type(self.show_percentage) is not bool:
            raise ValueError('showing the battery percentage requires a boolean')

    def registry_properties(self):
        connected = self.state != 'unplugged'
        full = connected and self.level == 100
        return {
            b'CurrentCapacity': self.level,
            b'MaxCapacity': 100,
            b'Voltage': 3800,
            b'ExternalConnected': connected,
            b'ExternalChargeCapable': self.state == 'charging' or full,
            b'IsCharging': self.state == 'charging' and self.level < 100,
            b'FullyCharged': full,
            b'BatteryInstalled': True,
            b'CapacityEstimated': False,
            b'AtCriticalLevel': False,
        }


def battery_level(value):
    try:
        return Battery(int(value)).level
    except ValueError as error:
        raise argparse.ArgumentTypeError('expected a battery level from 0 to 100') from error


def add_battery_arguments(parser):
    parser.add_argument('--battery-level', type=battery_level, default=Battery.level, metavar='PERCENT',
                        help='virtual battery percentage (0–100, default: 100)')
    parser.add_argument('--battery-state', choices=BATTERY_STATES, default=Battery.state,
                        help='virtual battery power state (default: unplugged)')
    parser.add_argument('--battery-percentage', action='store_true',
                        help='show the battery percentage in the original iOS status bar')


class GuestPower:
    def __init__(self, battery=Battery()):
        self.battery = battery
        self.registrations = {}

    def remove_port(self, port):
        self.registrations.pop(port, None)
        for registration, recipient in tuple(self.registrations.items()):
            if port == recipient:
                del self.registrations[registration]

    @staticmethod
    def notification_recipient(message, receive_rights):
        if len(message) < 16:
            return None
        count, recipient, _, _, disposition, kind = struct.unpack_from('<IIIHBB', message)
        if count != 1 or disposition != 20 or kind or recipient not in receive_rights:
            return None
        return recipient

    def register(self, message, receive_rights, read_string, allocate_port, expected_interest):
        recipient = self.notification_recipient(message, receive_rights)
        if recipient is None:
            return None
        interest = read_string(message[16:], 128)
        if interest != expected_interest:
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
    def matches_battery(matching):
        return matching == {'IOProviderClass': BATTERY_CLASS.decode('ascii')}

    def battery_xml(self, key=None):
        def xml_value(value):
            if isinstance(value, bool):
                return b'<true/>' if value else b'<false/>'
            return b'<integer size="32">0x%x</integer>' % value

        properties = self.battery.registry_properties()
        if key is not None:
            if key in properties:
                return xml_value(properties[key]) + b'\0'
            return None
        entries = (b'<key>' + name + b'</key>' + xml_value(value) for name, value in properties.items())
        return b'<dict>' + b''.join(entries) + b'</dict>\0'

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
