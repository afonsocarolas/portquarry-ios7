"""The monotonic clock of the kernel layer.

Deadlines of sleeping guest threads, timers and the guest's own uptime are all read from here.
It is the host's monotonic clock plus an offset, so that a guest restored from a saved state
(see guest_hibernate) finds the clock where it was when the state was saved, whatever the host's
clock says in the new process.
"""
import time

_offset_ns = 0


def monotonic():
    return (time.monotonic_ns() + _offset_ns) / 1e9


def monotonic_ns():
    return time.monotonic_ns() + _offset_ns


def resume_at(nanoseconds):
    """Makes the clock read `nanoseconds` now and run on from there."""
    global _offset_ns
    _offset_ns = nanoseconds - time.monotonic_ns()
