"""Translate host pointer and button input into GraphicsServices records."""
import math
import os
import select
import struct
import time

import guest_clock
from collections import deque
from urllib.parse import urlsplit


SYSTEM_EVENT_SERVICE = b'PurpleSystemEventPort'
SYSTEM_APP_EVENT_SERVICE = b'PurpleSystemAppPort'
GRAPHICS_EVENT_MESSAGE = 123
OPEN_URL_EVENT = 2006
MAX_OPEN_URL = 4096
EVENT_RECORD = struct.Struct('<2I4fIQ4I')
BUTTON_EVENTS = {b'home': 1000, b'power': 1010}
TOUCH_PHASES = {b'down': 1, b'move': 2, b'up': 6, b'cancel': 8}


class GuestInput:
    def __init__(self, descriptor, app_exit=None, *, app_ready=None, wallpaper_changed=None, initial_event=None):
        self.descriptor = descriptor
        self.app_exit = app_exit
        self.app_ready = app_ready
        self.wallpaper_changed = wallpaper_changed
        self.buffer = b''
        self.pending = deque(() if initial_event is None else (initial_event,))
        self.touch_active = False
        self.touch_identity = 0

    def poll(self, *, ios6=False):
        if self.pending or self.descriptor is None or not select.select([self.descriptor], [], [], 0)[0]:
            return
        data = os.read(self.descriptor, 4096)
        if not data:
            self.descriptor = None
            return
        lines = (self.buffer + data).split(b'\n')
        self.buffer = lines.pop()
        if len(self.buffer) > 128:
            self.buffer = b''
        for line in lines:
            if len(line) > 128:
                continue
            fields = line.split()
            if len(fields) == 3 and fields[0] == b'app_exit' and self.app_exit is not None:
                try:
                    pid, status = map(int, fields[1:])
                except ValueError:
                    continue
                if 0 < pid <= 32767 and 0 <= status <= 0xffff:
                    self.app_exit(pid, status)
            elif len(fields) == 2 and fields[0] == b'app_ready' and self.app_ready is not None:
                try:
                    pid = int(fields[1])
                except ValueError:
                    continue
                if 0 < pid <= 32767:
                    self.app_ready(pid)
            elif line == b'wallpaper_changed' and self.wallpaper_changed is not None:
                self.wallpaper_changed()
            elif (event := self.encode(fields, ios6=ios6)) is not None:
                self.pending.append(event)

    def encode(self, fields, *, ios6=False):
        if len(fields) == 2 and fields[0] in BUTTON_EVENTS and fields[1] in (b'down', b'up'):
            return self.record(BUTTON_EVENTS[fields[0]] + (fields[1] == b'up'), sender=0 if ios6 else 42)
        if len(fields) != 4 or fields[0] != b'touch' or fields[1] not in TOUCH_PHASES:
            return None
        try:
            x, y = map(float, fields[2:])
        except ValueError:
            return None
        if not math.isfinite(x) or not math.isfinite(y) or not (0 <= x < 320 and 0 <= y < 480):
            return None
        phase = fields[1]
        if phase == b'down':
            if self.touch_active:
                return None
            self.touch_active = True
            self.touch_identity = self.touch_identity % 255 + 1
        elif not self.touch_active:
            return None
        if phase in (b'up', b'cancel'):
            self.touch_active = False
        hand = bytearray(36)
        struct.pack_into('<I', hand, 0, TOUCH_PHASES[phase])
        struct.pack_into('<H', hand, 34, 1)  # iOS 5 stores the path count in the final halfword
        proximity = 3 if self.touch_active else 0  # in range and touching
        path = struct.pack('<4B4fI', 1, self.touch_identity, proximity, 0, 0.0, 0.0, x, y, 0)
        if ios6:
            path += bytes(4)  # GraphicsServices sends each 10A403 touch path in 28 bytes.
        return self.record(3001, x, y, bytes(hand) + path, sender=0)

    @staticmethod
    def record(kind, x=0.0, y=0.0, payload=b'', *, sender=42):
        return EVENT_RECORD.pack(kind, 0, 0.0, 0.0, x, y, 0, guest_clock.monotonic_ns(), 0, 0, sender, len(payload)) + payload


def open_url_event(url):
    if not url.isascii() or len(url) > MAX_OPEN_URL or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise ValueError('expected an ASCII HTTP or HTTPS URL of at most 4096 bytes')
    target = urlsplit(url)
    if target.scheme not in ('http', 'https') or not target.hostname:
        raise ValueError('expected an absolute HTTP or HTTPS URL')
    # The original iOS 6 GSEventSendApplicationOpenURL puts the UTF-8 URL after two zero words.
    return GuestInput.record(OPEN_URL_EVENT, payload=bytes(8) + url.encode('ascii') + b'\0', sender=0)
