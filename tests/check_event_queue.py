"""Check guest-owned process and memory event delivery through kqueue."""
import errno
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from event_queue import (
    EV_ADD, EV_CLEAR, EV_DELETE, EV_DISABLE, EV_ENABLE, EV_EOF, EV_ERROR, EV_ONESHOT,
    EV_RECEIPT, EVFILT_MEMORYSTATUS, EVFILT_PROC, EVFILT_VM, KEVENT64, NOTE_EXIT,
    NOTE_EXITSTATUS, NOTE_MEMORYSTATUS_PRESSURE_CRITICAL, NOTE_MEMORYSTATUS_PRESSURE_NORMAL,
    NOTE_MEMORYSTATUS_PRESSURE_WARN, NOTE_VM_PRESSURE, EventQueue,
)


class Memory:
    def __init__(self):
        self.data = bytearray(KEVENT64.size * 3)

    def mem_read(self, address, size):
        return self.data[address:address + size]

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
    assert KEVENT64.unpack_from(memory.data) == (43, EVFILT_PROC, EV_CLEAR | EV_ONESHOT | EV_EOF,
                                                interest, 3 << 8, 0xab, 0, 0)
    assert queue.poll(memory, 0, 1) == 0
    assert queue.change(43, EVFILT_PROC, EV_ADD, interest, 0, 0) == errno.ESRCH

print('PASS: guest process exit events preserve the wait status and registration data')

with closing(EventQueue({}, lambda _: None, lambda _: None, {})) as queue:
    flags = EV_ADD | EV_ENABLE | EV_CLEAR | EV_RECEIPT
    interest = NOTE_MEMORYSTATUS_PRESSURE_NORMAL | NOTE_MEMORYSTATUS_PRESSURE_WARN
    memory.mem_write(KEVENT64.size, KEVENT64.pack(0, EVFILT_MEMORYSTATUS, flags, interest, 0, 0xcd, 0, 0))
    assert queue.submit(memory, KEVENT64, KEVENT64.size, 1, 2 * KEVENT64.size, 1, 0, lambda _: None) == 1
    assert KEVENT64.unpack_from(memory.data, 2 * KEVENT64.size) == (
        0, EVFILT_MEMORYSTATUS, EV_ERROR, interest, 0, 0xcd, 0, 0)
    assert queue.pending_count() == 0

    assert queue.change(0, EVFILT_VM, EV_ADD, NOTE_VM_PRESSURE, 0, 0xef) == 0
    queue.vm_pressure()
    assert queue.poll(memory, 0, 2) == 1
    assert KEVENT64.unpack_from(memory.data) == (0, EVFILT_VM, EV_CLEAR, NOTE_VM_PRESSURE, 0, 0xef, 0, 0)

    critical = NOTE_MEMORYSTATUS_PRESSURE_CRITICAL
    assert queue.change(0, EVFILT_MEMORYSTATUS, EV_ADD, critical, 0, 0xcd) == 0
    queue.vm_pressure()
    assert queue.pending_count() == 2
    assert queue.poll(memory, 0, 2) == 2
    assert KEVENT64.unpack_from(memory.data) == (0, EVFILT_MEMORYSTATUS, EV_CLEAR, critical, 0, 0xcd, 0, 0)
    assert queue.poll(memory, 0, 2) == 0
    assert queue.change(0, EVFILT_MEMORYSTATUS, EV_DELETE, 0, 0, 0) == 0
    assert queue.change(0, EVFILT_MEMORYSTATUS, EV_DELETE, 0, 0, 0) == errno.ENOENT

print('PASS: guest memory status registration and filtered critical pressure delivery')
