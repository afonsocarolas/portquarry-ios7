"""Named Darwin shared-memory objects scoped to one emulated guest."""
import ctypes
import errno
import fcntl
import io
import mmap
import os
import stat
from tempfile import TemporaryFile

from unicorn import UC_HOOK_MEM_READ


def mappings_after_unmap(ranges, first, end):
    remaining = []
    for low, high in ranges:
        if low < end and first < high:
            if low < first:
                remaining.append((low, first))
            if end < high:
                remaining.append((end, high))
        else:
            remaining.append((low, high))
    return remaining


class FileView:
    def __init__(self, file, offset, size, *, readonly=False):
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.ENODEV, 'shared mapping requires a regular file')
        self.identity = info.st_dev, info.st_ino
        # Where the file is, for mapping it again after the guest has been saved and restored.
        self.host_path = os.fsdecode(fcntl.fcntl(file.fileno(), fcntl.F_GETPATH, bytes(1024)).rstrip(b'\0'))
        self.readonly = readonly
        self.size = size
        self.offset = offset
        # A mapping may run to the end of the page that holds the end of the file.
        if offset + size > (info.st_size + 4095) & -4096:
            raise OSError(errno.EINVAL, 'shared mapping extends past the guest file')
        self.read_descriptor = os.dup(file.fileno()) if readonly else None
        try:
            self.buffer = mmap.mmap(-1, size) if readonly else None
        except OSError:
            os.close(self.read_descriptor)
            raise
        self.pointer = None
        if readonly:
            self.pointer = ctypes.addressof(ctypes.c_char.from_buffer(self.buffer))
        else:
            host_offset = offset // mmap.ALLOCATIONGRANULARITY * mmap.ALLOCATIONGRANULARITY
            # Python refuses a length beyond the file; the host maps whole pages regardless, and
            # its pages are at least as large as the guest's, so the tail of the last page is there.
            self.buffer = mmap.mmap(file.fileno(), min(offset + size, info.st_size) - host_offset,
                                    access=mmap.ACCESS_WRITE, offset=host_offset)
            self.pointer = ctypes.addressof(ctypes.c_char.from_buffer(self.buffer, offset - host_offset))
        self.cpu = None
        self.address = None
        self.hook = None
        self.ranges = []

    @property
    def end(self):
        return self.offset + max(end for _, end in self.ranges) - self.address

    def attach(self, cpu, address, size):
        self.cpu = cpu
        self.address = address
        self.ranges.append((address, address + size))
        if self.read_descriptor is not None:
            self.hook = cpu.hook_add(UC_HOOK_MEM_READ, self.refresh_read, begin=address, end=address + size - 1)

    def refresh_read(self, cpu, _access, address, size, _value, _data):
        for first, end in self.ranges:
            low, high = max(first, address), min(end, address + size)
            if low < high:
                self.refresh(low, high)

    def refresh(self, first, end):
        # Keep a stable host-owned shadow mapping for the lifetime of the
        # guest view. Reading the file never writes through to it.
        for address in range(first, end, 65536):
            length = min(65536, end - address)
            data = os.pread(self.read_descriptor, length, self.offset + address - self.address)
            self.buffer.seek(address - self.address)
            self.buffer.write(data.ljust(length, b'\0'))

    def flush(self):
        if self.read_descriptor is not None:
            for low, high in self.ranges:
                self.refresh(low, high)
        elif self.buffer is not None:
            self.buffer.flush()

    def close(self):
        if self.hook is not None:
            self.cpu.hook_del(self.hook)
        if self.read_descriptor is not None:
            os.close(self.read_descriptor)
        if self.buffer is not None:
            self.buffer.close()

    def remove(self, first, end):
        self.ranges = mappings_after_unmap(self.ranges, first, end)


