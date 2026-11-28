"""Keep SpringBoard's ordinary filesystem private while reading saved wallpaper."""
import sys
import os
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator
from guest_input import GuestInput
from guest_notify import GuestNotify, Subscription
from guest_wallpaper_bridge import WALLPAPER_NOTIFICATION, WallpaperChangeMonitor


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

with TemporaryDirectory(prefix='portquarry-wallpaper-change-test-') as temporary:
    data = Path(temporary)
    now = [0.0]
    monitor = WallpaperChangeMonitor(data, clock=lambda: now[0])
    assert not monitor.poll()
    wallpaper = data / 'private/var/mobile/Library/SpringBoard/HomeBackground.cpbitmap'
    wallpaper.parent.mkdir(parents=True)
    wallpaper.write_bytes(b'first')
    assert not monitor.poll()
    now[0] = .2
    wallpaper.write_bytes(b'second image')
    assert not monitor.poll()
    now[0] = .51
    assert monitor.poll() and not monitor.poll()

    read_fd, write_fd = os.pipe()
    fired = []
    try:
        input_events = GuestInput(read_fd, wallpaper_changed=lambda: fired.append(True))
        os.write(write_fd, b'wallpaper_changed\n')
        input_events.poll(ios6=True)
        assert fired == [True]
    finally:
        os.close(read_fd)
        os.close(write_fd)

    posted = []
    notify = GuestNotify()
    notify.subscriptions[1] = Subscription(WALLPAPER_NOTIFICATION, port=0x205, token=42)
    notify.publish(WALLPAPER_NOTIFICATION, lambda *message: posted.append(message), lambda _: None)
    assert posted == [(0x205, 42)]

print('PASS: saved wallpaper changes cross the host input and guest notification bridge')
