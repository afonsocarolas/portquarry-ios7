"""Save a running guest to a file and bring it back in another host process.

Starting the original SpringBoard takes many seconds of interpreted start-up work. When the
session is put away instead, the state of the guest is written to a file: the kernel layer's
objects, every thread's registers and the guest's memory. The next session reads the file and
goes on from there.

The file is only valid for the disk it was written against, so it is treated like a hibernation
image: it is written while the guest stands still, and it is deleted the moment a session goes
on running, restored from it or not. A file that survives belongs to a guest that has done
nothing since.

What is saved is the emulator's object graph, by pickle, with these exceptions:

- the interpreter core: memory and hooks are written separately and put into a new core;
- host resources (open files, file mappings, shared-memory files, kqueues), which are opened
  again from what their owners know about them;
- functions defined inside other functions, which the kernel layer uses as hook callbacks: they
  are found again by name in the same source, and get their captured variables back;
- the session that owns the guest, which the new session stands in for.

Anything else that cannot be saved (a socket, a helper thread) makes `save` raise `Unsaveable`,
and the guest simply starts the long way next time. Only the interpreter can do this; Unicorn's
memory cannot be handed over in this way.
"""
import ctypes
import fcntl
import hashlib
import importlib
import io
import mmap
import os
import pickle
import shutil
import stat
import struct
import sys
import tempfile
import types
import weakref
from pathlib import Path
from tempfile import TemporaryFile
from weakref import WeakSet

import guest_clock
from guest_memory import FileView, SharedObject

MAGIC = b'PortQuarry hibernation 1\n'
PAGE = 4096
ZERO_PAGE = bytes(PAGE)
CACHE = 'System/Library/Caches/com.apple.dyld/dyld_shared_cache_armv7'


class Unsaveable(Exception):
    """The guest holds something that cannot be written to a file."""


def build_identity():
    """Changes whenever the code that wrote a file may differ from the code that reads it."""
    digest = hashlib.sha256()
    here = Path(__file__).resolve().parent
    # An app may carry the modules compiled only.
    for source in sorted([*here.glob('*.py'), *here.glob('*.pyc'), *here.glob('__pycache__/*.pyc')]):
        digest.update(source.name.encode())
        digest.update(source.read_bytes())
    import unicorn

    try:
        info = os.stat(unicorn._library_path())
        digest.update(f'{info.st_size} {info.st_mtime_ns}'.encode())
    except (AttributeError, OSError):
        pass
    digest.update(sys.version.encode())
    return digest.hexdigest()


# Functions defined inside functions.

def _code_of(module_name, qualified_name, line):
    """The code object of the function `qualified_name` of a module, which may be a nested one."""
    outer, *inner = qualified_name.split('.<locals>.')
    target = importlib.import_module(module_name)
    for part in outer.split('.'):
        target = target.__dict__[part] if isinstance(target, type) else getattr(target, part)
    while not isinstance(target, types.FunctionType):
        target = getattr(target, '__func__', None) or getattr(target, '__wrapped__', None) or getattr(target, 'fget')
    code = target.__code__
    for depth, part in enumerate(inner):
        last = depth == len(inner) - 1
        found = [constant for constant in code.co_consts if isinstance(constant, types.CodeType)
                 and constant.co_name == part.rsplit('.', 1)[-1] and (not last or constant.co_firstlineno == line)]
        if len(found) != 1:
            raise pickle.UnpicklingError(f'{module_name}.{qualified_name} is not where it was')
        code = found[0]
    return code


def _nested_function(module_name, qualified_name, line):
    code = _code_of(module_name, qualified_name, line)
    cells = tuple(types.CellType() for _ in code.co_freevars)
    module = importlib.import_module(module_name)
    return types.FunctionType(code, module.__dict__, code.co_name, None, cells)


_set_closure = ctypes.pythonapi.PyFunction_SetClosure
_set_closure.argtypes = [ctypes.py_object, ctypes.py_object]
_set_closure.restype = ctypes.c_int


