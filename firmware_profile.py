"""Known iPhone 4 GSM firmware versions and their Darwin identities."""
import plistlib
import struct
from dataclasses import dataclass


SYSTEM_VERSION = '/System/Library/CoreServices/SystemVersion.plist'
BOARD_PROFILE = '/System/Library/CoreServices/SpringBoard.app/N90AP.plist'
CAPABILITIES = 'GSCapabilities'


@dataclass(frozen=True)
class FirmwareProfile:
    version: str
    build: str
    darwin: str


IOS5 = FirmwareProfile('5.0', '9A334', '11.0.0')
IOS6 = FirmwareProfile('6.0', '10A403', '13.0.0')
FIRMWARE_PROFILES = {(profile.version, profile.build): profile for profile in (IOS5, IOS6)}


def read_firmware_profile(path):
    with path.open('rb') as source:
        version = plistlib.load(source)
    if isinstance(version, dict):
        key = version.get('ProductVersion'), version.get('ProductBuildVersion')
        if all(isinstance(value, str) for value in key) and key in FIRMWARE_PROFILES:
            return FIRMWARE_PROFILES[key]
    raise ValueError('expected mounted iPhone3,1 firmware 5.0 (9A334) or 6.0 (10A403)')


def ios6_board_capabilities(path, display, display_identifiers):
    with path.open('rb') as source:
        board = plistlib.load(source)
    if not isinstance(board, dict) or not isinstance(board.get('capabilities'), dict):
        raise ValueError('invalid iPhone 4 board capabilities')
    capabilities = dict(board['capabilities'])
    capabilities['screen-dimensions'] = {
        'main-screen-width': display.width, 'main-screen-height': display.height,
        'main-screen-scale': display.scale, 'main-screen-orientation': 0.0,
    }
    capabilities['application-display-identifiers'] = sorted(display_identifiers)
    data = plistlib.dumps(capabilities, fmt=plistlib.FMT_BINARY)
    return struct.pack('<I', len(data)) + data
