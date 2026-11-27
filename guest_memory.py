"""Named Darwin shared-memory objects scoped to one emulated guest."""
import ctypes
import errno
import io
import mmap
import os
from tempfile import TemporaryFile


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

    def close(self):
        for obj in self.all_objects:
            obj.close()
