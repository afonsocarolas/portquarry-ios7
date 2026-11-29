"""ARM Darwin kevent layouts and guest-owned event queues."""
import errno
import os
import select
import struct
import time

import guest_clock
from dataclasses import dataclass

from guest_socket import NetworkSocket

KEVENT32 = struct.Struct('<IhHIiI')
KEVENT64 = struct.Struct('<QhHIqQQQ')
TIMESPEC32 = struct.Struct('<ii')
EVFILT_READ = -1
EVFILT_WRITE = -2
EVFILT_PROC = -5
EVFILT_SIGNAL = -6
EVFILT_TIMER = -7
EVFILT_MACHPORT = -8
EVFILT_FS = -9
EVFILT_USER = -10
EVFILT_VM = -12
EVFILT_MEMORYSTATUS = -14
EV_ADD = 0x0001
EV_DELETE = 0x0002
EV_ENABLE = 0x0004
EV_DISABLE = 0x0008
EV_ONESHOT = 0x0010
EV_CLEAR = 0x0020
EV_RECEIPT = 0x0040
EV_DISPATCH = 0x0080
EV_ERROR = 0x4000
EV_EOF = 0x8000
NOTE_TRIGGER = 0x01000000
NOTE_EXIT = 0x80000000
NOTE_REAP = 0x10000000
NOTE_EXITSTATUS = 0x04000000
NOTE_VM_PRESSURE = 0x80000000
NOTE_MEMORYSTATUS_PRESSURE_NORMAL = 0x01
NOTE_MEMORYSTATUS_PRESSURE_WARN = 0x02
NOTE_MEMORYSTATUS_PRESSURE_CRITICAL = 0x04
MEMORYSTATUS_PRESSURE_MASK = (NOTE_MEMORYSTATUS_PRESSURE_NORMAL | NOTE_MEMORYSTATUS_PRESSURE_WARN
                              | NOTE_MEMORYSTATUS_PRESSURE_CRITICAL)
MACH_RCV_MSG = 0x02
MACH_RCV_OPTIONS = MACH_RCV_MSG | 0x04 | 0xff000000  # Include MACH_RCV_LARGE and the trailer.
MAX_EVENTS = 1024
DARWIN_NSIG = 32


@dataclass
class EventWait:
    queue: 'EventQueue'
    address: int
    capacity: int
    deadline: float | None

    def poll(self, cpu, now, thread):
        count = self.queue.poll(cpu, self.address, self.capacity, thread=thread)
        if count or (self.deadline is not None and now >= self.deadline):
            return count
        return None


@dataclass
class VMNote:
    flags: int
    interest: int
    udata: int
    enabled: bool = True
    pending: int = 0


@dataclass
class MachPortNote:
    flags: int
    udata: int
    receive_options: int = 0
    buffer: tuple = (0, 0)
    enabled: bool = True
    delivered: int | None = None


@dataclass
class QueueNote:
    target: 'EventQueue'
    flags: int
    udata: int
    enabled: bool = True
    delivered: bool = False


@dataclass
class ProcessNote:
    interest: int
    udata: int
    enabled: bool = True


@dataclass
class SignalNote:
    flags: int
    udata: int
    enabled: bool = True
    pending: int = 0


