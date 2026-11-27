"""Verify the ARM32 fstat64_extended output and guest file security behavior."""

import errno
import os
import stat
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from unicorn import UC_PROT_ALL, UC_PROT_READ
from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R12

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator, REG_ARGS


def syscall(runtime, number, *arguments):
    cpu = runtime.cpu
    cpu.reg_write(UC_ARM_REG_PC, 0x1004)
    cpu.reg_write(UC_ARM_REG_R12, number)
    for index, register in enumerate(REG_ARGS):
        cpu.reg_write(register, arguments[index] if index < len(arguments) else 0)
    runtime.interrupt(cpu, 2, None)
    return cpu.reg_read(UC_ARM_REG_R0), bool(cpu.reg_read(UC_ARM_REG_CPSR) & (1 << 29))


with TemporaryDirectory(prefix='portquarry-stat-test-') as temporary:
    root = Path(temporary)
    (root / 'private/var/mobile').mkdir(parents=True)
    (root / 'var').symlink_to('private/var')
    runtime = Emulator(root=root)
    cpu = runtime.cpu
    cpu.mem_map(0x1000, 0x1000, UC_PROT_ALL)
    cpu.mem_map(0x2000, 0x1000, UC_PROT_READ)
    cpu.mem_write(0x1000, bytes.fromhex('800000ef'))  # svc #0x80
    cpu.mem_write(0x1100, b'/var/mobile/Photos.sqlite\0')
    fd, failed = syscall(runtime, 5, 0x1100, 0x202, 0o640)  # O_CREAT | O_RDWR
    assert not failed
    try:
        data = b'guest database'
        runtime.files[fd].write(data)
        assert syscall(runtime, 339, fd, 0x1300) == (0, False)
        expected = bytes(cpu.mem_read(0x1300, 108))
        assert struct.unpack_from('<H', expected, 4)[0] == stat.S_IFREG | 0o640
        assert struct.unpack_from('<q', expected, 60)[0] == len(data)

        cpu.mem_write(0x11ff, b'\xee' * 110)
        cpu.mem_write(0x1400, b'\xcc' * 16)
        cpu.mem_write(0x1500, struct.pack('<2I', 428, 0xfeedbeef))
        assert syscall(runtime, 343, fd, 0x1200, 0x1400, 0x1500) == (0, False)
        assert bytes(cpu.mem_read(0x11ff, 110)) == b'\xee' + expected + b'\xee'
        assert bytes(cpu.mem_read(0x1400, 16)) == b'\xcc' * 16
        assert bytes(cpu.mem_read(0x1500, 8)) == struct.pack('<2I', 0, 0xfeedbeef)

        cpu.mem_write(0x1500, b'\xff' * 4)
        assert syscall(runtime, 343, fd, 0x1200, 0, 0x1500) == (0, False)
        assert bytes(cpu.mem_read(0x1500, 4)) == b'\xff' * 4
        assert syscall(runtime, 343, fd, 0x1200, 0, 0x3000) == (0, False)
        assert syscall(runtime, 343, fd, 0x1200, 0x3000, 0x1500) == (0, False)
        assert bytes(cpu.mem_read(0x1500, 4)) == bytes(4)

        for bad_size in (0, 0x2000, 0x3000):
            assert syscall(runtime, 343, fd, 0x1200, 0x1400, bad_size) == (errno.EFAULT, True)
        for bad_stat in (0, 0x2000, 0x3000):
            cpu.mem_write(0x1500, b'\xff' * 4)
            assert syscall(runtime, 343, fd, bad_stat, 0x1400, 0x1500) == (errno.EFAULT, True)
            assert bytes(cpu.mem_read(0x1500, 4)) == bytes(4)
        cpu.mem_write(0x1500, b'\xff' * 4)
        assert syscall(runtime, 343, 255, 0x1200, 0x1400, 0x1500) == (errno.EBADF, True)
        assert bytes(cpu.mem_read(0x1500, 4)) == b'\xff' * 4
        assert bytes(cpu.mem_read(0x2000, 108)) == bytes(108)
    finally:
        runtime.close_fd(fd)
        runtime.filesystem.close()

print('PASS: fstat64_extended writes ARM32 stat64 and reports absent guest file security')
