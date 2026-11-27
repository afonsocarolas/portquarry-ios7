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
    original.chmod(0o666)
    original_directory = data / 'empty'
    original_directory.mkdir()
    (firmware / 'immutable').touch()
    fs = GuestFiles(firmware)
    try:
        fs.access('/var/mobile/example', os.W_OK)
        assert fs.overlay is None
        firmware_mtime = original.stat().st_mtime_ns
        cache_times = (1_345_001_234_000_001_000, 1_346_149_791_000_002_000)
        fs.utimes('/var/mobile/example', cache_times)
        guest_file = fs.path('/var/mobile/example')
        assert guest_file.stat().st_atime_ns == cache_times[0]
        assert guest_file.stat().st_mtime_ns == cache_times[1]
        assert guest_file.read_bytes() == b'firmware'
        assert original.stat().st_mtime_ns == firmware_mtime
        try:
            fs.utimes('/immutable', cache_times)
        except OSError as error:
            assert error.errno == errno.EROFS
        else:
            raise AssertionError('utimes accepted a change to the firmware volume')
        with fs.open_writable('/var/mobile/example', os.O_RDWR, 0o600) as file:
            assert file.read() == b'firmware'
            file.seek(0)
            file.write(b'changed!')
        assert fs.path('/private/var/mobile/example').read_bytes() == b'changed!'
        assert original.read_bytes() == b'firmware'
        fs.chown('/var/mobile/example', 501, 501)
        assert fs.owner(fs.path('/var/mobile/example').stat()) == (501, 501)
        fs.mkdir('/var/mobile/cache', 0o770)
        assert fs.path('/private/var/mobile/cache').is_dir()
        assert fs.path('/private/var/mobile/cache').stat().st_mode & 0o777 == 0o770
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
        assert fs.cwd == '/'
        fs.chdir('/var/mobile/cache')
        assert fs.cwd == '/private/var/mobile/cache'
        entries = fs.directory_entries('.')
        assert entries[0][1].st_ino == fs.path('/var/mobile/cache').stat().st_ino
        assert entries[1][1].st_ino == fs.path('/var/mobile').stat().st_ino
        with GuestDirectory(fs, '.', fs.path('.')) as directory:
            fs.chdir('..')
            assert fs.path('example').read_bytes() == b'changed!'
            records, _ = directory.read_entries(4096, wide=True)
            assert len(records) == 48  # Only "." and ".." remain in the directory opened before chdir.
        for directory, expected in (('', errno.ENOENT), ('missing/..', errno.ENOENT),
                                    ('example/..', errno.ENOTDIR)):
            try:
                fs.chdir(directory)
            except OSError as error:
                assert error.errno == expected
            else:
                raise AssertionError(f'chdir accepted invalid path {directory!r}')
            assert fs.cwd == '/private/var/mobile'
        fs.chdir('/')
        fs.chdir('..')
        assert fs.cwd == '/'
        assert fs.directory_entries('.')[1][1].st_ino == fs.path('/').stat().st_ino
        fs.rmdir('/var/mobile/cache')
        fs.rmdir('/var/mobile/empty')
        assert not fs.path('/var/mobile/cache').exists()
        assert not fs.path('/var/mobile/empty').exists()
        assert original_directory.is_dir()
        fs.unlink('/var/mobile/example')
        assert not fs.path('/var/mobile/example').exists()
        assert original.read_bytes() == b'firmware'
        with fs.open_writable('/var/mobile/example', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o660) as file:
            file.write(b'replacement')
            assert os.fstat(file.fileno()).st_mode & 0o777 == 0o660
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
        fs.mkdir('/var/mobile/Media', 0o700)
        fs.mkdir('/var/mobile/Media/PhotoData', 0o700)
        photos = '/var/mobile/Media/PhotoData/Photos.sqlite'
        with fs.open_writable(photos, os.O_WRONLY | os.O_CREAT, 0o600) as file:
            file.write(b'guest photo database')
        fs.access(photos, os.R_OK | os.W_OK)
        fs.access('/var/mobile/Media/PhotoData', os.W_OK | os.X_OK)
        assert not (data / 'Media').exists()
        fs.chmod(photos, 0o400)
        os.mkfifo(data / 'unsupported-fifo')
        (data / 'outside').symlink_to(Path(workspace) / 'outside')
        (Path(workspace) / 'outside').touch()
        for name, mode, expected in (
            (photos, os.W_OK, errno.EACCES),
            (photos, 8, errno.EINVAL),
            (photos + '-wal', os.W_OK, errno.ENOENT),
            ('/immutable', os.W_OK, errno.EROFS),
            ('/var/mobile/unsupported-fifo', os.W_OK, errno.ENOTSUP),
            ('/var/mobile/outside', os.W_OK, errno.ENOENT),
        ):
            try:
                fs.access(name, mode)
            except OSError as error:
                assert error.errno == expected, (name, error.errno)
            else:
                raise AssertionError(f'access unexpectedly succeeded for {name!r} with mode {mode:#x}')
    finally:
        fs.close()

print('PASS: guest data volume uses a private copy-on-write overlay')
