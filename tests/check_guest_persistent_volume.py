"""Verify that local guest data survives a fresh launch without modifying firmware."""
import os
import errno
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guest_files import GuestDataVolume, GuestFiles, app_paths


with TemporaryDirectory(prefix='portquarry-persistence-test-') as temporary:
    directory = Path(temporary)
    root = directory / 'firmware'
    mobile = root / 'private/var/mobile'
    mobile.mkdir(parents=True)
    (root / 'var').symlink_to('private/var')
    (mobile / 'Applications').mkdir()
    (mobile / 'original.txt').write_text('stock')
    state = directory / 'device'
    bundle = directory / 'Sample.app'
    bundle.mkdir()
    (bundle / 'resource.txt').write_text('v1')
    app = SimpleNamespace(identifier='org.example.sample', path=bundle)
    container, _ = app_paths(app)

    first = GuestDataVolume(root, persistent_directory=state)
    try:
        GuestDataVolume(root, persistent_directory=state)
    except OSError as error:
        assert error.errno == errno.EBUSY
    else:
        raise AssertionError('a second process may not write the same guest data volume')
    files = GuestFiles(root, data_volume=first)
    files.install_app(app)
    first.wifi_powered = False
    with files.open_writable(f'{container}/Documents/save.txt', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600) as output:
        output.write(b'level 2')
    files.unlink('/var/mobile/original.txt')
    files.close()
    first.close()
    assert (mobile / 'original.txt').read_text() == 'stock'

    (bundle / 'resource.txt').write_text('v2')
    second = GuestDataVolume(root, persistent_directory=state)
    assert second.wifi_powered is False
    second.wifi_powered = True
    files = GuestFiles(root, data_volume=second)
    assert not files.path('/var/mobile/original.txt').exists()
    try:
        files.writable_path(f'{container}/Sample.app/resource.txt')
    except OSError as error:
        assert error.errno == errno.EROFS
    else:
        raise AssertionError('an installed app bundle became writable after restarting')
    files.install_app(app)
    assert files.path(f'{container}/Documents/save.txt').read_bytes() == b'level 2'
    assert files.path(f'{container}/Sample.app/resource.txt').read_text() == 'v2'
    files.close()
    second.close()
    third = GuestDataVolume(root, persistent_directory=state)
    assert third.wifi_powered is True
    third.close()

print('PASS: guest saves and deletions persist while firmware remains unchanged')