class SharedObject:
    def __init__(self):
        self.file = TemporaryFile()
        self.buffer = None
        self.length = 0

    def truncate(self, length, allocation_size):
        if self.buffer is not None or not length:
            raise OSError(errno.EINVAL, 'invalid shared-memory size change')
        host_size = (allocation_size + mmap.PAGESIZE - 1) & -mmap.PAGESIZE
        os.ftruncate(self.file.fileno(), host_size)
        try:
            self.buffer = mmap.mmap(self.file.fileno(), host_size, access=mmap.ACCESS_WRITE)
        except OSError:
            os.ftruncate(self.file.fileno(), 0)
            raise
        self.length = length

    def pointer(self, offset):
        return ctypes.addressof(ctypes.c_char.from_buffer(self.buffer, offset))

    def close(self):
        if self.buffer is not None:
            self.buffer.close()
        self.file.close()


class MachMemoryEntry(SharedObject):
    def __init__(self, length, protection, purgeable):
        super().__init__()
        try:
            self.truncate(length, length)
        except OSError:
            self.close()
            raise
        self.protection = protection
        self.purge_state = 0 if purgeable else None  # VM_PURGABLE_NONVOLATILE
        self.ranges = []

    def remove(self, first, end):
        self.ranges = mappings_after_unmap(self.ranges, first, end)


class RemapBacking(SharedObject):
    """Host storage shared by a set of virtual aliases in one task."""

    def __init__(self, data):
        super().__init__()
        try:
            self.truncate(len(data), len(data))
            self.buffer[:len(data)] = data
        except OSError:
            self.close()
            raise
        self.mappings = {}

    def offset_at(self, first, end):
        for (low, high), offset in self.mappings.items():
            if low <= first and end <= high:
                return offset + first - low
        return None

    def remove(self, first, end):
        self.mappings = {
            (start, stop): offset + start - low
            for (low, high), offset in self.mappings.items()
            for start, stop in mappings_after_unmap([(low, high)], first, end)
        }


class SharedDescriptor(io.RawIOBase):
    def __init__(self, backing, writable):
        super().__init__()
        self.backing = backing
        self.allow_write = writable

    def read(self, size):
        raise OSError(errno.ENOTSUP, 'shared-memory descriptors must be mapped')

    def write(self, data):
        raise OSError(errno.ENOTSUP, 'shared-memory descriptors must be mapped')


class SharedMemory:
    def __init__(self):
        self.objects = {}
        self.all_objects = []

    @staticmethod
    def check_name(name):
        if not name:
            raise OSError(errno.EINVAL, 'empty shared-memory name')
        if len(os.fsencode(name)) > 31:
            raise OSError(errno.ENAMETOOLONG, 'shared-memory name too long')

    def open(self, name, flags):
        self.check_name(name)
        if flags & ~0x0e03 or flags & 3 not in (0, 2):
            raise OSError(errno.EINVAL, 'invalid shared-memory open flags')
        existing = self.objects.get(name)
        if existing is None:
            if not flags & 0x0200:  # O_CREAT
                raise OSError(errno.ENOENT, 'shared-memory object does not exist')
            existing = SharedObject()
            self.objects[name] = existing
            self.all_objects.append(existing)
        elif flags & 0x0a00 == 0x0a00:  # O_CREAT | O_EXCL
            raise OSError(errno.EEXIST, 'shared-memory object already exists')
        elif flags & 0x0400 and existing.buffer is not None:
            raise OSError(errno.EINVAL, 'shared-memory object is already allocated')
        return SharedDescriptor(existing, bool(flags & 2))

    def unlink(self, name):
        self.check_name(name)
        if self.objects.pop(name, None) is None:
            raise OSError(errno.ENOENT, 'shared-memory object does not exist')

    def snapshot(self, name):
        backing = self.objects.get(name)
        if backing is None or backing.buffer is None:
            raise OSError(errno.ENOENT, f'guest shared memory is not initialized: {name}')
        return backing.buffer[:backing.length]

    def seed(self, name, data):
        with self.open(name, 0xa02) as descriptor:  # O_CREAT | O_EXCL | O_RDWR
            descriptor.backing.truncate(len(data), len(data))
            descriptor.backing.buffer[:len(data)] = data

    def close(self):
        for obj in self.all_objects:
            obj.close()
