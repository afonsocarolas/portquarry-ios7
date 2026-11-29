"""Where a guest's wall time goes, one line a second; turned on with PQ_PROFILE=1.

Sections nest: time spent in an inner section is not counted again in the outer one. Guest code
is what remains of a run of the interpreter once the kernel layer called from it is taken out.
"""
import os
from contextlib import contextmanager
import threading
import time

ENABLED = bool(os.environ.get('PQ_PROFILE'))
# Seconds per line; shorter intervals show where a moment such as an animation's start goes.
INTERVAL = float(os.environ.get('PQ_PROFILE_INTERVAL', '1'))
ORDER = ('render', 'guest', 'kernel', 'frame', 'deliver', 'idle')


class Profile:
    def __init__(self, name):
        self.name = name  # a callable: the process name is known only once the guest has started
        self.totals = {}
        self.counts = {}
        self.stack = []
        self.shown = []  # when each frame went to the screen
        self.started = time.perf_counter()

    def enter(self):
        self.stack.append([time.perf_counter(), 0.0])

    def leave(self, bucket):
        start, inner = self.stack.pop()
        elapsed = time.perf_counter() - start
        self.totals[bucket] = self.totals.get(bucket, 0.0) + elapsed - inner
        if self.stack:
            self.stack[-1][1] += elapsed

    def frame_shown(self):
        self.shown.append(time.perf_counter())

    def count(self, name, amount=1):
        self.counts[name] = self.counts.get(name, 0) + amount

    def tick(self):
        now = time.perf_counter()
        wall = now - self.started
        if wall < INTERVAL or self.stack:
            return
        known = sum(self.totals.values())
        parts = [f'{bucket} {self.totals[bucket] * 1000 / wall:.0f}' for bucket in ORDER if bucket in self.totals]
        parts.append(f'other {(wall - known) * 1000 / wall:.0f}')
        counts = ' '.join(f'{name} {value / wall:.0f}' for name, value in sorted(self.counts.items()))
        # Gaps between frames of one animation; a longer pause ends the animation.
        gaps = sorted(later - earlier for earlier, later in zip(self.shown, self.shown[1:]) if later - earlier < 0.25)
        if gaps:
            counts += (f'; frames {len(self.shown)}, gap ms median {gaps[len(gaps) // 2] * 1000:.0f}'
                       f' p90 {gaps[len(gaps) * 9 // 10] * 1000:.0f}')
        stamp = f' at {now % 1000:.2f}' if INTERVAL < 1 else ''
        print(f'[profile]{stamp} {self.name()}: ms per s: {", ".join(parts)}; per s: {counts}', flush=True)
        self.totals, self.counts, self.started = {}, {}, now
        self.shown = self.shown[-1:]


class Section:
    __slots__ = ('profile', 'bucket')

    def __init__(self, profile, bucket):
        self.profile, self.bucket = profile, bucket

    def __enter__(self):
        self.profile.enter()

    def __exit__(self, *_):
        self.profile.leave(self.bucket)


_local = threading.local()


def current():
    return getattr(_local, 'profile', None)


@contextmanager
def start(name):
    """The profile of a guest run on this thread, or None when profiling is off. A guest run
    nested in another one on the same thread has its own; the outer one goes on afterwards."""
    if not ENABLED:
        yield None
        return
    outer = current()
    _local.profile = Profile(name)
    try:
        yield _local.profile
    finally:
        _local.profile = outer


def section(bucket):
    """Times a section on this thread's profile; a no-op without one."""
    profile = current()
    return Section(profile, bucket) if profile is not None else _NOTHING


class _Nothing:
    def __enter__(self):
        pass

    def __exit__(self, *_):
        pass


_NOTHING = _Nothing()
