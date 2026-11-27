"""Open a mounted firmware directory or attach a local root image read-only."""
import os
import plistlib
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkdtemp


HDIUTIL = '/usr/bin/hdiutil'


def disk_image_command(*args):
    result = subprocess.run([HDIUTIL, *args], capture_output=True, check=False)
    if result.returncode:
        detail = result.stderr.decode(errors='replace').strip()
        raise OSError(detail or f'hdiutil {args[0]} exited with status {result.returncode}')
    return result.stdout


@contextmanager
def open_firmware(source):
    source = source.expanduser().resolve(strict=True)
    if source.is_dir():
        yield source
        return
    if source.suffix.casefold() != '.dmg' or not source.is_file():
        raise ValueError('Choose a mounted firmware directory or a prepared root disk image (.dmg).')

    mount = Path(mkdtemp(prefix='portquarry-firmware-')).resolve()
    device = None
    try:
        try:
            attached = plistlib.loads(disk_image_command(
                'attach', '-readonly', '-nobrowse', '-noautoopen', '-noautofsck',
                '-mountpoint', mount, '-plist', source,
            ))
        except OSError as error:
            if 'Resource busy' in str(error):
                raise ValueError('The disk image is in use. Choose its mounted folder if it is already mounted.') from error
            raise
        entities = attached['system-entities']
        device = next((entity['dev-entry'] for entity in entities if 'dev-entry' in entity), None)
        if not any(entity.get('mount-point') == str(mount) for entity in entities):
            raise ValueError('The image did not mount at the requested firmware directory.')
        yield mount
    finally:
        try:
            if device or os.path.ismount(mount):
                disk_image_command('detach', device or mount)
        finally:
            if not os.path.ismount(mount):
                mount.rmdir()
