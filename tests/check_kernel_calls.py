"""Check system calls that apps make now and then, and that unknown ones fail instead of stopping the app."""

import errno
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from unicorn import UC_PROT_ALL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator  # noqa: E402
from guest_files import GuestDataVolume  # noqa: E402

ENOSYS, KERN_FAILURE = 78, 5

with TemporaryDirectory(prefix='portquarry-kernel-calls-') as temporary:
    root = Path(temporary)
    (root / 'Library').mkdir()
    (root / 'private/var/mobile').mkdir(parents=True)
    (root / 'var').symlink_to('private/var')
    volume = GuestDataVolume(root)
    runtime = Emulator(root=root, data_volume=volume)
    runtime.trap_pc = 0
    cpu = runtime.cpu
    cpu.mem_map(0x1000, 0x2000, UC_PROT_ALL)

    # getrusage(RUSAGE_SELF): the 72-byte 32-bit struct rusage; Notes asks for it when it saves.
    cpu.mem_write(0x1100, b'\xff' * 72)
    assert runtime.bsd(117, [0, 0x1100]) == (0, False)
    seconds, microseconds = struct.unpack('<2I', cpu.mem_read(0x1100, 8))
    assert microseconds < 1_000_000 and cpu.mem_read(0x1108, 64) == bytes(64)
    assert runtime.bsd(117, [0xffffffff, 0x1100]) == (0, False)  # RUSAGE_CHILDREN: nothing
    assert cpu.mem_read(0x1100, 72) == bytes(72)
    assert runtime.bsd(117, [5, 0x1100]) == (errno.EINVAL, True)

    # A call the kernel layer does not know fails as on a kernel without it; the app goes on.
    assert runtime.bsd(165, [0, 0, 0, 0]) == (ENOSYS, True)  # quotactl
    assert runtime.mach(-48, [0, 0, 0, 0]) == KERN_FAILURE  # macx_swapon

    # Processes: an app has no children and may not start any.
    assert runtime.bsd(2, []) == (errno.EPERM, True)
    assert runtime.bsd(244, [0] * 6) == (errno.EPERM, True)
    assert runtime.bsd(7, [0xffffffff, 0, 0, 0]) == (errno.ECHILD, True)
    assert runtime.bsd(400, [0xffffffff, 0, 0, 0]) == (errno.ECHILD, True)
    assert runtime.bsd(39, []) == (1, False)
    assert runtime.bsd(81, []) == (runtime.pid, False)

    # Signals and timers.
    assert runtime.bsd(53, [0, 0x1200]) == (0, False)
    assert struct.unpack('<3I', cpu.mem_read(0x1200, 12)) == (0, 0, 4)  # SS_DISABLE
    cpu.mem_write(0x1300, b'\xff' * 16)
    assert runtime.bsd(86, [0, 0x1300]) == (0, False)
    assert cpu.mem_read(0x1300, 16) == bytes(16)

    # pathconf on the data volume.
    cpu.mem_write(0x1400, b'/Library\0')
    assert runtime.bsd(191, [0x1400, 4]) == (255, False)  # _PC_NAME_MAX
    assert runtime.bsd(191, [0x1400, 99]) == (errno.EINVAL, True)

    # poll: a regular file is ready both ways, an unknown descriptor is reported as invalid.
    cpu.mem_write(0x1500, b'/Library/file\0')
    (root / 'Library/file').write_bytes(b'data')
    fd, error = runtime.bsd(5, [0x1500, 0, 0])  # open O_RDONLY
    assert not error, fd
    cpu.mem_write(0x1600, struct.pack('<ihh', fd, 0x5, 0) + struct.pack('<ihh', 200, 0x1, 0))
    assert runtime.bsd(230, [0x1600, 2, 0]) == (2, False)
    assert struct.unpack('<h', cpu.mem_read(0x1606, 2))[0] == 0x5  # POLLIN | POLLOUT
    assert struct.unpack('<h', cpu.mem_read(0x160e, 2))[0] == 0x20  # POLLNVAL

    # writev_nocancel writes as writev does.
    cpu.mem_write(0x1800, b'/var/mobile/written\0')
    written, error = runtime.bsd(5, [0x1800, 0x202, 0o644])  # open O_RDWR | O_CREAT
    assert not error, written
    cpu.mem_write(0x1700, b'more')
    cpu.mem_write(0x1710, struct.pack('<2I', 0x1700, 4))
    assert runtime.bsd(412, [written, 0x1710, 1]) == (4, False)

    # mach_wait_until a moment that has passed returns at once.
    assert runtime.mach(-90, [0, 0]) == 0
    assert runtime.mach(-34, [0x7777]) == 4  # semaphore_signal_all on no semaphore
    volume.close()

print('PASS: getrusage, poll, pathconf, writev_nocancel and process calls answer as on iOS; unknown calls fail instead of stopping the app')
