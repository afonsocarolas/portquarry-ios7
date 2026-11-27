"""Named Darwin shared-memory objects scoped to one emulated guest."""
import ctypes
import errno
import io
import mmap
import os
import stat
from tempfile import TemporaryFile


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
    def __init__(self, file, offset, size):
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.ENODEV, 'shared mapping requires a regular file')
        self.identity = info.st_dev, info.st_ino
        self.end = offset + size
        if self.end > info.st_size:
            raise OSError(errno.EINVAL, 'shared mapping extends past the guest file')
        host_offset = offset // mmap.ALLOCATIONGRANULARITY * mmap.ALLOCATIONGRANULARITY
        self.buffer = mmap.mmap(file.fileno(), self.end - host_offset, access=mmap.ACCESS_WRITE, offset=host_offset)
        self.pointer = ctypes.addressof(ctypes.c_char.from_buffer(self.buffer, offset - host_offset))
        self.ranges = []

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
