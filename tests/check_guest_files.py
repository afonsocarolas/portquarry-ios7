"""Verify that guest writes stay off the mounted firmware."""
import errno
import os
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guest_files import GuestDirectory, GuestFiles


with TemporaryDirectory(prefix='portquarry-fs-test-') as workspace:
    firmware = Path(workspace) / 'firmware'
    data = firmware / 'private/var/mobile'
    data.mkdir(parents=True)
    (firmware / 'var').symlink_to('private/var')
    original = data / 'example'
    original.write_bytes(b'firmware')
    original_directory = data / 'empty'
    original_directory.mkdir()
    fs = GuestFiles(firmware)
    try:
        with fs.open_writable('/var/mobile/example', os.O_RDWR, 0o600) as file:
            assert file.read() == b'firmware'
            file.seek(0)
            file.write(b'changed!')
        assert fs.path('/private/var/mobile/example').read_bytes() == b'changed!'
        assert original.read_bytes() == b'firmware'
        fs.chown('/var/mobile/example', 501, 501)
        assert fs.owner(fs.path('/var/mobile/example').stat()) == (501, 501)
        fs.mkdir('/var/mobile/cache', 0o700)
        assert fs.path('/private/var/mobile/cache').is_dir()
        assert not (data / 'cache').exists()
        try:
            fs.mkdir('/var', 0o700)
        except OSError as error:
            assert error.errno == errno.EEXIST
        else:
            raise AssertionError('guest mkdir accepted an existing symlink')
        with GuestDirectory(fs, '/var/mobile', fs.path('/var/mobile')) as directory:
            records, start = directory.read_entries(4096, wide=True)
            assert start == 0
            names = []
            offset = 0
            while offset < len(records):
                _, _, length, name_length, _ = struct.unpack_from('<QQHHB', records, offset)
                names.append(bytes(records[offset + 21:offset + 21 + name_length]))
                offset += length
            assert names == [b'.', b'..', b'cache', b'empty', b'example']
        fs.rmdir('/var/mobile/cache')
        fs.rmdir('/var/mobile/empty')
        assert not fs.path('/var/mobile/cache').exists()
        assert not fs.path('/var/mobile/empty').exists()
        assert original_directory.is_dir()
        fs.unlink('/var/mobile/example')
        assert not fs.path('/var/mobile/example').exists()
        assert original.read_bytes() == b'firmware'
        with fs.open_writable('/var/mobile/example', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600) as file:
            file.write(b'replacement')
        assert fs.path('/private/var/mobile/example').read_bytes() == b'replacement'
        fs.rename('/var/mobile/example', '/var/mobile/final')
        assert fs.path('/var/mobile/final').read_bytes() == b'replacement'
        assert not fs.path('/var/mobile/example').exists()
        assert original.read_bytes() == b'firmware'
        try:
            fs.mkdir('/System', 0o700)
        except OSError as error:
            assert error.errno == errno.EROFS
        else:
            raise AssertionError('firmware volume accepted a write')
    finally:
        fs.close()

print('PASS: guest data volume uses a private copy-on-write overlay')
