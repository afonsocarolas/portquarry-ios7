"""Keep SpringBoard's ordinary filesystem private while reading saved wallpaper."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator


with TemporaryDirectory(prefix='portquarry-wallpaper-test-') as temporary:
    workspace = Path(temporary)
    firmware = workspace / 'firmware'
    stock = firmware / 'private/var/mobile/Library/SpringBoard'
    stock.mkdir(parents=True)
    (firmware / 'var').symlink_to('private/var')
    (stock / 'ordinary.plist').write_bytes(b'stock')
    saved = workspace / 'device'
    wallpaper = saved / 'private/var/mobile/Library/SpringBoard'
    wallpaper.mkdir(parents=True)
    (wallpaper / 'LockBackground.cpbitmap').write_bytes(b'saved wallpaper')
    (wallpaper / 'ordinary.plist').write_bytes(b'other state')
    guest = Emulator(root=firmware, wallpaper_directory=saved)
    try:
        assert guest.guest_path('/var/mobile/Library/SpringBoard/LockBackground.cpbitmap').read_bytes() == b'saved wallpaper'
        assert guest.guest_path('/var/mobile/Library/SpringBoard/ordinary.plist').read_bytes() == b'stock'
        assert guest.filesystem.overlay is None
        assert not (saved / '.portquarry.lock').exists()
        (wallpaper / 'HomeBackground.cpbitmap').symlink_to(workspace / 'secret')
        (workspace / 'secret').write_bytes(b'outside data')
        assert not guest.guest_path('/var/mobile/Library/SpringBoard/HomeBackground.cpbitmap').exists()
    finally:
        guest.filesystem.close()

print('PASS: SpringBoard reads saved wallpaper without sharing or escaping guest data')
