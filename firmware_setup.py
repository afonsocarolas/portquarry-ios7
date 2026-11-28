"""Turn a restore IPSW into a root file system directory, without macOS disk tools.

Usage: firmware_setup.py IPSW DESTINATION [--key HEX | --fetch-key] [--full]

The same steps run inside the iOS app after it has downloaded the IPSW from Apple.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
from dataclasses import dataclass

from firmware_image import decrypt_root, open_image


@dataclass(frozen=True)
class Firmware:
    name: str
    device: str
    build: str
    url: str
    sha1: str
    size: int


IOS6 = Firmware(
    name='iOS 6.0', device='iPhone3,1', build='10A403',
    url='https://secure-appldnld.apple.com/iOS6/Restore/041-7175.20120919.wvv7Y/iPhone3,1_6.0_10A403_Restore.ipsw',
    sha1='4553077c61fd9c487c906ee419d2159f807a00fb', size=930637985,
)


class DamagedDownload(ValueError):
    """The IPSW is not the file Apple publishes; downloading it again is the remedy."""


KEY_SERVICE = 'https://api.ipsw.me/v4/keys/ipsw/{device}/{build}'

# Data that no guest reads in this environment: assets a real device unpacks on first boot,
# firmware update tools, speech and handwriting models, and input methods other than English.
OPTIONAL = (
    'private/var/mobile/Library/PreinstalledAssets/',
    'usr/standalone/',
    'usr/share/mecabra/',
    'usr/share/tokenizer/',
    'System/Library/PrivateFrameworks/VoiceServices.framework/TTSResources/',
    'System/Library/PrivateFrameworks/VoiceServices.framework/RecognitionResources/',
    'System/Library/PrivateFrameworks/SportsWorkout.framework/',
    'System/Library/PrivateFrameworks/CoreHandwriting.framework/',
    'System/Library/LinguisticData/zh/',
)
OPTIONAL_INPUT = re.compile(r'System/Library/TextInput/TextInput_(?!en\.bundle)[^/]+\.bundle/')


def essential(path, entry=None):
    """True for entries that the trimmed installation keeps."""
    probe = path + '/'
    return not probe.startswith(OPTIONAL) and OPTIONAL_INPUT.match(probe) is None


def parse_key(text):
    key = bytes.fromhex(text.strip())
    if len(key) != 36:
        raise ValueError('the root file system key must be 36 bytes in hexadecimal')
    return key


def root_key_from_listing(document):
    """Pick the root file system key out of a key listing in the ipsw.me format."""
    for item in json.loads(document).get('keys', ()):
        if item.get('image') == 'RootFileSystem':
            return parse_key(item['key'])
    raise ValueError('the key listing has no root file system key')


def fetch_key(firmware=IOS6, timeout=30):
    request = urllib.request.Request(KEY_SERVICE.format(device=firmware.device, build=firmware.build),
                                     headers={'Accept': 'application/json'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return root_key_from_listing(response.read(1024 * 1024))


def verify(ipsw, firmware=IOS6, progress=None):
    size = os.path.getsize(ipsw)
    if size != firmware.size:
        raise DamagedDownload(f'expected a {firmware.size} byte {firmware.device} {firmware.build} IPSW, found {size} bytes')
    digest = hashlib.sha1()
    done = 0
    with open(ipsw, 'rb') as source:
        while chunk := source.read(4 * 1024 * 1024):
            digest.update(chunk)
            done += len(chunk)
            if progress is not None:
                progress(done, size)
    if digest.hexdigest() != firmware.sha1:
        raise DamagedDownload(f'the IPSW does not match the published {firmware.device} {firmware.build} checksum')


def install(ipsw, key, destination, *, firmware=IOS6, full=False, progress=None, scratch=None):
    """Verify, decrypt and unpack an IPSW into `destination`. `progress(stage, done, total)` is optional."""
    def report(stage):
        return None if progress is None else (lambda done, total: progress(stage, done, total))

    verify(ipsw, firmware, report('verify'))
    partial = destination + '.partial'
    shutil.rmtree(partial, ignore_errors=True)
    os.makedirs(partial)
    with tempfile.TemporaryDirectory(prefix='portquarry-image-', dir=scratch) as work:
        image = os.path.join(work, 'root.dmg')
        decrypt_root(ipsw, key, image, report('decrypt'))
        volume, close = open_image(image)
        try:
            count = volume.extract(partial, keep=None if full else essential, progress=report('unpack'))
        finally:
            close()
    shutil.rmtree(destination, ignore_errors=True)
    os.rename(partial, destination)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('ipsw')
    parser.add_argument('destination')
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--key', help='root file system key in hexadecimal')
    source.add_argument('--fetch-key', action='store_true', help='look the key up at api.ipsw.me')
    parser.add_argument('--full', action='store_true', help='keep the optional data as well')
    args = parser.parse_args()
    try:
        key = fetch_key() if args.fetch_key else parse_key(args.key)
        last = [None]

        def progress(stage, done, total):
            percent = 100 * done // max(total, 1)
            if (stage, percent) != last[0]:
                last[0] = (stage, percent)
                print(f'\r{stage:8s} {percent:3d}%', end='', file=sys.stderr)

        count = install(args.ipsw, key, args.destination, full=args.full, progress=progress)
        print(f'\r{count} entries in {args.destination}', file=sys.stderr)
    except (OSError, ValueError) as error:
        parser.exit(1, f'\nfirmware_setup: {error}\n')


if __name__ == '__main__':
    main()
