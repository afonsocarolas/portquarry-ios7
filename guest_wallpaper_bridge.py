"""Relay saved wallpaper changes to a separately running SpringBoard guest."""
import time
from pathlib import Path


WALLPAPER_NOTIFICATION = b'com.apple.springboard.wallpaperchanged'
WALLPAPER_NAMES = ('LockBackground.cpbitmap', 'HomeBackground.cpbitmap',
                   'LockBackgroundThumbnail.jpg', 'HomeBackgroundThumbnail.jpg')


class WallpaperChangeMonitor:
    def __init__(self, data_directory, *, clock=time.monotonic):
        root = Path(data_directory).expanduser().resolve()
        self.paths = tuple(root / 'private/var/mobile/Library/SpringBoard' / name
                           for name in WALLPAPER_NAMES)
        self.clock = clock
        self.delivered = self.snapshot()
        self.observed = self.delivered
        self.changed_at = clock()

    def snapshot(self):
        states = []
        for path in self.paths:
            try:
                status = path.stat()
            except OSError:
                states.append(None)
            else:
                states.append((status.st_mtime_ns, status.st_size))
        return tuple(states)

    def poll(self):
        current = self.snapshot()
        if current != self.observed:
            self.observed = current
            self.changed_at = self.clock()
        if self.observed != self.delivered and self.clock() - self.changed_at >= 0.3:
            self.delivered = self.observed
            return True
        return False
