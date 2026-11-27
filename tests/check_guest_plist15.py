"""Check the inline iOS 6 installation transport against a stock request."""

from datetime import datetime, timezone
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guest_plist15 import dumps, loads


stock_lookup = (
    b'bplist15\x13\xdc\0\0\0\0\0\0\x80\x12\0\0\0\0'
    b'\xd3\x7aClientName\x7dClientOptions\x77Command\x7bPreferences'
    b'\xd3\x7f\x10\x90ReturnAttributes\x79Attribute\x7f\x10\x8fApplicationType'
    b'\xa5\x74Path\x7f\x10\x93CFBundleDisplayName\x7cCFBundleName'
    b'\x79Container\x7f\x10\x92CFBundleIdentifier'
    b'\x7f\x10\x91HasSettingsBundle\x74User\x76Lookup'
)
request = loads(stock_lookup.ljust(4096, b'\0'))
assert request == {
    'ClientName': 'Preferences',
    'ClientOptions': {
        'ReturnAttributes': [
            'Path', 'CFBundleDisplayName', 'CFBundleName', 'Container', 'CFBundleIdentifier',
        ],
        'Attribute': 'HasSettingsBundle',
        'ApplicationType': 'User',
    },
    'Command': 'Lookup',
}
assert dumps(request) == stock_lookup

record = {
    'name': '普通设置',
    'data': bytes(130),
    'values': [True, False, 1.25, None, -129, -128, 127, 128, 65536, 1 << 70],
    'date': datetime(2001, 1, 2, tzinfo=timezone.utc),
}
assert loads(dumps(record)) == record

for data in (
    stock_lookup[:-1],
    stock_lookup.replace(b'\x7f\x10\x90', b'\x7f\x10\x7f', 1),
    stock_lookup.replace(b'\x7aClientName', b'\x4aClientName', 1),
    stock_lookup.replace(b'15\x13', b'00\x13', 1),
):
    try:
        loads(data)
    except ValueError:
        pass
    else:
        raise AssertionError('malformed inline plist was accepted')

print('iOS 6 inline property-list checks passed')