def _fill_function(function, state):
    cells, defaults, keyword_defaults, attributes = state
    if cells is not None and _set_closure(function, cells):
        raise pickle.UnpicklingError(f'could not restore the variables of {function.__qualname__}')
    function.__defaults__ = defaults
    function.__kwdefaults__ = keyword_defaults
    function.__dict__.update(attributes)


def _new_cell():
    return types.CellType()


def _fill_cell(cell, state):
    cell.cell_contents = state[0]


# Host resources.

def _host_path(descriptor):
    return os.fsdecode(fcntl.fcntl(descriptor, fcntl.F_GETPATH, bytes(1024)).rstrip(b'\0'))


def _reopen(path, flags, mode, buffered, position):
    descriptor = os.open(path, flags)
    file = open(descriptor, mode, buffering=-1 if buffered else 0)
    file.seek(position)
    return file


def _new_instance(kind):
    return kind.__new__(kind)


# Host addresses of the buffers restored so far, by the number the writer gave each of them.
_restored_buffers = {}


def _fill_shared_object(shared, state):
    attributes, data, number = state
    shared.__dict__.update(attributes)
    shared.file = TemporaryFile()
    shared.buffer = None
    if data is not None:
        os.ftruncate(shared.file.fileno(), len(data))
        shared.buffer = mmap.mmap(shared.file.fileno(), len(data), access=mmap.ACCESS_WRITE)
        shared.buffer[:] = data
        _restored_buffers[number] = _buffer_address(shared.buffer)


def _fill_file_view(view, state):
    attributes, number, detached = state
    view.__dict__.update(attributes)
    view.read_descriptor = None
    if detached is not None:
        # The guest had removed the file; what it had mapped lives on in memory only.
        view.buffer = mmap.mmap(-1, view.size)
        view.buffer[:len(detached)] = detached
        view.pointer = ctypes.addressof(ctypes.c_char.from_buffer(view.buffer))
        if view.readonly:
            with TemporaryFile() as file:
                os.pwrite(file.fileno(), detached, view.offset)
                view.read_descriptor = os.dup(file.fileno())
    elif view.readonly:
        view.read_descriptor = os.open(view.host_path, os.O_RDONLY)
        view.buffer = mmap.mmap(-1, view.size)
        view.pointer = ctypes.addressof(ctypes.c_char.from_buffer(view.buffer))
        view.flush()
    else:
        with open(view.host_path, 'rb+') as file:
            start = view.offset // mmap.ALLOCATIONGRANULARITY * mmap.ALLOCATIONGRANULARITY
            length = min(view.offset + view.size, os.fstat(file.fileno()).st_size) - start
            view.buffer = mmap.mmap(file.fileno(), length, access=mmap.ACCESS_WRITE, offset=start)
        view.pointer = ctypes.addressof(ctypes.c_char.from_buffer(view.buffer, view.offset - start))
    _restored_buffers[number] = view.pointer


def _mapped_bytes(view):
    """What a file view holds in host memory."""
    if view.readonly:
        return bytes(view.buffer)
    start = view.offset // mmap.ALLOCATIONGRANULARITY * mmap.ALLOCATIONGRANULARITY
    return ctypes.string_at(view.pointer, len(view.buffer) - (view.offset - start))


def _still_there(view):
    try:
        info = os.stat(view.host_path)
    except OSError:
        return False
    return (info.st_dev, info.st_ino) == view.identity


class RestoredDirectory:
    """Stands in for the `TemporaryDirectory` a saved guest kept its files in, at the same place."""

    def __init__(self, name):
        self.name = name
        self._finalizer = weakref.finalize(self, shutil.rmtree, name, ignore_errors=True)

    def cleanup(self):
        self._finalizer()


def _files_beside(path):
    """Where the directories of a saved guest are kept: next to its file."""
    return Path(path).with_name(Path(path).name + '.files')