class EventQueue:
    def __init__(self, port_sets, mach_event, descriptor, processes, *, mach_receive=None):
        self.backend = select.kqueue()
        self.host_notes = {}
        self.layout = None
        self.vm_notes = {}
        self.mach_notes = {}
        self.fs_notes = set()
        self.read_notes = {}
        self.socket_notes = {}
        self.socket_idents = {}
        self.process_notes = {}
        self.signal_notes = {}
        self.port_sets = port_sets
        self.mach_event = mach_event
        self.mach_receive = mach_receive
        self.descriptor = descriptor
        self.processes = processes

    def close(self):
        self.backend.close()
        for descriptor in tuple(self.socket_notes):
            self.drop_socket_note(descriptor)

    def close_descriptor(self, fd):
        for filt in (EVFILT_READ, EVFILT_WRITE):
            key = (fd, filt)
            if key in self.socket_notes:
                self.drop_socket_note(key)

    def drop_socket_note(self, key):
        watch = self.socket_notes.pop(key)
        del self.socket_idents[watch, key[1]]
        os.close(watch)

    def fileno(self):
        return self.backend.fileno()

    def pending_count(self):
        if self.backend.closed:
            return 0
        vm = sum(bool(note.pending) for note in self.vm_notes.values() if note.enabled)
        mach = sum(self.mach_event(name) is not None for name, note in self.mach_notes.items() if note.enabled)
        nested = sum(bool(count) for _, _, count in self.ready_child_queues())
        processes = sum(1 for _ in self.exited_processes())
        signals = sum(bool(note.pending) for note in self.signal_notes.values() if note.enabled)
        return vm + mach + nested + processes + signals + bool(select.select([self.backend], [], [], 0)[0])

    def exited_processes(self):
        for pid, note in self.process_notes.items():
            interest = note.interest & (NOTE_EXIT | NOTE_REAP | NOTE_EXITSTATUS)
            if note.enabled and interest and (status := self.processes.get(pid)) is not None:
                yield pid, note, interest, status

    def backend_descriptors(self):
        return {queue.fileno() for queue in self.nested_queues(enabled_only=True) if not queue.backend.closed}

    def nested_queues(self, *, enabled_only=False):
        queue_set = set()
        remaining = [self]
        while remaining:
            queue = remaining.pop()
            if queue not in queue_set:
                queue_set.add(queue)
                remaining.extend(note.target for note in queue.read_notes.values()
                                 if not enabled_only or note.enabled)
        return queue_set

    def ready_child_queues(self):
        for fd, note in self.read_notes.items():
            if not note.enabled:
                continue
            count = note.target.pending_count()
            if not count:
                note.delivered = False
            elif not note.flags & EV_CLEAR or not note.delivered:
                yield fd, note, count

    def vm_pressure(self):
        for (_, filt), note in self.vm_notes.items():
            # The guest invokes this when its address space is exhausted.
            pressure = NOTE_VM_PRESSURE if filt == EVFILT_VM else NOTE_MEMORYSTATUS_PRESSURE_CRITICAL
            note.pending |= note.interest & pressure

    def deliver_signal(self, number):
        note = self.signal_notes.get(number)
        if note is not None:
            max_count = (1 << (31 if self.layout is KEVENT32 else 63)) - 1
            note.pending = min(note.pending + 1, max_count)

    def change_vm(self, ident, filt, flags, fflags, udata):
        key = ident, filt
        current = self.vm_notes.get(key)
        if flags & EV_DELETE:
            if current is None:
                return errno.ENOENT
            del self.vm_notes[key]
            return 0
        if flags & EV_ADD:
            if filt == EVFILT_VM and fflags != NOTE_VM_PRESSURE:
                return errno.EINVAL
            if filt == EVFILT_MEMORYSTATUS and not fflags & MEMORYSTATUS_PRESSURE_MASK:
                return errno.ENOTSUP
            current = VMNote((flags | EV_CLEAR) & (EV_CLEAR | EV_ONESHOT | EV_DISPATCH),
                             fflags, udata)
            self.vm_notes[key] = current
        elif current is None:
            return errno.ENOENT
        if flags & EV_ENABLE:
            current.enabled = True
        if flags & EV_DISABLE:
            current.enabled = False
        return 0

    def change(self, ident, filt, flags, fflags, data, udata, *extensions):
        if filt == EVFILT_MACHPORT:
            return self.change_mach_port(ident, flags, fflags, udata, extensions)
        if any(extensions):
            raise ValueError(f'unsupported kevent extensions for filter {filt}')
        if filt in (EVFILT_VM, EVFILT_MEMORYSTATUS):
            return self.change_vm(ident, filt, flags, fflags, udata)
        if filt in (EVFILT_READ, EVFILT_WRITE):
            target = self.descriptor(ident)
            if isinstance(target, NetworkSocket):
                return self.change_socket(ident, filt, flags, fflags, data, udata, target)
            if filt == EVFILT_READ:
                return self.change_queue_read(ident, flags, fflags, udata)
            return errno.EBADF if target is None else errno.EINVAL
        if filt == EVFILT_PROC:
            return self.change_proc(ident, flags, fflags, udata)
        if filt == EVFILT_SIGNAL:
            return self.change_signal(ident, flags, udata)
        if filt == EVFILT_FS:
            # The guest's system and data mounts stay attached for its lifetime.
            if flags & EV_DELETE:
                if ident not in self.fs_notes:
                    return errno.ENOENT
                self.fs_notes.remove(ident)
            elif flags & EV_ADD:
                self.fs_notes.add(ident)
            elif ident not in self.fs_notes:
                return errno.ENOENT
            return 0
        # These host filters have scalar identifiers. Other filters need the
        # guest descriptor, task or Mach-port namespace rather than the host's.
        if filt not in (EVFILT_TIMER, EVFILT_USER):
            raise ValueError(f'unsupported kevent filter {filt}')
        change = select.kevent(ident, filt, flags | EV_RECEIPT, fflags, data, udata)
        error = self.backend.control([change], 1, 0)[0].data
        if not error:
            # Remembered so that the notes can be registered again in another host queue.
            if flags & EV_DELETE:
                self.host_notes.pop((ident, filt), None)
            elif flags & EV_ADD or (ident, filt) in self.host_notes:
                self.host_notes[ident, filt] = self.host_note_after(self.host_notes.get((ident, filt)), flags, fflags,
                                                                    data, udata)
        return error

    @staticmethod
    def host_note_after(previous, flags, fflags, data, udata):
        """What a timer or user note looks like after one more change, as `(flags, fflags, data, udata)`."""
        if previous is None or flags & EV_ADD:
            kept = flags & ~(EV_ENABLE | EV_DISABLE | EV_RECEIPT)
            return (kept | (EV_DISABLE if flags & EV_DISABLE else 0), fflags, data, udata)
        old_flags, old_fflags, old_data, _ = previous
        if flags & EV_ENABLE:
            old_flags &= ~EV_DISABLE
        if flags & EV_DISABLE:
            old_flags |= EV_DISABLE
        return (old_flags, old_fflags, old_data, udata)

    def __getstate__(self):
        if self.socket_notes:
            raise TypeError('a kqueue that watches sockets cannot be saved')
        state = dict(self.__dict__)
        state['backend'] = None if self.backend.closed else True
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        open_queue = self.backend
        self.backend = select.kqueue()
        if not open_queue:
            self.backend.close()
            return
        for (ident, filt), (flags, fflags, data, udata) in self.host_notes.items():
            # A user note that had been triggered and not yet read is not triggered again; timers
            # start a full period from now.
            fflags_now = fflags & ~NOTE_TRIGGER if filt == EVFILT_USER else fflags
            self.backend.control([select.kevent(ident, filt, flags | EV_ADD | EV_RECEIPT, fflags_now, data, udata)], 1, 0)

    def change_socket(self, fd, filt, flags, fflags, data, udata, target):
        key = fd, filt
        watch = self.socket_notes.get(key)
        new = watch is None
        if new:
            if not flags & EV_ADD or flags & EV_DELETE:
                return errno.ENOENT
            try:
                watch = os.dup(target.fileno())
            except OSError as exc:
                return exc.errno

        change = select.kevent(watch, filt, flags | EV_RECEIPT, fflags, data, udata)
        try:
            error = self.backend.control([change], 1, 0)[0].data
        except OSError as exc:
            error = exc.errno
        if new:
            if error:
                os.close(watch)
            else:
                self.socket_notes[key] = watch
                self.socket_idents[watch, filt] = fd
        elif not error and flags & EV_DELETE:
            self.drop_socket_note(key)
        return error

    def change_proc(self, pid, flags, fflags, udata):
        note = self.process_notes.get(pid)
        if flags & EV_DELETE:
            if note is None:
                return errno.ENOENT
            del self.process_notes[pid]
            return 0
        if flags & EV_ADD:
            if fflags & 0x07:  # The historical NOTE_TRACK, NOTE_TRACKERR and NOTE_CHILD flags.
                return errno.ENOTSUP
            if pid not in self.processes or self.processes[pid] is not None:
                return errno.ESRCH
            note = ProcessNote(fflags, udata)
            self.process_notes[pid] = note
        elif note is None:
            return errno.ENOENT
        if flags & EV_ENABLE:
            note.enabled = True
        if flags & EV_DISABLE:
            note.enabled = False
        return 0

    def change_signal(self, number, flags, udata):
        if not 1 <= number < DARWIN_NSIG:
            return errno.EINVAL
        note = self.signal_notes.get(number)
        if flags & EV_DELETE:
            if note is None:
                return errno.ENOENT
            del self.signal_notes[number]
            return 0
        if note is None:
            if not flags & EV_ADD:
                return errno.ENOENT
            note = SignalNote(flags | EV_CLEAR, udata)
            self.signal_notes[number] = note
        note.udata = udata
        if flags & EV_DISABLE:
            note.enabled = False
        elif flags & EV_ENABLE:
            note.enabled = True
        return 0

    def change_mach_port(self, ident, flags, fflags, udata, extensions):
        current = self.mach_notes.get(ident)
        if flags & EV_DELETE:
            if current is None:
                return errno.ENOENT
            del self.mach_notes[ident]
            return 0
        if flags & EV_ADD:
            if ident not in self.port_sets:
                return errno.ENOENT
            if fflags:
                if fflags & ~MACH_RCV_OPTIONS or not fflags & MACH_RCV_MSG or self.layout is not KEVENT64:
                    return errno.EINVAL
                if len(extensions) != 2 or any(not 0 < value < 2**32 for value in extensions):
                    return errno.EINVAL
                if self.mach_receive is None:
                    return errno.ENOTSUP
            elif any(extensions):
                return errno.EINVAL
            current = MachPortNote(flags & (EV_CLEAR | EV_ONESHOT | EV_DISPATCH), udata,
                                   fflags, extensions if fflags else (0, 0))
            self.mach_notes[ident] = current
        elif current is None:
            return errno.ENOENT
        elif fflags or any(extensions):
            return errno.EINVAL
        if flags & EV_ENABLE:
            current.enabled = True
        if flags & EV_DISABLE:
            current.enabled = False
        return 0

    def change_queue_read(self, fd, flags, fflags, udata):
        note = self.read_notes.get(fd)
        if flags & EV_DELETE:
            if note is None:
                return errno.ENOENT
            del self.read_notes[fd]
            return 0
        if flags & EV_ADD:
            target = self.descriptor(fd)
            if target is None:
                return errno.EBADF
            if not isinstance(target, EventQueue):
                return errno.ENOTSUP
            if fflags or self in target.nested_queues():
                return errno.EINVAL
            note = QueueNote(target, flags & (EV_CLEAR | EV_ONESHOT | EV_DISPATCH), udata)
            self.read_notes[fd] = note
        elif note is None:
            return errno.ENOENT
        if flags & EV_ENABLE:
            note.enabled = True
        if flags & EV_DISABLE:
            note.enabled = False
        return 0

    def submit(self, cpu, layout, changes, change_count, events, event_count, timeout, trace, *, thread=None):
        if change_count > MAX_EVENTS or event_count > MAX_EVENTS:
            raise OSError(errno.EINVAL, 'invalid kevent count')
        if (change_count and not changes) or (event_count and not events):
            raise OSError(errno.EFAULT, 'missing kevent pointer')
        if self.layout is not None and self.layout is not layout:
            raise OSError(errno.EINVAL, 'cannot mix kevent and kevent64 on one queue')
        wait_deadline = None
        immediate = False
        if timeout:
            sec, nsec = TIMESPEC32.unpack(cpu.mem_read(timeout, TIMESPEC32.size))
            if sec < 0 or not 0 <= nsec < 1_000_000_000:
                raise OSError(errno.EINVAL, 'invalid kevent timeout')
            immediate = not (sec or nsec)
            wait_deadline = guest_clock.monotonic() + sec + nsec / 1_000_000_000

        self.layout = layout
        replies = 0
        if change_count:
            raw = cpu.mem_read(changes, change_count * layout.size)
            for ident, filt, flags, fflags, data, udata, *extensions in layout.iter_unpack(raw):
                flags &= 0x0FFF  # EV_SYSFLAGS are kernel-owned.
                trace(f'kevent change ident={ident} filter={filt} flags=0x{flags:x} fflags=0x{fflags:x}')
                error = self.change(ident, filt, flags, fflags, data, udata, *extensions)
                if (error or flags & EV_RECEIPT) and replies < event_count:
                    self.write(cpu, events, replies, (ident, filt, EV_ERROR, fflags, error, udata))
                    replies += 1
                elif error:
                    raise OSError(error, 'kevent change failed')
        if replies or not event_count:
            return replies
        ready = self.poll(cpu, events, event_count, thread=thread)
        return ready if ready or immediate else EventWait(self, events, event_count, wait_deadline)

    def poll(self, cpu, address, capacity, *, thread=None):
        if self.backend.closed:
            raise OSError(errno.EBADF, 'closed kqueue')
        ready = self.backend.control(None, capacity, 0)
        for index, event in enumerate(ready):
            fd = self.socket_idents.get((event.ident, event.filter))
            ident = event.ident if fd is None else fd
            if fd is not None and event.flags & EV_ONESHOT:
                self.drop_socket_note((fd, event.filter))
            elif fd is None and (event.ident, event.filter) in self.host_notes:
                if event.flags & EV_ONESHOT:
                    del self.host_notes[event.ident, event.filter]
                elif event.flags & EV_DISPATCH:
                    note = self.host_notes[event.ident, event.filter]
                    self.host_notes[event.ident, event.filter] = (note[0] | EV_DISABLE, *note[1:])
            fields = (ident, event.filter, event.flags & ~EV_RECEIPT, event.fflags, event.data, event.udata)
            self.write(cpu, address, index, fields)
        count = len(ready)
        for (ident, filt), note in tuple(self.vm_notes.items()):
            if count == capacity:
                break
            if not (note.enabled and note.pending):
                continue
            self.write(cpu, address, count, (ident, filt, note.flags, note.pending, 0, note.udata))
            count += 1
            note.pending = 0
            if note.flags & EV_ONESHOT:
                del self.vm_notes[ident, filt]
            elif note.flags & EV_DISPATCH:
                note.enabled = False
        for ident, note in tuple(self.mach_notes.items()):
            if count == capacity:
                break
            if not note.enabled or (event := self.mach_event(ident)) is None:
                continue
            sequence, member = event
            if note.flags & EV_CLEAR and note.delivered == sequence:
                continue
            status, extensions = 0, (0, 0)
            if note.receive_options:
                buffer, length = note.buffer
                status, size = self.mach_receive(ident, buffer, length, note.receive_options, thread)
                member, extensions = 0, (buffer, size)
            self.write(cpu, address, count, (ident, EVFILT_MACHPORT, note.flags, status, member, note.udata),
                       extensions=extensions)
            count += 1
            note.delivered = sequence
            if note.flags & EV_ONESHOT:
                del self.mach_notes[ident]
            elif note.flags & EV_DISPATCH:
                note.enabled = False
        for pid, note, interest, status in tuple(self.exited_processes()):
            if count == capacity:
                break
            flags = EV_CLEAR | EV_EOF | EV_ONESHOT
            data = status if interest & NOTE_EXITSTATUS else 0
            self.write(cpu, address, count, (pid, EVFILT_PROC, flags, interest, data, note.udata))
            count += 1
            del self.process_notes[pid]
        for number, note in tuple(self.signal_notes.items()):
            if count == capacity:
                break
            if not (note.enabled and note.pending):
                continue
            self.write(cpu, address, count, (number, EVFILT_SIGNAL, note.flags, 0, note.pending, note.udata))
            count += 1
            note.pending = 0
            if note.flags & EV_ONESHOT:
                del self.signal_notes[number]
            elif note.flags & EV_DISPATCH:
                note.enabled = False
        if count < capacity:
            for fd, note, pending in tuple(self.ready_child_queues()):
                self.write(cpu, address, count, (fd, EVFILT_READ, note.flags, 0, pending, note.udata))
                count += 1
                note.delivered = True
                if note.flags & EV_ONESHOT:
                    del self.read_notes[fd]
                elif note.flags & EV_DISPATCH:
                    note.enabled = False
                if count == capacity:
                    break
        return count

    def write(self, cpu, address, index, fields, *, extensions=(0, 0)):
        if self.layout is KEVENT64:
            fields += extensions
        cpu.mem_write(address + index * self.layout.size, self.layout.pack(*fields))
