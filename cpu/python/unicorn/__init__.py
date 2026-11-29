"""A Unicorn-compatible front end for the PortQuarry ARMv7 interpreter.

Only the parts of the Unicorn Python API that PortQuarry uses are provided. Put
this directory ahead of site-packages to run the guest on the interpreter.
"""
import ctypes as c
import os
import sys
import time

from . import arm_const as _reg

UC_ARCH_ARM = 1
UC_MODE_ARM = 0
UC_MODE_THUMB = 16
from .arm_const import UC_CPU_ARM_CORTEX_A8, UC_CPU_ARM_CORTEX_A9  # noqa: E402,F401
UC_PROT_NONE = 0
UC_PROT_READ = 1
UC_PROT_WRITE = 2
UC_PROT_EXEC = 4
UC_PROT_ALL = 7
UC_HOOK_INTR = 1
UC_HOOK_INSN = 2
UC_HOOK_CODE = 4
UC_HOOK_BLOCK = 8
UC_HOOK_MEM_READ_UNMAPPED = 16
UC_HOOK_MEM_WRITE_UNMAPPED = 32
UC_HOOK_MEM_FETCH_UNMAPPED = 64
UC_HOOK_MEM_READ_PROT = 128
UC_HOOK_MEM_WRITE_PROT = 256
UC_HOOK_MEM_FETCH_PROT = 512
UC_HOOK_MEM_READ = 1024
UC_HOOK_MEM_WRITE = 2048
UC_HOOK_MEM_FETCH = 4096
UC_HOOK_MEM_UNMAPPED = 112
UC_HOOK_MEM_PROT = 896
UC_HOOK_MEM_INVALID = 1008
UC_MEM_READ = 16
UC_MEM_WRITE = 17
UC_MEM_FETCH = 18
UC_MEM_READ_UNMAPPED = 19
UC_MEM_WRITE_UNMAPPED = 20
UC_MEM_FETCH_UNMAPPED = 21
UC_MEM_WRITE_PROT = 22
UC_MEM_READ_PROT = 23
UC_MEM_FETCH_PROT = 24
UC_ERR_OK = 0
UC_ERR_NOMEM = 1
UC_ERR_READ_UNMAPPED = 6
UC_ERR_WRITE_UNMAPPED = 7
UC_ERR_FETCH_UNMAPPED = 8
UC_ERR_INSN_INVALID = 10
UC_ERR_MAP = 11
UC_ERR_WRITE_PROT = 12
UC_ERR_READ_PROT = 13
UC_ERR_FETCH_PROT = 14
UC_ERR_ARG = 15
UC_ERR_EXCEPTION = 21

_MESSAGES = {
    UC_ERR_NOMEM: 'No memory available or memory not present (UC_ERR_NOMEM)',
    UC_ERR_READ_UNMAPPED: 'Invalid memory read (UC_ERR_READ_UNMAPPED)',
    UC_ERR_WRITE_UNMAPPED: 'Invalid memory write (UC_ERR_WRITE_UNMAPPED)',
    UC_ERR_FETCH_UNMAPPED: 'Invalid memory fetch (UC_ERR_FETCH_UNMAPPED)',
    UC_ERR_INSN_INVALID: 'Invalid instruction (UC_ERR_INSN_INVALID)',
    UC_ERR_MAP: 'Invalid memory mapping (UC_ERR_MAP)',
    UC_ERR_WRITE_PROT: 'Write to write-protected memory (UC_ERR_WRITE_PROT)',
    UC_ERR_READ_PROT: 'Read from non-readable memory (UC_ERR_READ_PROT)',
    UC_ERR_FETCH_PROT: 'Fetch from non-executable memory (UC_ERR_FETCH_PROT)',
    UC_ERR_ARG: 'Invalid argument (UC_ERR_ARG)',
    UC_ERR_EXCEPTION: 'Unhandled CPU exception (UC_ERR_EXCEPTION)',
}