def discard(path):
    """Removes a saved guest and everything that belongs to it."""
    for leftover in (Path(path), Path(path).with_name(Path(path).name + '.partial')):
        leftover.unlink(missing_ok=True)
    shutil.rmtree(_files_beside(path), ignore_errors=True)


def _buffer_address(buffer):
    return ctypes.addressof(ctypes.c_char.from_buffer(buffer))


def _module_constants():
    """Objects that the kernel layer's modules define at their top level, by identity.

    Record layouts, sentinels and the like are compared with `is`, so a restored guest has to
    refer to the ones of its new process instead of getting copies.
    """
    here = Path(__file__).resolve().parent
    constants = {}
    for module in list(sys.modules.values()):
        location = getattr(module, '__file__', None)
        if location is None or Path(location).resolve().parent != here:
            continue
        for name, value in vars(module).items():
            kind = type(value)
            if isinstance(value, (type, types.ModuleType, types.FunctionType, types.BuiltinFunctionType)):
                continue
            if kind.__module__ == 'builtins' or getattr(value, '__module__', None) == 'typing':
                continue
            constants.setdefault(id(value), (module.__name__, name, value))
    return constants


def _module_constant(module, name):
    return getattr(importlib.import_module(module), name)


class Saver(pickle.Pickler):
    def __init__(self, file, emulator, session):
        super().__init__(file, protocol=5)
        self.emulator = emulator
        self.session = session
        self.constants = _module_constants()
        # Host memory that guest pages may be mapped from, as `(first address, length)` in the order met.
        self.buffers = []
        # Temporary directories the guest keeps files in; their contents are saved beside the file.
        self.directories = []

    def persistent_id(self, obj):
        if obj is self.emulator.cpu:
            return 'cpu'
        if obj is self.session:
            return 'session'
        if obj is self.emulator.cache_backing and obj is not None:
            return 'cache'
        for name in ('stdout', 'stderr'):
            stream = getattr(sys, name)
            if obj is stream:
                return name
            if obj is getattr(stream, 'buffer', None):
                return f'{name}.buffer'
        return None

    def reducer_override(self, obj):  # noqa: C901 - one case per kind of object
        kind = type(obj)
        constant = self.constants.get(id(obj))
        if constant is not None and constant[2] is obj:
            return _module_constant, constant[:2]
        if kind is types.FunctionType:
            if '<locals>' not in obj.__qualname__ and obj.__name__ != '<lambda>':
                return NotImplemented
            state = (obj.__closure__, obj.__defaults__, obj.__kwdefaults__, dict(obj.__dict__))
            return (_nested_function, (obj.__module__, obj.__qualname__, obj.__code__.co_firstlineno), state, None, None,
                    _fill_function)
        if kind is types.CellType:
            try:
                contents = obj.cell_contents
            except ValueError:
                return _new_cell, ()
            return _new_cell, (), (contents,), None, None, _fill_cell
        if kind in (tempfile.TemporaryDirectory, RestoredDirectory):
            self.directories.append(obj.name)
            return RestoredDirectory, (obj.name,)
        if kind is types.ModuleType:
            return importlib.import_module, (obj.__name__,)
        if isinstance(obj, FileView):
            self.buffers.append((obj.pointer, obj.size))
            attributes = {key: value for key, value in obj.__dict__.items()
                          if key not in ('buffer', 'pointer', 'read_descriptor')}
            detached = None if _still_there(obj) else _mapped_bytes(obj)
            return _new_instance, (kind,), (attributes, len(self.buffers) - 1, detached), None, None, _fill_file_view
        if isinstance(obj, SharedObject):
            data = number = None
            if obj.buffer is not None:
                data = bytes(obj.buffer)
                self.buffers.append((_buffer_address(obj.buffer), len(obj.buffer)))
                number = len(self.buffers) - 1
            attributes = {key: value for key, value in obj.__dict__.items() if key not in ('buffer', 'file')}
            return _new_instance, (kind,), (attributes, data, number), None, None, _fill_shared_object
        if isinstance(obj, (io.FileIO, io.BufferedReader, io.BufferedRandom, io.BufferedWriter)):
            info = os.fstat(obj.fileno())
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISCHR(info.st_mode)) or not info.st_nlink:
                raise Unsaveable(f'an open file that cannot be opened again: {obj!r}')
            flags = fcntl.fcntl(obj.fileno(), fcntl.F_GETFL) & (os.O_ACCMODE | os.O_APPEND | os.O_NONBLOCK)
            position = obj.tell() if obj.seekable() else 0
            arguments = (_host_path(obj.fileno()), flags, obj.mode, not isinstance(obj, io.FileIO), position)
            return _reopen, arguments, dict(getattr(obj, '__dict__', {}))
        if isinstance(obj, io.IOBase):
            if kind.__module__ in ('io', '_io', 'socket') or not isinstance(obj, io.RawIOBase):
                raise Unsaveable(f'{kind.__module__}.{kind.__qualname__} cannot be saved')
            # The kernel layer's own descriptor classes: plain objects apart from their base class.
            return _new_instance, (kind,), dict(obj.__dict__)
        if kind is struct.Struct:
            return struct.Struct, (obj.format,)
        if kind is memoryview:
            return bytes, (bytes(obj),)
        if kind is WeakSet:
            return WeakSet, (list(obj),)
        if kind.__module__ == 'guest_second_core':
            return _new_instance, (type(None),)
        return NotImplemented


