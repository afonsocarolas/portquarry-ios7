# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Run ARMv7 Mach-O code with a partial iOS 5 user-mode ABI."""
import argparse
import errno
import io
import os
import stat
import struct
import sys
import time
from collections import Counter, deque
from pathlib import Path

from unicorn import (
    Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_INTR,
    UC_HOOK_MEM_INVALID, UC_PROT_ALL, UC_PROT_READ, UC_PROT_WRITE,
)
from unicorn.arm_const import (
    UC_CPU_ARM_CORTEX_A9, UC_ARM_REG_C1_C0_2, UC_ARM_REG_CPSR, UC_ARM_REG_FPEXC,
    UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_SP,
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4,
    UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R12,
)

from macho import MH_DYLINKER, MH_EXECUTE, PAGE, read_image

REG_ARGS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
            UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6)
COMMPAGE = 0x40000000
STACK_TOP = 0x2FD00000
STACK_SIZE = 1024 * 1024
WORKER_STACK_SIZE = 512 * 1024
NDR = b'\0\0\0\0\1\0\0\0'
MSG_HEADER = struct.Struct('<5Ii')
HOST_PORT = 0x103
REPLY_PORT = 0x107
TASK_PORT = 0x10B
THREAD_PORT = 0x10F
BOOTSTRAP_PORT = 0x113
SYSTEM_CLOCK_PORT = 0x117
CALENDAR_CLOCK_PORT = 0x11B
SEND_RECEIVE = 3
CACHE_PATH = 'System/Library/Caches/com.apple.dyld/dyld_shared_cache_armv7'
CACHE_MAPPING = struct.Struct('<3Q2I')
HOST_INFO = 200
HOST_GET_CLOCK_SERVICE = 206
TASK_GET_SPECIAL_PORT = 3409
TASK_GET_EXCEPTION_PORTS = 3414
SEMAPHORE_CREATE = 3418
MEMORY_SIZE = 512 * 1024 * 1024
MAX_IO = 1024 * 1024


class RandomDevice(io.RawIOBase):
    def read(self, size):
        return os.urandom(size)


class WorkQueue:
    def __init__(self, entry, pthread_size):
        self.entry = entry
        self.pthread_size = pthread_size
        self.pending = [deque() for _ in range(4)]
        self.stack_base = None
        self.port = None
        self.idle_context = None
        self.running = False
        self.returned = False

    def add(self, item, priority):
        self.pending[priority].append(item)

    def take(self):
        return next((queue.popleft() for queue in self.pending if queue), None)


