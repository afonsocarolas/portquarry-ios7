"""Check process exit delivery through a guest kqueue."""
import errno
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_queue import (
    EV_ADD, EV_CLEAR, EV_DISABLE, EV_ENABLE, EV_EOF, EV_ONESHOT, EVFILT_PROC,
    KEVENT64, NOTE_EXIT, NOTE_EXITSTATUS, EventQueue,
)


class Memory:
    def __init__(self):
        self.data = bytearray(KEVENT64.size)

    def mem_write(self, address, payload):
        self.data[address:address + len(payload)] = payload


processes = {43: None}
interest = NOTE_EXIT | NOTE_EXITSTATUS
memory = Memory()
with closing(EventQueue({}, lambda _: None, lambda _: None, processes)) as queue:
    queue.layout = KEVENT64
    assert queue.change(44, EVFILT_PROC, EV_ADD, interest, 0, 0) == errno.ESRCH
    assert queue.change(43, EVFILT_PROC, EV_ADD | EV_DISABLE, interest, 0, 0xab) == 0
    assert queue.pending_count() == 0
    processes[43] = 3 << 8
    assert queue.pending_count() == 0
    assert queue.change(43, EVFILT_PROC, EV_ENABLE, 0, 0, 0) == 0
    assert queue.pending_count() == 1
    assert queue.poll(memory, 0, 1) == 1
    assert KEVENT64.unpack(memory.data) == (43, EVFILT_PROC, EV_CLEAR | EV_ONESHOT | EV_EOF,
                                           interest, 3 << 8, 0xab, 0, 0)
    assert queue.poll(memory, 0, 1) == 0
    assert queue.change(43, EVFILT_PROC, EV_ADD, interest, 0, 0) == errno.ESRCH

print('PASS: guest process exit events preserve the wait status and registration data')