# PQ_CPU_STATS=1 prints the interpreter's throughput when the process exits.
_STATS = [0.0, 0] if os.environ.get('PQ_CPU_STATS') else None
if _STATS is not None:
    import atexit

    atexit.register(lambda: print(f'interpreter: {_STATS[1]} instructions in {_STATS[0]:.2f} s, '
                                  f'{_STATS[1] / max(_STATS[0], 1e-9) / 1e6:.1f} MIPS', file=sys.stderr))


class UcError(Exception):
    def __init__(self, errno, detail=None):
        self.errno = errno
        self.detail = detail

    def __str__(self):
        text = _MESSAGES.get(self.errno, f'Unicorn error {self.errno}')
        return f'{text}: {self.detail}' if self.detail else text


def _library_path():
    explicit = os.environ.get('PQCPU_LIBRARY')
    if explicit:
        return explicit
    here = os.path.dirname(os.path.abspath(__file__))
    name = 'libpqcpu.dylib' if sys.platform == 'darwin' else 'libpqcpu.so'
    for candidate in (os.path.join(here, name),
                      os.path.join(here, '..', '..', 'target', 'release', name)):
        if os.path.exists(candidate):
            return candidate
    return name


def _load():
    lib = c.CDLL(_library_path())
    u32, u64, ptr, size = c.c_uint32, c.c_uint64, c.c_void_p, c.c_size_t
    signatures = {
        'pq_new': (ptr, []),
        'pq_free': (None, [ptr]),
        'pq_mem_map': (c.c_int, [ptr, u32, u64, u32]),
        'pq_mem_map_ptr': (c.c_int, [ptr, u32, u64, u32, ptr]),
        'pq_mem_unmap': (c.c_int, [ptr, u32, u64]),
        'pq_mem_protect': (c.c_int, [ptr, u32, u64, u32]),
        'pq_mem_read': (c.c_int, [ptr, u32, ptr, size]),
        'pq_mem_write': (c.c_int, [ptr, u32, c.c_char_p, size]),
        'pq_mem_regions': (size, [ptr, ptr, size]),
        'pq_reg_read': (u64, [ptr, u32]),
        'pq_reg_write': (None, [ptr, u32, u64]),
        'pq_context_size': (size, []),
        'pq_context_save': (None, [ptr, ptr]),
        'pq_context_restore': (None, [ptr, ptr]),
        'pq_context_reg_read': (u64, [ptr, u32]),
        'pq_context_reg_write': (None, [ptr, u32, u64]),
        'pq_run': (c.c_int, [ptr, u64, u32]),
        'pq_stop': (None, [ptr]),
        'pq_skip_break': (None, [ptr]),
        'pq_break_add': (None, [ptr, u32]),
        'pq_break_remove': (None, [ptr, u32]),
        'pq_native_add': (c.c_int, [ptr, u32, u32]),
        'pq_side_new': (ptr, [ptr]),
        'pq_mem_pointer': (size, [ptr, u32, c.POINTER(c.c_int)]),
        'pq_native_check': (None, [ptr]),
        'pq_native_check_counts': (size, [ptr, c.POINTER(u64), size]),
        'pq_fault': (None, [ptr, c.POINTER(u32), c.POINTER(u32), c.POINTER(u32)]),
        'pq_last_word': (u32, [ptr]),
        'pq_executed': (u64, [ptr]),
        'pq_set_read_hook': (None, [ptr, ptr, ptr]),
        'pq_watch': (None, [ptr, u32, u64, c.c_int]),
        'pq_invalidate': (None, [ptr, u32, u64]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(lib, name)
        function.restype = result
        function.argtypes = arguments
    return lib


_lib = _load()
_CONTEXT_SIZE = _lib.pq_context_size()
_READ_HOOK = c.CFUNCTYPE(None, c.c_void_p, c.c_uint32, c.c_uint32)

_PC_INTERWORK = 22
_REGISTERS = {_reg.UC_ARM_REG_R0 + index: index for index in range(13)}
_REGISTERS.update({
    _reg.UC_ARM_REG_SP: 13, _reg.UC_ARM_REG_LR: 14, _reg.UC_ARM_REG_PC: 15,
    _reg.UC_ARM_REG_CPSR: 16, _reg.UC_ARM_REG_APSR: 16, _reg.UC_ARM_REG_FPSCR: 17, _reg.UC_ARM_REG_FPEXC: 18,
    _reg.UC_ARM_REG_C13_C0_3: 19, _reg.UC_ARM_REG_C13_C0_2: 20, _reg.UC_ARM_REG_C1_C0_2: 21,
})
_REGISTERS.update({_reg.UC_ARM_REG_D0 + index: 32 + index for index in range(32)})
_STOP_COUNT, _STOP_SVC, _STOP_BREAK, _STOP_FAULT, _STOP_UNDEFINED, _STOP_UNIMPLEMENTED, _STOP_BKPT, _STOP_REQUESTED, _STOP_UNTIL = range(9)
_SLICE = 1_000_000


def _register(identifier):
    try:
        return _REGISTERS[identifier]
    except KeyError:
        raise UcError(UC_ERR_ARG, f'register {identifier} is not available') from None


def _context_from_bytes(data):
    if len(data) != _CONTEXT_SIZE:
        raise ValueError('saved registers of another interpreter build')
    return UcContext(c.create_string_buffer(data, _CONTEXT_SIZE))


class UcContext:
    def __init__(self, data):
        self._data = data

    def __reduce__(self):
        return _context_from_bytes, (self._data.raw,)

    def reg_read(self, identifier):
        return _lib.pq_context_reg_read(self._data, _register(identifier))

    def reg_write(self, identifier, value):
        target = _register(identifier)
        _lib.pq_context_reg_write(self._data, _PC_INTERWORK if target == 15 else target, value)


class _Hook:
    __slots__ = ('kind', 'callback', 'user_data', 'begin', 'end')

    def __init__(self, kind, callback, user_data, begin, end):
        self.kind, self.callback, self.user_data, self.begin, self.end = kind, callback, user_data, begin, end


class SecondCore:
    """A second core on the memory of a `Uc`, for running one guest thread in another host thread.

    It executes guest code only. `run` returns the reason it stopped as soon as the thread needs
    anything else (a supervisor call, a hooked address, a fault), with the PC still on that
    instruction: the caller moves the registers back to the first core, which repeats the
    instruction and serves it. Not part of Unicorn's interface.
    """
    STOPPED_ON_REQUEST = _STOP_REQUESTED

    def __init__(self, first):
        self._cpu = _lib.pq_side_new(first._cpu)
        if not self._cpu:
            raise UcError(UC_ERR_ARG, 'a second core is not available')

    def close(self):
        cpu, self._cpu = self._cpu, None
        if cpu:
            _lib.pq_free(cpu)

    def context_restore(self, context):
        _lib.pq_context_restore(self._cpu, context._data)

    def context_update(self, context):
        _lib.pq_context_save(self._cpu, context._data)

    def reg_read(self, identifier):
        return _lib.pq_reg_read(self._cpu, _register(identifier))

    @property
    def instructions_executed(self):
        return _lib.pq_executed(self._cpu)

    def run(self):
        """Runs until the thread cannot go on by itself or `stop` is called."""
        return _lib.pq_run(self._cpu, 1 << 62, 0)

    def stop(self):
        _lib.pq_stop(self._cpu)


class Uc:
    def __init__(self, arch, mode, cpu=None):
        if arch != UC_ARCH_ARM:
            raise UcError(UC_ERR_ARG, 'only ARM is available')
        self._cpu = _lib.pq_new()
        if os.environ.get('PQ_NATIVE_CHECK'):
            # Every native routine also runs as guest code, and the two results are compared.
            import atexit

            _lib.pq_native_check(self._cpu)
            atexit.register(self._report_native_check)
        self._hooks = {}
        self._next_hook = 1
        self._code_hooks = {}
        self._interrupt_hooks = []
        self._invalid_hooks = []
        self._read_hooks = []
        self._pending_error = None
        self._native_read_hook = _READ_HOOK(self._read_hook)
        _lib.pq_set_read_hook(self._cpu, c.cast(self._native_read_hook, c.c_void_p), None)
        if mode & UC_MODE_THUMB:
            _lib.pq_reg_write(self._cpu, 16, 0x30)
        else:
            _lib.pq_reg_write(self._cpu, 16, 0x10)

    def second_core(self):
        """Returns this machine's second core, made on first use. Not part of Unicorn's interface."""
        if getattr(self, '_second', None) is None:
            self._second = SecondCore(self)
        return self._second

    def __del__(self):
        second = getattr(self, '_second', None)
        if second is not None:
            second.close()
        cpu, self._cpu = getattr(self, '_cpu', None), None
        if cpu:
            _lib.pq_free(cpu)

    # Control.
    def ctl_set_cpu_model(self, model):
        pass

    def ctl_remove_cache(self, first, end):
        _lib.pq_invalidate(self._cpu, first, max(end - first, 1))

    @property
    def instructions_executed(self):
        return _lib.pq_executed(self._cpu)

    # Registers.
    def reg_read(self, identifier):
        return _lib.pq_reg_read(self._cpu, _register(identifier))

    def reg_write(self, identifier, value):
        target = _register(identifier)
        _lib.pq_reg_write(self._cpu, _PC_INTERWORK if target == 15 else target, value & 0xffffffffffffffff)

    def cpr_write(self, coprocessor, opc1, crn, crm, opc2, el, is_64, value):
        if (coprocessor, opc1, crn, crm) == (15, 0, 13, 0) and opc2 in (2, 3):
            _lib.pq_reg_write(self._cpu, 19 if opc2 == 3 else 20, value)
        elif (coprocessor, opc1, crn, crm, opc2) == (15, 0, 1, 0, 2):
            _lib.pq_reg_write(self._cpu, 21, value)
        else:
            raise UcError(UC_ERR_ARG, 'coprocessor register is not available')

    def cpr_read(self, coprocessor, opc1, crn, crm, opc2, el, is_64):
        if (coprocessor, opc1, crn, crm) == (15, 0, 13, 0) and opc2 in (2, 3):
            return _lib.pq_reg_read(self._cpu, 19 if opc2 == 3 else 20)
        raise UcError(UC_ERR_ARG, 'coprocessor register is not available')

    # Memory.
    def mem_map(self, address, size, perms=UC_PROT_ALL):
        if _lib.pq_mem_map(self._cpu, address & 0xffffffff, size, perms):
            raise UcError(UC_ERR_MAP)

    def mem_map_ptr(self, address, size, perms, pointer):
        value = pointer if isinstance(pointer, int) else c.cast(pointer, c.c_void_p).value
        if _lib.pq_mem_map_ptr(self._cpu, address & 0xffffffff, size, perms, value):
            raise UcError(UC_ERR_MAP)

    def mem_unmap(self, address, size):
        if _lib.pq_mem_unmap(self._cpu, address & 0xffffffff, size):
            raise UcError(UC_ERR_NOMEM)

    def mem_protect(self, address, size, perms=UC_PROT_ALL):
        if _lib.pq_mem_protect(self._cpu, address & 0xffffffff, size, perms):
            raise UcError(UC_ERR_NOMEM)

    def mem_read(self, address, size):
        data = bytearray(size)
        if size:
            if not 0 <= address <= 0xffffffff:
                raise UcError(UC_ERR_READ_UNMAPPED)
            buffer = (c.c_char * size).from_buffer(data)
            if _lib.pq_mem_read(self._cpu, address, c.addressof(buffer), size):
                raise UcError(UC_ERR_READ_UNMAPPED)
        return data

    def mem_write(self, address, data):
        data = bytes(data)
        if data:
            if not 0 <= address <= 0xffffffff:
                raise UcError(UC_ERR_WRITE_UNMAPPED)
            if _lib.pq_mem_write(self._cpu, address, data, len(data)):
                raise UcError(UC_ERR_WRITE_UNMAPPED)

    def mem_regions(self):
        capacity = 4096
        while True:
            buffer = (c.c_uint32 * (capacity * 3))()
            count = _lib.pq_mem_regions(self._cpu, buffer, capacity)
            if count <= capacity:
                break
            capacity = count
        for index in range(count):
            yield buffer[index * 3], buffer[index * 3 + 1], buffer[index * 3 + 2]

    # Saved register state.
    def context_save(self):
        data = c.create_string_buffer(_CONTEXT_SIZE)
        _lib.pq_context_save(self._cpu, data)
        return UcContext(data)

    def context_update(self, context):
        _lib.pq_context_save(self._cpu, context._data)

    def context_restore(self, context):
        _lib.pq_context_restore(self._cpu, context._data)

    def _report_native_check(self):
        rows = (u64_array := (c.c_uint64 * 256)())
        count = _lib.pq_native_check_counts(self._cpu, rows, 64)
        for index in range(min(count, 64)):
            routine, ran, declined, differed = u64_array[index * 4:index * 4 + 4]
            print(f'native routine {routine}: compared {ran} times, {differed} differed, left to the guest {declined} times',
                  file=sys.stderr)

    # Saving and restoring a machine; not part of Unicorn's interface. See guest_hibernate.
    def host_pointer(self, address):
        """The host address of a mapped guest page and whether the interpreter allocated it."""
        owned = c.c_int()
        pointer = _lib.pq_mem_pointer(self._cpu, address & 0xffffffff, c.byref(owned))
        if not pointer:
            raise UcError(UC_ERR_READ_UNMAPPED)
        return pointer, bool(owned.value)

    def hooks_state(self):
        hooks = [(handle, hook.kind, hook.callback, hook.user_data, hook.begin, hook.end)
                 for handle, hook in self._hooks.items()]
        return self._next_hook, hooks, list(getattr(self, '_natives', ()))

    def restore_hooks(self, state):
        """Installs the hooks of `hooks_state` under the handles they had."""
        following, hooks, natives = state
        for handle, kind, callback, user_data, begin, end in hooks:
            self._next_hook = handle
            self.hook_add(kind, callback, user_data, begin, end)
        self._next_hook = following
        for address, routine in natives:
            self.native_add(address, routine)

    def native_add(self, address, routine):
        """Run the interpreter's native routine `routine` in place of the guest code at `address`.

        Not part of Unicorn's interface; callers test for the method.
        """
        if not _lib.pq_native_add(self._cpu, address & 0xffffffff, routine):
            raise UcError(UC_ERR_ARG, f'native routine {routine} is not available')
        if not hasattr(self, '_natives'):
            self._natives = []
        self._natives.append((address, routine))

    # Hooks.
    def hook_add(self, htype, callback, user_data=None, begin=1, end=0, arg1=0, arg2=0):
        hook = _Hook(htype, callback, user_data, begin, end)
        handle = self._next_hook
        self._next_hook += 1
        self._hooks[handle] = hook
        if htype == UC_HOOK_CODE:
            if begin != end:
                raise UcError(UC_ERR_ARG, 'code hooks must cover exactly one address')
            address = begin & ~1 & 0xffffffff
            self._code_hooks.setdefault(address, []).append(hook)
            _lib.pq_break_add(self._cpu, address)
        elif htype == UC_HOOK_INTR:
            self._interrupt_hooks.append(hook)
        elif htype & UC_HOOK_MEM_READ:
            self._read_hooks.append(hook)
            _lib.pq_watch(self._cpu, begin & 0xffffffff, end - begin + 1, 1)
        elif htype & UC_HOOK_MEM_INVALID:
            self._invalid_hooks.append(hook)
        else:
            raise UcError(UC_ERR_ARG, f'hook type {htype} is not available')
        return handle

    def hook_del(self, handle):
        hook = self._hooks.pop(handle, None)
        if hook is None:
            return
        if hook.kind == UC_HOOK_CODE:
            address = hook.begin & ~1 & 0xffffffff
            hooks = self._code_hooks.get(address, [])
            if hook in hooks:
                hooks.remove(hook)
            if not hooks:
                self._code_hooks.pop(address, None)
                _lib.pq_break_remove(self._cpu, address)
        elif hook in self._interrupt_hooks:
            self._interrupt_hooks.remove(hook)
        elif hook in self._read_hooks:
            self._read_hooks.remove(hook)
            _lib.pq_watch(self._cpu, hook.begin & 0xffffffff, hook.end - hook.begin + 1, 0)
        elif hook in self._invalid_hooks:
            self._invalid_hooks.remove(hook)

    def _read_hook(self, _user, address, size):
        try:
            for hook in list(self._read_hooks):
                if hook.begin <= address + size - 1 and address <= hook.end:
                    hook.callback(self, UC_MEM_READ, address, size, 0, hook.user_data)
        except BaseException as error:  # noqa: BLE001 - re-raised from emu_start
            self._pending_error = error
            _lib.pq_stop(self._cpu)

    # Execution.
    def emu_stop(self):
        self._stopped = True
        _lib.pq_stop(self._cpu)

    def emu_start(self, begin, until, timeout=0, count=0):
        cpu = self._cpu
        _lib.pq_reg_write(cpu, _PC_INTERWORK, begin & 0xffffffff)
        self._stopped = False
        deadline = time.monotonic() + timeout / 1_000_000 if timeout else None
        remaining = count if count else 1 << 62
        until &= 0xffffffff
        while True:
            budget = min(remaining, _SLICE) if deadline is not None else remaining
            before = _lib.pq_executed(cpu)
            if _STATS is None:
                reason = _lib.pq_run(cpu, budget, until)
            else:
                started = time.perf_counter()
                reason = _lib.pq_run(cpu, budget, until)
                _STATS[0] += time.perf_counter() - started
                _STATS[1] += _lib.pq_executed(cpu) - before
            remaining -= _lib.pq_executed(cpu) - before
            if self._pending_error is not None:
                error, self._pending_error = self._pending_error, None
                raise error
            if reason == _STOP_COUNT:
                if remaining <= 0 or self._stopped:
                    return
                if deadline is not None and time.monotonic() >= deadline:
                    return
            elif reason == _STOP_SVC:
                for hook in list(self._interrupt_hooks):
                    hook.callback(self, 2, hook.user_data)
                if self._stopped or remaining <= 0:
                    return
            elif reason == _STOP_BREAK:
                address = _lib.pq_reg_read(cpu, 15)
                for hook in list(self._code_hooks.get(address, ())):
                    hook.callback(self, address, 4, hook.user_data)
                if self._stopped:
                    return
                if _lib.pq_reg_read(cpu, 15) == address:
                    _lib.pq_skip_break(cpu)
            elif reason == _STOP_FAULT:
                self._fault()
            elif reason in (_STOP_UNDEFINED, _STOP_BKPT):
                number = 1 if reason == _STOP_UNDEFINED else 7
                for hook in list(self._interrupt_hooks):
                    hook.callback(self, number, hook.user_data)
                if self._stopped:
                    return
                raise UcError(UC_ERR_INSN_INVALID if reason == _STOP_UNDEFINED else UC_ERR_EXCEPTION,
                              f'instruction {_lib.pq_last_word(cpu):08x} at {_lib.pq_reg_read(cpu, 15):08x}')
            elif reason == _STOP_UNIMPLEMENTED:
                raise UcError(UC_ERR_INSN_INVALID,
                              f'the interpreter lacks instruction {_lib.pq_last_word(cpu):08x} at {_lib.pq_reg_read(cpu, 15):08x}')
            else:
                return

    def _fault(self):
        address, access, size = c.c_uint32(), c.c_uint32(), c.c_uint32()
        _lib.pq_fault(self._cpu, c.byref(address), c.byref(access), c.byref(size))
        protection = bool(access.value & 0x100)
        kind = access.value & 0xff
        if protection:
            mem_type = (UC_MEM_READ_PROT, UC_MEM_WRITE_PROT, UC_MEM_FETCH_PROT)[kind]
            error = (UC_ERR_READ_PROT, UC_ERR_WRITE_PROT, UC_ERR_FETCH_PROT)[kind]
        else:
            mem_type = (UC_MEM_READ_UNMAPPED, UC_MEM_WRITE_UNMAPPED, UC_MEM_FETCH_UNMAPPED)[kind]
            error = (UC_ERR_READ_UNMAPPED, UC_ERR_WRITE_UNMAPPED, UC_ERR_FETCH_UNMAPPED)[kind]
        handled = False
        for hook in list(self._invalid_hooks):
            if hook.callback(self, mem_type, address.value, size.value, 0, hook.user_data):
                handled = True
        if not handled:
            raise UcError(error, f'address {address.value:08x}')
