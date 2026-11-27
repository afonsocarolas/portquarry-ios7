"""Exercise framing and namespace isolation without a running firmware image."""
import errno
import plistlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guest_socket import LOCKDOWN_PATH, PLIST_LENGTH, LocalSocket


def request(socket, message):
    payload = plistlib.dumps(message)
    wire = PLIST_LENGTH.pack(len(payload)) + payload
    assert socket.write(wire[:2]) == 2
    assert socket.write(wire[2:]) == len(wire) - 2
    size, = PLIST_LENGTH.unpack(socket.read(PLIST_LENGTH.size))
    return plistlib.loads(socket.read(size))


with LocalSocket(1) as socket:
    identity = {'ProductVersion': '5.0'}
    try:
        socket.connect(b'/var/run/other.sock', identity, lambda message: None)
    except OSError as error:
        assert error.errno == errno.ENOENT
    else:
        raise AssertionError('unexpected guest service')
    socket.connect(LOCKDOWN_PATH, identity, lambda message: None)
    assert request(socket, {'Request': 'QueryType'})['Type'] == 'com.apple.mobile.lockdown'
    assert request(socket, {'Request': 'GetValue', 'Key': 'ProductVersion'})['Value'] == '5.0'
    assert request(socket, {'Request': 'GetValue', 'Key': 'Missing'})['Error'] == 'MissingValue'

print('PASS: guest-only lockdown socket and framed property lists')