class Emulator:
    def __init__(self, *, root=None, trace=False, stop_at_entry=False):
        self.cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        self.cpu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A9)
        self.cpu.reg_write(UC_ARM_REG_C1_C0_2, 0x00F00000)  # enable VFP/NEON
        self.cpu.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        self.cpu.reg_write(UC_ARM_REG_CPSR, 0x10)  # user mode, ARM state
        self.root = root.resolve(strict=True) if root is not None else None
        self.files = {}
        self.cache_base = None
        self.signal_mask = 0
        self.receive_rights = {}
        self.send_rights = Counter({port: 1 for port in (TASK_PORT, HOST_PORT, THREAD_PORT, BOOTSTRAP_PORT)})
        self.semaphores = {}
        self.next_port = 0x203
        self.thread_registration = None
        self.workqueue = None
        self.thread_port = THREAD_PORT
        self.next_mapping = 0x50000000
        self.cpu.hook_add(UC_HOOK_INTR, self.interrupt)
        self.cpu.hook_add(UC_HOOK_MEM_INVALID, self.invalid_memory)
        self.images = []
        self.process_name = b''
        self.exit_status = None
        self.trace = trace
        self.stop_at_entry = stop_at_entry
        self.reached_entry = False
        self.trap_pc = None

    def log(self, message):
        if self.trace:
            print(f'[guest] {message}', file=sys.stderr, flush=True)

    def location(self, address):
        for image in self.images:
            if any(s.address <= address < s.address + s.size for s in image.segments):
                return f'{image.path.name}:0x{address:08x}'
        return f'0x{address:08x}'

    def invalid_memory(self, cpu, access, address, size, value, data):
        self.log(f'memory fault at {self.location(cpu.reg_read(UC_ARM_REG_PC))}, address=0x{address:08x}, size={size}')
        return False

    def map_image(self, image):
        for segment in image.segments:
            start = segment.address
            if start % PAGE or segment.size > 128 * 1024 * 1024:
                raise ValueError(f'{image.path}: unsupported segment layout for {segment.name}')
            size = (segment.size + PAGE - 1) & -PAGE
            self.cpu.mem_map(start, size, UC_PROT_ALL)
            if segment.file_size:
                end = segment.file_offset + segment.file_size
                self.cpu.mem_write(start, bytes(image.data[segment.file_offset:end]))
            self.cpu.mem_protect(start, size, segment.protection & UC_PROT_ALL)
        self.images.append(image)
        self.log(f'mapped {image.path.name} @ 0x{image.header_address:08x}')

    def guest_path(self, name):
        if self.root is None:
            raise OSError(errno.ENOENT, 'no guest root')
        path = (self.root / name.lstrip('/')).resolve()
        if not path.is_relative_to(self.root):
            raise OSError(errno.ENOENT, 'outside guest root')
        return path

    def cstring(self, address):
        name = bytearray()
        while len(name) < 1024:
            length = min(1024 - len(name), PAGE - address % PAGE)
            part, terminator, _ = self.cpu.mem_read(address, length).partition(b'\0')
            name.extend(part)
            if terminator:
                return os.fsdecode(bytes(name))
            address += length
        raise OSError(errno.ENAMETOOLONG, 'unterminated guest path')

    def shared_region(self, address):
        if not self.root:
            return errno.ENOENT, True
        if self.cache_base is None:
            path = self.guest_path(CACHE_PATH)
            with path.open('rb') as cache:
                header = cache.read(32)
                if len(header) != 32 or header[:16] != b'dyld_v1   armv7\0':
                    raise ValueError('expected a dyld_v1 armv7 shared cache')
                offset, count = struct.unpack_from('<2I', header, 16)
                file_size = path.stat().st_size
                if not 32 <= offset < PAGE or not 1 <= count <= 16:
                    raise ValueError('invalid dyld shared cache mapping table')
                cache.seek(offset)
                mappings = list(CACHE_MAPPING.iter_unpack(cache.read(count * CACHE_MAPPING.size)))
                if len(mappings) != count or mappings[0][2] != 0:
                    raise ValueError('invalid dyld shared cache mappings')
                for start, size, file_offset, _, protection in mappings:
                    if not size or start % PAGE or size % PAGE or start + size > 2**32:
                        raise ValueError('invalid dyld shared cache mapping address')
                    if file_offset + size > file_size:
                        raise ValueError('truncated dyld shared cache mapping')
                    self.cpu.mem_map(start, size, protection & UC_PROT_ALL)
                    cache.seek(file_offset)
                    for offset in range(0, size, 1024 * 1024):
                        self.cpu.mem_write(start + offset, cache.read(min(size - offset, 1024 * 1024)))
            self.cache_base = mappings[0][0]
        self.cpu.mem_write(address, struct.pack('<Q', self.cache_base))
        self.log(f'BSD shared_region_check_np() -> 0x{self.cache_base:08x}')
        return 0, False

    def write_stat64(self, address, info):
        # armv7 Darwin aligns the 64-bit fields of this 108-byte struct to 4.
        data = bytearray(108)
        struct.pack_into('<IHHQIII', data, 0, info.st_dev, info.st_mode, info.st_nlink,
                         info.st_ino, info.st_uid, info.st_gid, info.st_rdev)
        times = (info.st_atime_ns, info.st_mtime_ns, info.st_ctime_ns, int(info.st_birthtime * 1_000_000_000))
        for offset, timestamp in zip(range(28, 60, 8), times):
            struct.pack_into('<2I', data, offset, *divmod(timestamp, 1_000_000_000))
        struct.pack_into('<qqIII', data, 60, info.st_size, info.st_blocks,
                         info.st_blksize, info.st_flags, info.st_gen)
        self.cpu.mem_write(address, bytes(data))

    def stack(self, words, argv):
        self.cpu.mem_map(STACK_TOP - STACK_SIZE, STACK_SIZE, UC_PROT_READ | UC_PROT_WRITE)
        cursor = STACK_TOP
        pointers = []
        for arg in reversed(argv):
            value = arg.encode() + b'\0'
            cursor -= len(value)
            self.cpu.mem_write(cursor, value)
            pointers.append(cursor)
        # argv, empty envp, then the legacy apple vector with the executable path.
        words = words + [len(argv), *reversed(pointers), 0, 0, pointers[-1], 0]
        data = struct.pack(f'<{len(words)}I', *words)
        sp = (cursor - len(data)) & -16
        self.cpu.mem_write(sp, data)
        self.cpu.reg_write(UC_ARM_REG_SP, sp)

    def run(self, main, dyld, argv, limit):
        self.process_name = main.path.name.encode()[:15]
        self.map_image(main)
        start_image = main
        stack_prefix = []
        if dyld:
            # Legacy commpage: a zero time snapshot asks libc to use its syscall.
            self.cpu.mem_map(COMMPAGE, PAGE, UC_PROT_READ)
            self.map_image(dyld)
            start_image = dyld
            stack_prefix.append(main.header_address)
        if main.entry is not None and (dyld or self.stop_at_entry):
            address = main.entry & ~1
            self.cpu.hook_add(UC_HOOK_CODE, self.main_entry, begin=address, end=address)
        elif self.stop_at_entry:
            raise ValueError(f'{main.path}: no main executable entry to observe')
        entry = start_image.entry
        if entry is None:
            raise ValueError(f'{start_image.path}: no ARM LC_UNIXTHREAD entry')
        self.stack(stack_prefix, argv)
        self.log(f'entry {self.location(entry & ~1)}, sp=0x{self.cpu.reg_read(UC_ARM_REG_SP):08x}')
        try:
            self.execute(entry, limit)
        except UcError as exc:
            pc = self.cpu.reg_read(UC_ARM_REG_PC)
            raise ValueError(f'{self.location(pc)}: {exc}') from exc
        finally:
            for file in self.files.values():
                file.close()
        if self.stop_at_entry and self.reached_entry:
            return 0
        if self.exit_status is None:
            pc = self.cpu.reg_read(UC_ARM_REG_PC)
            raise ValueError(f'{self.location(pc)}: guest stopped before exit (instruction or time limit)')
        if self.stop_at_entry:
            raise ValueError(f'{main.path}: guest exited before reaching the executable entry')
        return self.exit_status

    def execute(self, entry, limit):
        deadline = time.monotonic() + 5
        while True:
            timeout = int((deadline - time.monotonic()) * 1_000_000)
            if timeout <= 0:
                return
            self.cpu.emu_start(entry, 0, timeout=timeout, count=limit)
            if self.exit_status is not None or (self.stop_at_entry and self.reached_entry):
                return
            queue = self.workqueue
            item = queue.take() if queue is not None else None
            if item is None:
                return
            context = self.cpu.context_save()
            while item is not None:
                timeout = int((deadline - time.monotonic()) * 1_000_000)
                if timeout <= 0:
                    raise ValueError('guest exceeded its time limit while dispatching work')
                self.run_worker(queue, item, limit, timeout)
                if self.exit_status is not None:
                    return
                item = queue.take()
            self.cpu.context_restore(context)
            entry = self.cpu.reg_read(UC_ARM_REG_PC)
            entry |= bool(self.cpu.reg_read(UC_ARM_REG_CPSR) & 0x20)

    def run_worker(self, queue, item, limit, timeout):
        if queue.stack_base is None:
            queue.stack_base = self.map_anonymous(
                PAGE + WORKER_STACK_SIZE + queue.pthread_size, UC_PROT_READ | UC_PROT_WRITE,
            )
            self.cpu.mem_protect(queue.stack_base, PAGE, 0)
            queue.port = self.allocate_port()
            self.send_rights[queue.port] = 1
            self.thread_port = queue.port
            self.cpu.cpr_write(15, 0, 13, 0, 3, 0, False, 0)
        else:
            self.thread_port = queue.port
            self.cpu.context_restore(queue.idle_context)

        stack = queue.stack_base + PAGE
        pthread = stack + WORKER_STACK_SIZE
        arguments = (pthread, queue.port, stack, item, int(queue.idle_context is not None), 0)
        for register, value in zip(REG_ARGS, arguments):
            self.cpu.reg_write(register, value)
        self.cpu.reg_write(UC_ARM_REG_SP, pthread - 16)
        self.cpu.reg_write(UC_ARM_REG_LR, 0)
        queue.running = True
        queue.returned = False
        self.log(f'work queue dispatch entry=0x{queue.entry:08x}, item=0x{item:08x}')
        try:
            self.cpu.emu_start(queue.entry, 0, timeout=timeout, count=limit)
            if not queue.returned and self.exit_status is None:
                raise ValueError('guest work-queue callback stopped before returning')
            queue.idle_context = self.cpu.context_save()
        finally:
            queue.running = False
            self.thread_port = THREAD_PORT

    def main_entry(self, cpu, address, size, data):
        self.reached_entry = True
        self.log(f'reached executable entry {self.location(address)}')
        if self.stop_at_entry:
            if not self.trace:
                print(f'reached executable entry {self.location(address)}')
            cpu.emu_stop()

    def interrupt(self, cpu, number, _):
        pc = cpu.reg_read(UC_ARM_REG_PC)
        thumb = bool(cpu.reg_read(UC_ARM_REG_CPSR) & 0x20)
        expected = bytes.fromhex('80df' if thumb else '800000ef')
        self.trap_pc = pc - len(expected)
        if number != 2 or cpu.mem_read(self.trap_pc, len(expected)) != expected:
            raise ValueError(f'{self.location(self.trap_pc)}: unsupported ARM exception {number}')
        raw = cpu.reg_read(UC_ARM_REG_R12)
        syscall = raw if raw < 2**31 else raw - 2**32
        args = [cpu.reg_read(reg) for reg in REG_ARGS]
        if raw == 0x80000000:
            if args[3] != 2:
                raise ValueError(f'{self.location(self.trap_pc)}: unsupported ARM platform call {args[3]}')
            self.cpu.cpr_write(15, 0, 13, 0, 3, 0, False, args[0])
            self.log(f'ARM set_cthread_self(0x{args[0]:08x})')
            result = 0
        elif syscall < 0:
            result = self.mach(syscall, args)
        else:
            if syscall == 0:  # syscall(number, ...), used by the old dyld
                syscall, args = args[0], args[1:]
            try:
                result, error = self.bsd(syscall, args)
            except OSError as exc:
                result, error = exc.errno, True
            status = cpu.reg_read(UC_ARM_REG_CPSR) & ~(1 << 29)
            cpu.reg_write(UC_ARM_REG_CPSR, status | (int(error) << 29))
        cpu.reg_write(UC_ARM_REG_R0, result)

    def bsd(self, syscall, args):
        match syscall:
            case 1:
                self.exit_status = args[0] & 0xFF
                self.log(f'BSD exit({self.exit_status})')
                self.cpu.emu_stop()
                return 0, False
            case 3 | 396:
                fd, address, count = args[:3]
                if fd not in self.files:
                    return errno.EBADF, True
                data = self.files[fd].read(min(count, MAX_IO))
                self.cpu.mem_write(address, bytes(data))
                self.log(f'BSD read(fd={fd}, len={count}) -> {len(data)}')
                return len(data), False
            case 4 | 397:
                fd, address, count = args[:3]
                self.log(f'BSD write(fd={fd}, len={count})')
                if fd not in (1, 2):
                    return errno.EBADF, True
                if count > MAX_IO:
                    return errno.EINVAL, True
                stream = sys.stdout.buffer if fd == 1 else sys.stderr.buffer
                stream.write(self.cpu.mem_read(address, count))
                stream.flush()
                return count, False
            case 5 | 398:
                name, flags = self.cstring(args[0]), args[1]
                self.log(f'BSD open({name!r}, 0x{flags:x})')
                if flags & ~0x01000004:  # O_CLOEXEC | O_NONBLOCK
                    return errno.EROFS, True
                fd = next((number for number in range(3, 259) if number not in self.files), None)
                if fd is None:
                    return errno.EMFILE, True
                if name in ('/dev/random', '/dev/urandom'):
                    self.files[fd] = RandomDevice()
                else:
                    path = self.guest_path(name)
                    if not stat.S_ISREG(path.stat().st_mode):
                        return errno.ENOENT, True
                    self.files[fd] = path.open('rb')
                return fd, False
            case 6 | 399:
                fd = args[0]
                if fd not in self.files:
                    return errno.EBADF, True
                self.files.pop(fd).close()
                return 0, False
            case 20:
                self.log('BSD getpid() -> 42')
                return 42, False
            case 24 | 25 | 43 | 47:
                return 501, False
            case 48:
                how, new, old = args[:3]
                if old:
                    self.cpu.mem_write(old, struct.pack('<I', self.signal_mask))
                if new:
                    mask, = struct.unpack('<I', self.cpu.mem_read(new, 4))
                    if how == 1:  # SIG_BLOCK
                        self.signal_mask |= mask
                    elif how == 2:  # SIG_UNBLOCK
                        self.signal_mask &= ~mask
                    elif how == 3:  # SIG_SETMASK
                        self.signal_mask = mask
                    else:
                        return errno.EINVAL, True
                    self.signal_mask &= ~((1 << (9 - 1)) | (1 << (17 - 1)))
                self.log('BSD sigprocmask()')
                return 0, False
            case 73:
                start, length = args[:2]
                if not length or start % PAGE or start + length > 2**32:
                    return errno.EINVAL, True
                self.cpu.mem_unmap(start, (length + PAGE - 1) & -PAGE)
                return 0, False
            case 74:
                start, length, protection = args[:3]
                if protection & ~UC_PROT_ALL or start % PAGE or start + length > 2**32:
                    return errno.EINVAL, True
                if length:
                    self.cpu.mem_protect(start, (length + PAGE - 1) & -PAGE, protection)
                return 0, False
            case 75:
                self.log(f'BSD madvise(advice={args[2]})')
                return (0, False) if args[2] == 5 else (errno.EINVAL, True)
            case 116:
                seconds, nanoseconds = divmod(time.time_ns(), 1_000_000_000)
                timeval, timezone = args[:2]
                if timeval:
                    self.cpu.mem_write(timeval, struct.pack('<2I', seconds, nanoseconds // 1000))
                if timezone:
                    self.cpu.mem_write(timezone, bytes(8))
                self.log('BSD gettimeofday()')
                return 0, False
            case 194:
                resource, address = args[:2]
                limits = {3: (STACK_SIZE, STACK_SIZE), 8: (256, 256)}
                values = limits.get(resource & ~0x1000)
                if values is None:
                    return errno.EINVAL, True
                self.cpu.mem_write(address, struct.pack('<2Q', *values))
                self.log(f'BSD getrlimit(resource={resource & ~0x1000})')
                return 0, False
            case 197:
                start, size, protection, flags = args[:4]
                if flags != 0x1002 or start or not size or protection & ~UC_PROT_ALL:
                    raise ValueError(f'{self.location(self.trap_pc)}: unsupported mmap flags or address 0x{flags:x}, 0x{start:x}')
                address = self.map_anonymous(size, protection)
                self.log(f'BSD mmap(size=0x{size:x}) -> 0x{address:x}')
                return address, False
            case 202:
                return self.sysctl(*args[:6])
            case 294:
                return self.shared_region(args[0])
            case 327:
                self.log('BSD issetugid() -> 0')
                return 0, False
            case 336:  # proc_info(PROC_INFO_CALL_PIDINFO, pid, PROC_PIDT_SHORTBSDINFO, ...)
                if len(args) != 7:
                    return errno.EINVAL, True
                call, pid, flavor, _, _, buffer, capacity = args
                if call != 2 or flavor != 13:
                    raise ValueError(f'{self.location(self.trap_pc)}: unsupported proc_info call {call}, flavor {flavor}')
                if pid != 42:
                    return errno.ESRCH, True
                info = struct.pack('<4I16s8I', pid, 1, pid, 2, self.process_name, 0,
                                   501, 501, 501, 501, 501, 501, 0)
                if capacity < len(info):
                    return errno.ENOMEM, True
                self.cpu.mem_write(buffer, info)
                self.log(f'BSD proc_info(pid={pid}, flavor={flavor})')
                return len(info), False
            case 338:
                name = self.cstring(args[0])
                self.log(f'BSD stat64({name!r})')
                self.write_stat64(args[1], self.guest_path(name).stat())
                return 0, False
            case 339:
                file = self.files.get(args[0])
                if not file or isinstance(file, RandomDevice):
                    return errno.EBADF, True
                self.write_stat64(args[1], os.fstat(file.fileno()))
                return 0, False
            case 357:  # getaudit_addr, a default unaudited ARMv7 session
                address, length = args[:2]
                if length < 48:
                    return errno.EINVAL, True
                audit = bytearray(48)
                struct.pack_into('<I', audit, 0, 0xFFFFFFFF)  # AU_DEFAUDITID
                struct.pack_into('<I', audit, 16, 4)  # AU_IPv4
                self.cpu.mem_write(address, bytes(audit))
                return 0, False
            case 366:
                if self.thread_registration is not None or not 0 < args[2] <= 64 * 1024:
                    return errno.EINVAL, True
                self.thread_registration = tuple(args)
                self.log('BSD bsdthread_register()')
                return 0, False
            case 367:
                if self.thread_registration is None:
                    return errno.EINVAL, True
                if self.workqueue is None:
                    _, entry, pthread_size = self.thread_registration[:3]
                    if not entry:
                        return errno.EINVAL, True
                    self.workqueue = WorkQueue(entry, pthread_size)
                self.log('BSD workq_open()')
                return 0, False
            case 368:
                action, item, _, priority = args[:4]
                queue = self.workqueue
                if queue is None:
                    return errno.EINVAL, True
                if action == 1:  # WQOPS_QUEUE_ADD
                    priority &= ~0x10000  # WORKQUEUE_OVERCOMMIT
                    if not item or priority >= 4:
                        return errno.EINVAL, True
                    queue.add(item, priority)
                    if not queue.running:
                        self.cpu.emu_stop()
                    return 0, False
                if action == 4 and queue.running:  # WQOPS_THREAD_RETURN
                    queue.returned = True
                    self.cpu.emu_stop()
                    return 0, False
                raise ValueError(f'{self.location(self.trap_pc)}: unsupported work queue operation {action}')
            case 372:  # thread_selfid (64-bit result)
                self.cpu.reg_write(UC_ARM_REG_R1, 0)
                return (1 if self.thread_port == THREAD_PORT else 2), False
            case 381:
                self.log(f'BSD __mac_syscall({self.cstring(args[0])!r}, op={args[1]}) -> ENOSYS')
                return errno.ENOSYS, True
            case 428:  # audit_session_self, no guest audit session
                return 0, False
        registers = ', '.join(f'0x{value:x}' for value in args[:4])
        raise ValueError(f'{self.location(self.trap_pc)}: unsupported BSD syscall {syscall} ({registers})')

    def map_anonymous(self, length, protection):
        size = (length + PAGE - 1) & -PAGE
        start = self.next_mapping
        if not size or start + size > 0x70000000:
            raise OSError(errno.ENOMEM, 'guest mapping space exhausted')
        self.cpu.mem_map(start, size, protection)
        self.next_mapping += size
        return start

    def sysctl(self, name, count, output, size_pointer, new, new_size):
        if not 1 <= count <= 16 or not size_pointer:
            return errno.EINVAL, True
        mib = struct.unpack(f'<{count}I', self.cpu.mem_read(name, 4 * count))
        self.log(f'BSD sysctl(mib={mib})')
        values = {
            (1, 1): b'Darwin\0',
            (1, 2): b'11.0.0\0',
            (1, 10): b'portquarry\0',
            (1, 35): struct.pack('<I', STACK_TOP),
            (1, 65): b'9A334\0',
            (6, 1): b'iPhone3,1\0',
            (6, 2): b'N90AP\0',
            (6, 3): struct.pack('<I', 1),
            (6, 7): struct.pack('<I', PAGE),
            (6, 24): struct.pack('<Q', MEMORY_SIZE),
            (6, 25): struct.pack('<I', 1),
        }
        if new or new_size:
            return errno.EPERM, True
        value = values.get(mib)
        if value is None:
            return errno.ENOENT, True
        if output:
            capacity, = struct.unpack('<I', self.cpu.mem_read(size_pointer, 4))
            if capacity < len(value):
                return errno.ENOMEM, True
            self.cpu.mem_write(output, value)
        self.cpu.mem_write(size_pointer, struct.pack('<I', len(value)))
        return 0, False

    def allocate_port(self):
        port = self.next_port
        self.next_port += 4
        return port

    def mach(self, trap, args):
        ports = {
            -26: ('mach_reply_port', REPLY_PORT),
            -27: ('thread_self', self.thread_port),
            -28: ('task_self', TASK_PORT),
            -29: ('host_self', HOST_PORT),
        }
        if trap in ports:
            name, port = ports[trap]
            if trap != -26:
                self.send_rights[port] += 1
            self.log(f'Mach {name}() -> 0x{port:x}')
            return port
        if trap == -3:
            ticks = time.monotonic_ns()
            self.cpu.reg_write(UC_ARM_REG_R1, ticks >> 32)
            return ticks & 0xFFFFFFFF
        if trap == -16:  # _kernelrpc_mach_port_allocate_trap
            task, right, output = args[:3]
            if task != TASK_PORT or right != 1:  # MACH_PORT_RIGHT_RECEIVE
                return 4
            port = self.allocate_port()
            self.receive_rights[port] = 0
            self.cpu.mem_write(output, struct.pack('<I', port))
            self.log(f'Mach port_allocate(receive) -> 0x{port:x}')
            return 0
        if trap == -18:  # _kernelrpc_mach_port_deallocate_trap
            task, port = args[:2]
            self.log(f'Mach port_deallocate(task=0x{task:x}, port=0x{port:x})')
            if task != TASK_PORT:
                return 4
            if not self.send_rights[port]:
                return 15
            self.send_rights[port] -= 1
            return 0
        if trap == -19:  # _kernelrpc_mach_port_mod_refs_trap
            task, port, right, raw_delta = args[:4]
            delta, = struct.unpack('<i', struct.pack('<I', raw_delta))
            if task != TASK_PORT or right != 0:
                return 4
            if not self.send_rights[port] or self.send_rights[port] + delta < 0:
                return 15
            self.send_rights[port] += delta
            return 0
        if trap == -21:  # _kernelrpc_mach_port_insert_right_trap
            task, name, port, disposition = args[:4]
            if task != TASK_PORT or name != port or port not in self.receive_rights or disposition != 20:
                return 4
            self.send_rights[port] += 1
            self.log(f'Mach port_insert_right(make-send, 0x{port:x})')
            return 0
        if trap == -89:
            self.cpu.mem_write(args[0], struct.pack('<2I', 1, 1))
            return 0
        if trap == -31:
            return self.mach_msg(*args[:5])
        if trap == -33 and args[0] in self.semaphores:  # semaphore_signal
            self.semaphores[args[0]] += 1
            return 0
        if trap == -36 and self.semaphores.get(args[0], 0) > 0:  # semaphore_wait
            self.semaphores[args[0]] -= 1
            return 0
        registers = ', '.join(f'0x{value:x}' for value in args[:4])
        raise ValueError(f'{self.location(self.trap_pc)}: unsupported Mach trap {trap} ({registers})')

    def mach_msg(self, address, options, send_size, receive_size, receive_name):
        if options != SEND_RECEIVE or send_size < MSG_HEADER.size:
            self.log(f'Mach mach_msg(options=0x{options:x}, send={send_size}, receive={receive_size})')
            return 0x10000002  # MACH_SEND_INVALID_DATA
        if receive_name != REPLY_PORT:
            return 0x10004002  # MACH_RCV_INVALID_NAME
        bits, _, remote, local, _, message_id = MSG_HEADER.unpack(
            self.cpu.mem_read(address, MSG_HEADER.size)
        )
        # The send side takes the byte count from the trap, not msgh_size in user memory.
        size = send_size
        self.log(f'Mach mach_msg(id={message_id}, remote=0x{remote:x}, local=0x{local:x}, size={size})')
        if remote not in (HOST_PORT, TASK_PORT, BOOTSTRAP_PORT, self.thread_port,
                          SYSTEM_CLOCK_PORT, CALENDAR_CLOCK_PORT):
            return 0x10000003  # MACH_SEND_INVALID_DEST
        if bits != 0x1513 or local != receive_name:
            return 0x10000002

        reply_bits = 18 << 8  # the reply receive right
        route = (remote, message_id)
        ports = {
            (TASK_PORT, TASK_GET_SPECIAL_PORT): {4: BOOTSTRAP_PORT},
            (HOST_PORT, HOST_GET_CLOCK_SERVICE): {0: SYSTEM_CLOCK_PORT, 1: CALENDAR_CLOCK_PORT},
        }
        if route in ports:
            if size != 36:
                return 0x10000002
            ndr, selector = struct.unpack('<8sI', self.cpu.mem_read(address + 24, 12))
            port = ports[route].get(selector)
            if ndr != NDR or port is None:
                payload = NDR + struct.pack('<i', 4)
            else:
                reply_bits |= 0x80000000
                # One inline port descriptor with a transferred send right.
                payload = struct.pack('<IIIHBB', 1, port, 0, 0, 17, 0)
        elif route == (TASK_PORT, TASK_GET_EXCEPTION_PORTS):
            if size != 36:
                return 0x10000002
            # MIG reserves 32 inline port descriptors. No exception handlers
            # are installed, so all descriptors are null and the count is zero.
            reply_bits |= 0x80000000
            descriptor = struct.pack('<IIHBB', 0, 0, 0, 17, 0)
            payload = struct.pack('<I', 32) + descriptor * 32 + NDR + bytes(4)
        elif route == (TASK_PORT, 3229):  # mach_port_set_context
            if size != 40:
                return 0x10000002
            ndr, port, context = struct.unpack('<8s2I', self.cpu.mem_read(address + 24, 16))
            if ndr != NDR or port not in self.receive_rights:
                payload = NDR + struct.pack('<i', 4)
            else:
                self.receive_rights[port] = context
                payload = NDR + struct.pack('<i', 0)
        elif route == (TASK_PORT, SEMAPHORE_CREATE):
            if size != 40:
                return 0x10000002
            ndr, policy, initial = struct.unpack('<8sii', self.cpu.mem_read(address + 24, 16))
            if ndr != NDR or policy not in (0, 1) or initial < 0:
                payload = NDR + struct.pack('<i', 4)
            else:
                port = self.allocate_port()
                self.semaphores[port] = initial
                reply_bits |= 0x80000000
                payload = struct.pack('<IIIHBB', 1, port, 0, 0, 17, 0)
        elif route == (HOST_PORT, HOST_INFO):
            if size != 40:
                return 0x10000002
            ndr, flavor, limit = struct.unpack('<8s2I', self.cpu.mem_read(address + 24, 16))
            self.log(f'MIG host_info(flavor={flavor}, count={limit})')
            flavors = {
                1: (1, 1, MEMORY_SIZE, 12, 9, 0, 1, 1, 1, 1, MEMORY_SIZE, 0),
                5: (80, 64, 52, 31, 0, 0, 0, 127),
            }
            if ndr != NDR or flavor not in flavors:
                payload = NDR + struct.pack('<i', 4)  # KERN_INVALID_ARGUMENT
            else:
                data = flavors[flavor]
                data = data[:limit]
                payload = NDR + struct.pack(f'<2I{len(data)}I', 0, len(data), *data)
        else:
            payload = NDR + struct.pack('<i', -303)  # MIG_BAD_ID
        size = MSG_HEADER.size + len(payload)
        trailer = struct.pack('<2I', 0, 8)
        if receive_size < size + len(trailer):
            return 0x10004004  # MACH_RCV_TOO_LARGE
        reply = MSG_HEADER.pack(reply_bits, size, 0, local, 0, message_id + 100) + payload
        self.cpu.mem_write(address, reply + trailer)
        self.log(f'MIG reply id={message_id + 100}, size={size}')
        return 0


def inspect(image):
    print(f'{image.path} ({"MH_DYLINKER" if image.file_type == MH_DYLINKER else "MH_EXECUTE"})')
    if image.entry is not None:
        print(f'  entry 0x{image.entry:08x}')
    if image.interpreter:
        print(f'  interpreter {image.interpreter}')
    for s in image.segments:
        print(f'  {s.name:<12} 0x{s.address:08x} size=0x{s.size:x} file=0x{s.file_size:x} prot={s.protection}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image', type=Path)
    parser.add_argument('--dyld', type=Path, help='local ARMv7 image for LC_LOAD_DYLINKER')
    parser.add_argument('--root', type=Path, help='read-only guest filesystem with the ARMv7 shared cache')
    parser.add_argument('--argv0', help='path the guest sees in the process startup stack')
    parser.add_argument('--inspect', action='store_true', help='print the Mach-O layout and stop')
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--stop-at-entry', action='store_true', help='stop successfully at the main executable entry')
    parser.add_argument('--limit', type=int, default=2_000_000, help='guest instruction limit per execution slice')
    args = parser.parse_args()
    if args.limit < 1:
        parser.error('--limit must be positive')
    try:
        image = read_image(args.image)
        if args.inspect:
            inspect(image)
            return 0
        if image.file_type != MH_EXECUTE:
            raise ValueError('the main image must be an MH_EXECUTE')
        dyld = read_image(args.dyld) if args.dyld else None
        if bool(image.interpreter) != bool(dyld):
            raise ValueError(f'interpreter expected: {image.interpreter or "none"} (use --dyld for a dynamic image)')
        if dyld and dyld.file_type != MH_DYLINKER:
            raise ValueError('--dyld requires an MH_DYLINKER image')
        emulator = Emulator(root=args.root, trace=args.trace, stop_at_entry=args.stop_at_entry)
        return emulator.run(image, dyld, [args.argv0 or str(args.image)], args.limit)
    except (ValueError, OSError, UcError) as exc:
        print(f'emu: {exc}', file=sys.stderr)
        return 125


if __name__ == '__main__':
    sys.exit(main())
