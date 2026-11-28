"""Exercise the stock ARMv7 IOKit battery request sequence without firmware."""
import argparse
import plistlib
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator, IO_MASTER_PORT, MACH_SEND, MACH_SEND_INVALID_DATA, MSG_HEADER
from firmware_profile import IOS5, IOS6, SYSTEM_VERSION
from guest_power import Battery, add_battery_arguments


NDR = bytes.fromhex('0000000001000000')
BATTERY_MATCH = b'<dict><key>IOProviderClass</key><string>IOPMPowerSource</string></dict>'
SPRINGBOARD_PREFERENCES = '/var/mobile/Library/Preferences/com.apple.springboard.plist'
SPRINGBOARD_EXECUTABLE = 'System/Library/CoreServices/SpringBoard.app/SpringBoard'
SHOW_BATTERY_PERCENTAGE = 'SBShowBatteryPercentage'
SHOW_RAW_BATTERY_LEVEL = 'SBShowBatteryLevel'


def counted_string(value):
    count = len(value) + 1
    return struct.pack('<2I', 0, count) + (value + b'\0').ljust((count + 3) & -4, b'\0')


def port_descriptor(port, disposition):
    return struct.pack('<IIIHBB', 1, port, 0, 0, disposition, 0)


def read_port(body):
    count, port, padding, reserved, disposition, descriptor_type = struct.unpack('<IIIHBB', body)
    assert (count, padding, reserved, disposition, descriptor_type) == (1, 0, 0, 17, 0)
    assert port
    return port


def read_ool(runtime, body):
    count, address, size, deallocate, copy, padding, descriptor_type, ndr, length = struct.unpack(
        '<IIIBBBB8sI', body,
    )
    assert (count, deallocate, copy, padding, descriptor_type, ndr, length) == (1, 1, 0, 0, 1, NDR, size)
    xml = bytes(runtime.cpu.mem_read(address, length))
    assert xml.endswith(b'\0') and b'\0' not in xml[:-1]
    return xml[:-1]


def read_properties(xml):
    dictionary = ElementTree.fromstring(xml)
    assert dictionary.tag == 'dict' and len(dictionary) % 2 == 0
    values = {}
    for key, value in zip(dictionary[::2], dictionary[1::2]):
        assert key.tag == 'key' and key.text not in values
        if value.tag == 'integer':
            assert value.attrib == {'size': '32'}
            values[key.text] = int(value.text, 0)
        else:
            assert value.tag in ('true', 'false')
            values[key.text] = value.tag == 'true'
    return values


