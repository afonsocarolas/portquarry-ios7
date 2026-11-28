#!/usr/bin/env python3
"""Pack a mounted iPhone root file system into an archive the iOS app can import.

Usage: pack-ios-firmware.py /path/to/10A403/mount ios6-root.tar

Copy the archive into the PortQuarry app's Documents folder (Finder file sharing
or the Files app) and choose Import in the app. The archive holds Apple's
firmware; keep it to devices you own and do not redistribute it.
"""
import argparse
import os
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from firmware_profile import SYSTEM_VERSION, read_firmware_profile  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('root', type=Path, help='mounted iPhone root file system')
    parser.add_argument('archive', type=Path, help='output .tar path')
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    profile = read_firmware_profile(root / SYSTEM_VERSION.lstrip('/'))
    count = size = 0
    folded = {}
    collisions = []

    unreadable = []

    def add(archive, path, name):
        nonlocal count, size
        member = archive.gettarinfo(path, arcname=name)
        if member is None:
            return  # sockets and other unsupported file types
        member.uid = member.gid = 0
        member.uname = member.gname = ''
        key = name.casefold()
        if key in folded and folded[key] != name:
            collisions.append((folded[key], name))
        folded[key] = name
        count += 1
        if member.isreg():
            try:
                with open(path, 'rb') as source:
                    archive.addfile(member, source)
                size += member.size
            except PermissionError:
                # The firmware keeps a few root-only placeholders; store them empty.
                member.size = 0
                archive.addfile(member)
                unreadable.append(name)
        else:
            archive.addfile(member)
            if member.isdir():
                try:
                    entries = sorted(os.listdir(path))
                except PermissionError:
                    unreadable.append(name)
                    return
                for entry in entries:
                    add(archive, os.path.join(path, entry), f'{name}/{entry}')

    with tarfile.open(args.archive, 'w', format=tarfile.PAX_FORMAT) as archive:
        for entry in sorted(os.listdir(root)):
            if entry in ('.Trashes', '.fseventsd', '.Spotlight-V100'):
                continue
            add(archive, os.path.join(root, entry), entry)
    print(f'{profile.version} ({profile.build}): {count} entries, {size / 1e6:.0f} MB -> {args.archive}')
    if unreadable:
        print(f'note: {len(unreadable)} unreadable entries were stored empty, e.g. {unreadable[0]}')
    if collisions:
        print(f'note: {len(collisions)} names differ only by case, e.g. {collisions[0][0]} and {collisions[0][1]}; '
              'they need a case-sensitive volume (an iPhone has one; the iOS Simulator on a default Mac volume does not).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
