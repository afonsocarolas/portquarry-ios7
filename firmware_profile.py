"""Known iPhone 4 GSM firmware versions and their Darwin identities."""
import plistlib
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