class Loader(pickle.Unpickler):
    def __init__(self, file, cpu, session, cache):
        super().__init__(file)
        self.targets = {'cpu': cpu, 'session': session, 'cache': cache, 'stdout': sys.stdout, 'stderr': sys.stderr,
                        'stdout.buffer': getattr(sys.stdout, 'buffer', None),
                        'stderr.buffer': getattr(sys.stderr, 'buffer', None)}

    def persistent_load(self, name):
        return self.targets[name]


def _cache_differences(backing, path):
    """Pages of the copy-on-write cache mapping that no longer equal the file."""
    pages = []
    step = 1 << 20
    with open(path, 'rb') as file:
        for offset in range(0, len(backing), step):
            original = file.read(step)
            current = backing[offset:offset + len(original)]
            if current == original:
                continue
            for page in range(0, len(original), PAGE):
                if current[page:page + PAGE] != original[page:page + PAGE]:
                    pages.append((offset + page, current[page:page + PAGE]))
    return pages


def _runs(data):
    """`(offset, bytes)` for each stretch of pages in `data` that is not all zero."""
    runs = []
    start = None
    view = memoryview(data)
    for offset in range(0, len(data), PAGE):
        blank = view[offset:offset + PAGE] == ZERO_PAGE
        if blank and start is not None:
            runs.append((start, bytes(view[start:offset])))
            start = None
        elif not blank and start is None:
            start = offset
    if start is not None:
        runs.append((start, bytes(view[start:])))
    return runs


