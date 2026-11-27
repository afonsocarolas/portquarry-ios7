# /// script
# requires-python = ">=3.10"
# dependencies = ["pycryptodome==3.23.0"]
# ///
"""Export the HFSX root disk image from an iPhone3,1 iOS 5.0 restore IPSW."""
import argparse
import hashlib
import hmac
import os
import struct
from getpass import getpass
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from Crypto.Cipher import AES

RESTORE_SHA1 = 'aacd559fee6652685c89de74b89a62de27ce938f'
ROOT_MEMBER = '018-7879-364.dmg'


def export_root(ipsw, destination, key):
    with ipsw.open('rb') as source:
        digest = hashlib.sha1()
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() != RESTORE_SHA1:
        raise ValueError('expected the iPhone3,1 9A334 retail restore IPSW')
    if destination.exists():
        raise FileExistsError(destination)

    with ZipFile(ipsw) as archive, archive.open(ROOT_MEMBER) as source:
        header = source.read(72)
        if len(header) != 72 or header[:8] != b'encrcdsa':
            raise ValueError('unexpected root image header')
        block, size, offset = struct.unpack_from('>IQQ', header, 52)
        if block != 4096 or size < 512 or offset < len(header):
            raise ValueError('unexpected root image block metadata')
        source.seek(offset)
        with NamedTemporaryFile(dir=destination.parent) as result:
            for number, position in enumerate(range(0, size, block)):
                iv = hmac.digest(key[16:], struct.pack('>I', number), 'sha1')[:16]
                encrypted = source.read(block)
                if len(encrypted) != block:
                    raise ValueError('truncated root image block')
                result.write(AES.new(key[:16], AES.MODE_CBC, iv).decrypt(encrypted)[:size - position])
            result.seek(-512, os.SEEK_END)
            if result.read(4) != b'koly':
                raise ValueError('invalid root image trailer, check the key')
            os.link(result.name, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ipsw', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    try:
        key = bytes.fromhex(getpass('Root filesystem key for iPhone3,1 9A334: '))
        if len(key) != 36:
            raise ValueError('the key must contain 36 bytes in hexadecimal')
        export_root(args.ipsw, args.output, key)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'prepare_firmware: {exc}\n')
    print(args.output)


if __name__ == '__main__':
    main()