def check_battery(root, firmware, battery, *, level, connected=False, charge_capable=False, charging=False, full=False):
    version = root / SYSTEM_VERSION.lstrip('/')
    version.parent.mkdir(parents=True, exist_ok=True)
    version.write_bytes(plistlib.dumps({'ProductVersion': firmware.version, 'ProductBuildVersion': firmware.build}))
    runtime = Emulator(root=root, battery=battery)
    runtime.load_device_info()
    assert runtime.firmware == firmware

    receiver = runtime.allocate_receive_right()
    reply_port = runtime.allocate_receive_right()
    replies = runtime.receive_rights[reply_port].messages

    def request(message_id, destination, body=b'', *, complex_request=False, complex_reply=False, invalid=False):
        bits = 0x80001513 if complex_request else 0x1513
        header = MSG_HEADER.pack(bits, MSG_HEADER.size + len(body), destination, reply_port, 0, message_id)
        status = runtime.send_mach_message(header + body, MACH_SEND)
        if invalid:
            assert status == MACH_SEND_INVALID_DATA and not replies
            return None
        assert status == 0 and len(replies) == 1
        _, reply, kernel = replies.popleft()
        reply_bits = 0x80001200 if complex_reply else 0x1200
        assert kernel and MSG_HEADER.unpack_from(reply) == (reply_bits, len(reply), 0, reply_port, 0, message_id + 100)
        return reply[MSG_HEADER.size:]

    descriptor = port_descriptor(receiver, 20)  # MAKE_SEND for the notification port.
    match = (descriptor + NDR + counted_string(b'IOServiceFirstMatch') + counted_string(BATTERY_MATCH)
             + struct.pack('<4I', 3, 0, 0x34123401, 0x50123000))
    assert MSG_HEADER.size + len(match) == 172
    wrong_class = match.replace(b'IOPMPowerSource', b'IOUnknownDevice')
    request(2849, IO_MASTER_PORT, wrong_class, complex_request=True, invalid=True)
    request(2849, IO_MASTER_PORT, match[:-4], complex_request=True, invalid=True)
    iterator = read_port(request(2849, IO_MASTER_PORT, match, complex_request=True, complex_reply=True))
    service = read_port(request(2802, iterator, complex_reply=True))
    assert request(2802, iterator) == NDR + struct.pack('<I', 0xe00002c0)  # kIOReturnNoDevice

    interest = descriptor + NDR + counted_string(b'IOGeneralInterest')
    interest += struct.pack('<5I', 4, 0, 0x34123481, 0x50123000, service)
    wrong_interest = descriptor + NDR + counted_string(b'IOAppPowerStateInterest') + interest[-20:]
    request(2850, service, wrong_interest, complex_request=True, invalid=True)
    registration = read_port(request(2850, service, interest, complex_request=True, complex_reply=True))
    assert runtime.power.registrations[registration] == receiver

    request(2811, service, bytes(4), invalid=True)
    properties = read_properties(read_ool(runtime, request(2811, service, complex_reply=True)))
    expected = {
        'CurrentCapacity': level, 'MaxCapacity': 100, 'Voltage': 3800,
        'ExternalConnected': connected, 'ExternalChargeCapable': charge_capable,
        'IsCharging': charging, 'FullyCharged': full, 'BatteryInstalled': True,
        'CapacityEstimated': False, 'AtCriticalLevel': False,
    }
    assert properties == expected
    assert all(type(properties[key]) is type(value) for key, value in expected.items())
    capacity = request(2805, service, NDR + counted_string(b'CurrentCapacity'), complex_reply=True)
    assert read_ool(runtime, capacity) == b'<integer size="32">0x%x</integer>' % level
    unknown = request(2805, service, NDR + counted_string(b'UnknownBatteryProperty'))
    assert unknown == NDR + struct.pack('<I', 0xe00002f0)  # kIOReturnNotFound
    runtime.configure_guest()
    preferences = plistlib.loads(runtime.guest_path(SPRINGBOARD_PREFERENCES).read_bytes())
    assert preferences.get(SHOW_BATTERY_PERCENTAGE, False) is battery.show_percentage
    assert SHOW_RAW_BATTERY_LEVEL not in preferences
    runtime.configure_springboard_battery(root / 'SpringBoard')
    assert plistlib.loads(runtime.guest_path(SPRINGBOARD_PREFERENCES).read_bytes()) == preferences
    runtime.configure_springboard_battery(root / SPRINGBOARD_EXECUTABLE)
    assert plistlib.loads(runtime.guest_path(SPRINGBOARD_PREFERENCES).read_bytes()) == (
        preferences | {SHOW_RAW_BATTERY_LEVEL: True})
    runtime.filesystem.close()


parser = argparse.ArgumentParser()
add_battery_arguments(parser)
defaults = parser.parse_args([])
chosen = parser.parse_args(['--battery-level', '73', '--battery-state', 'charging', '--battery-percentage'])
assert defaults.battery_percentage is False and chosen.battery_percentage is True
for level, state in ((-1, 'unplugged'), (101, 'unplugged'), (True, 'charging'), (50, 'full')):
    try:
        Battery(level, state)
    except ValueError:
        pass
    else:
        raise AssertionError(f'invalid battery accepted: {level!r} {state!r}')

with TemporaryDirectory(prefix='portquarry-battery-test-') as temporary:
    root = Path(temporary)
    (root / 'var').symlink_to('private/var', target_is_directory=True)
    original = root / SPRINGBOARD_PREFERENCES.lstrip('/')
    (root / 'private/var/mobile/Library/Preferences').mkdir(parents=True)
    check_battery(root, IOS5, Battery(defaults.battery_level, defaults.battery_state), level=100)
    check_battery(root, IOS6, Battery(chosen.battery_level, chosen.battery_state, chosen.battery_percentage),
                  level=73, connected=True, charge_capable=True, charging=True)
    check_battery(root, IOS6, Battery(0, 'plugged'), level=0, connected=True)
    check_battery(root, IOS6, Battery(100, 'charging'), level=100, connected=True, charge_capable=True, full=True)
    original.write_bytes(plistlib.dumps({'originalSetting': True, SHOW_BATTERY_PERCENTAGE: False}))
    runtime = Emulator(root=root, battery=Battery(show_percentage=True))
    runtime.load_device_info()
    runtime.configure_springboard_battery(root / SPRINGBOARD_EXECUTABLE)
    preferences = plistlib.loads(runtime.guest_path(SPRINGBOARD_PREFERENCES).read_bytes())
    assert preferences == {'originalSetting': True, SHOW_BATTERY_PERCENTAGE: True, SHOW_RAW_BATTERY_LEVEL: True}
    assert plistlib.loads(original.read_bytes()) == {'originalSetting': True, SHOW_BATTERY_PERCENTAGE: False}
    runtime.filesystem.close()

print('PASS: iOS 5 and iOS 6 IOKit battery matching, interest registration, and capacity and charging properties')