def save(emulator, session, path, identity):
    """Writes `emulator`, which must stand still at a scheduler boundary, to `path`.

    `identity` is whatever the reader has to find unchanged; it comes back from `restore` checks.
    Raises `Unsaveable`, and leaves no file, if the guest cannot be saved.
    """
    cpu = emulator.cpu
    if not hasattr(cpu, 'host_pointer'):
        raise Unsaveable('only the interpreter can hand over its memory')
    path = Path(path)
    partial = path.with_name(path.name + '.partial')
    discard(path)
    try:
        graph = io.BytesIO()
        saver = Saver(graph, emulator, session)
        try:
            saver.dump((emulator, cpu.hooks_state()))
        except (TypeError, AttributeError, pickle.PicklingError) as error:
            raise Unsaveable(str(error)) from error
        for number, directory in enumerate(saver.directories):
            shutil.copytree(directory, _files_beside(path) / str(number), symlinks=True)
        with open(partial, 'wb') as file:
            file.write(MAGIC)
            header = {'identity': identity, 'clock': guest_clock.monotonic_ns(), 'directories': saver.directories}
            pickle.dump(header, file, protocol=5)
            file.write(graph.getbuffer())
            cache = emulator.cache_backing
            sources = [(address, length, index) for index, (address, length) in enumerate(saver.buffers)]
            regions = []
            for first, last, protection in cpu.mem_regions():
                size = last - first + 1
                pointer, owned = cpu.host_pointer(first)
                if owned:
                    regions.append(('own', first, size, protection, _runs(cpu.mem_read(first, size))))
                    continue
                if cpu.host_pointer(last & -PAGE)[0] != pointer + size - PAGE:
                    raise Unsaveable(f'guest memory at 0x{first:x} is mapped from more than one place')
                if cache is not None and (base := _buffer_address(cache)) <= pointer < base + len(cache):
                    regions.append(('cache', first, size, protection, pointer - base))
                    continue
                for address, length, index in sources:
                    if address <= pointer and pointer + size <= address + ((length + PAGE - 1) & -PAGE):
                        regions.append(('buffer', first, size, protection, (index, pointer - address)))
                        break
                else:
                    raise Unsaveable(f'guest memory at 0x{first:x} is mapped from unknown host memory')
            pickle.dump(regions, file, protocol=5)
            differences = _cache_differences(cache, emulator.root / CACHE) if cache is not None else []
            pickle.dump(differences, file, protocol=5)
            file.flush()
            os.fsync(file.fileno())
        os.replace(partial, path)
    except BaseException:
        discard(path)
        raise


def read_identity(path):
    """The identity a file was saved with, or None if it is not a complete file of this format."""
    try:
        with open(path, 'rb') as file:
            if file.read(len(MAGIC)) != MAGIC:
                return None
            return pickle.load(file)['identity']
    except (OSError, EOFError, pickle.UnpicklingError, KeyError, TypeError):
        return None


def restore(path, session, make_cpu):
    """Reads the emulator saved in `path` into a new core from `make_cpu()` and returns it.

    The caller checks `read_identity` first. On any failure nothing of the guest remains, and the
    clock is as it was.
    """
    clock = guest_clock.monotonic_ns()
    cpu = make_cpu()
    restored_directories = []
    try:
        with open(path, 'rb') as file:
            if file.read(len(MAGIC)) != MAGIC:
                raise ValueError('not a saved guest')
            header = pickle.load(file)
            root = session.root
            with open(root / CACHE, 'rb') as cache_file:
                cache = mmap.mmap(cache_file.fileno(), os.fstat(cache_file.fileno()).st_size, access=mmap.ACCESS_COPY)
            # The guest's files go back where they were before anything opens them.
            for number, directory in enumerate(header['directories']):
                shutil.rmtree(directory, ignore_errors=True)
                Path(directory).parent.mkdir(parents=True, exist_ok=True)
                restored_directories.append(directory)
                shutil.move(_files_beside(path) / str(number), directory)
            _restored_buffers.clear()
            emulator, hooks = Loader(file, cpu, session, cache).load()
            regions = pickle.load(file)
            differences = pickle.load(file)
        for offset, data in differences:
            cache[offset:offset + len(data)] = data
        cache_base = _buffer_address(cache)
        for kind, first, size, protection, detail in regions:
            if kind == 'own':
                cpu.mem_map(first, size, protection)
                for offset, data in detail:
                    cpu.mem_write(first + offset, data)
            elif kind == 'cache':
                cpu.mem_map_ptr(first, size, protection, cache_base + detail)
            else:
                index, offset = detail
                cpu.mem_map_ptr(first, size, protection, _restored_buffers[index] + offset)
        cpu.restore_hooks(hooks)
        guest_clock.resume_at(header['clock'])
        return emulator
    except BaseException:
        guest_clock.resume_at(clock)
        for directory in restored_directories:
            shutil.rmtree(directory, ignore_errors=True)
        raise
