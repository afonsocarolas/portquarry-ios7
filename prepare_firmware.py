# /// script
# requires-python = ">=3.10"
# dependencies = ["pycryptodome==3.23.0"]
# ///
"""Export the HFSX root disk image from a supported iPhone3,1 restore IPSW."""
import argparse
import hashlib
import hmac
import os
import struct
import sys
from getpass import getpass
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile

from Crypto.Cipher import AES

RESTORE_IMAGES = {
    'aacd559fee6652685c89de74b89a62de27ce938f': ('018-7879-364.dmg', 4096),  # 9A334
    '4553077c61fd9c487c906ee419d2159f807a00fb': ('038-6494-001.dmg', 512),  # 10A403
}


def export_root(ipsw, destination, key):
    with ipsw.open('rb') as source:
        digest = hashlib.sha1()
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    image = RESTORE_IMAGES.get(digest.hexdigest())
    if image is None:
        raise ValueError('expected an iPhone3,1 9A334 or 10A403 retail restore IPSW')
    member, block_size = image
    if destination.exists():
        raise FileExistsError(destination)

    with ZipFile(ipsw) as archive, archive.open(member) as source:
        header = source.read(72)
        if len(header) != 72 or header[:8] != b'encrcdsa':
            raise ValueError('unexpected root image header')
        block, size, offset = struct.unpack_from('>IQQ', header, 52)
        if block != block_size or size < 512 or offset < len(header):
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
    parser.add_argument('--key-stdin', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        encoded = (sys.stdin.readline(1024) if args.key_stdin
                   else getpass('iPhone3,1 root filesystem key (hexadecimal): '))
        key = bytes.fromhex(encoded)
        if len(key) != 36:
            raise ValueError('the key must contain 36 bytes in hexadecimal')
        export_root(args.ipsw, args.output, key)
    except (OSError, ValueError, BadZipFile) as exc:
        parser.exit(1, f'prepare_firmware: {exc}\n')
    print(args.output)


if __name__ == '__main__':
    main()
