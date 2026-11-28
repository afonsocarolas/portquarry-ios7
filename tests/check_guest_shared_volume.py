"""Exercise shared guest files, ARM read-only mappings, and POSIX record locks."""
import errno
import fcntl
import os
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from unicorn import UC_PROT_ALL, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator, PAGE
from guest_files import GuestDataVolume


WAL = '/var/mobile/Photos.sqlite-shm'
FLOCK = struct.Struct('<qqihh')


def call(runtime, trap, *arguments):
    try:
        return runtime.bsd(trap, arguments)
    except OSError as error:
        return error.errno, True


def open_wal(runtime, mode):
    runtime.cpu.mem_write(0x1080, WAL.encode() + b'\0')
    fd, error = call(runtime, 5, 0x1080, mode, 0)
    assert not error and fd >= 3
    return fd


def load_word(runtime, address):
    runtime.cpu.reg_write(UC_ARM_REG_R1, address)
    runtime.cpu.emu_start(0x1000, 0x1004)
    return runtime.cpu.reg_read(UC_ARM_REG_R0).to_bytes(4, 'little')


def lock(runtime, fd, command, start, length, mode, whence=0):
    runtime.cpu.mem_write(0x1100, FLOCK.pack(start, length, 0, mode, whence))
    result = call(runtime, 92, fd, command, 0x1100)
    return result, FLOCK.unpack(runtime.cpu.mem_read(0x1100, FLOCK.size))


with TemporaryDirectory(prefix='portquarry-shared-volume-test-') as directory:
    root = Path(directory) / 'firmware'
    mobile = root / 'private/var/mobile'
    mobile.mkdir(parents=True)
    (root / 'var').symlink_to('private/var')
    source = mobile / 'Photos.sqlite-shm'
    source.write_bytes(b'seed' + bytes(2 * PAGE - 4))
    (root / 'immutable').write_bytes(b'firmware')

    volume = GuestDataVolume(root)
    app = Emulator(root=root, data_volume=volume, pid=42)
    assets = Emulator(root=root, data_volume=volume, pid=43)
    private = Emulator(root=root, pid=44)
    for runtime in (app, assets, private):
        runtime.cpu.mem_map(0x1000, PAGE, UC_PROT_ALL)
        runtime.cpu.mem_write(0x1000, bytes.fromhex('000091e5'))  # ldr r0, [r1]

    app.filesystem.chdir('/var/mobile')
    assert assets.filesystem.cwd == '/'
    read_fd = open_wal(app, 0)
    write_fd = open_wal(assets, 2)
    private_fd = open_wal(private, 0)
    shared_path = assets.guest_path(WAL)
    assert shared_path != source.resolve() and shared_path == app.guest_path(WAL)
    assert os.fstat(app.files[read_fd].fileno()).st_ino == os.fstat(assets.files[write_fd].fileno()).st_ino
    app.filesystem.chown('Photos.sqlite-shm', 501, 501)
    assert assets.filesystem.owner(shared_path.stat()) == (501, 501)
    assert private.guest_path(WAL) == source.resolve()

    # POSIX locks are owned by guest processes and by file identity, not by fd.
    assert lock(assets, write_fd, 8, 16, 48, 3)[0] == (0, False)
    assert lock(app, read_fd, 7, 20, 1, 1) == ((0, False), (16, 48, 43, 3, 0))
    assert lock(private, private_fd, 7, 20, 1, 1)[1][3] == 2
    assert lock(app, read_fd, 8, 20, 1, 1)[0] == (errno.EAGAIN, True)
    assert lock(app, read_fd, 9, 20, 1, 1)[0] == (errno.ENOTSUP, True)
    assert lock(assets, write_fd, 8, 40, -16, 2)[0] == (0, False)
    assert lock(app, read_fd, 8, 24, 16, 1)[0] == (0, False)
    assert lock(assets, write_fd, 8, 24, 16, 1)[0] == (0, False)
    assert lock(assets, write_fd, 7, 25, 1, 3) == ((0, False), (24, 16, 42, 1, 0))
    assert lock(app, read_fd, 7, 41, 1, 1) == ((0, False), (40, 24, 43, 3, 0))
    assert lock(app, read_fd, 8, 24, 1, 3)[0] == (errno.EBADF, True)
    second_fd = open_wal(assets, 0)
    assets.close_fd(second_fd)
    assert lock(app, read_fd, 7, 41, 1, 1)[1][3] == 2  # Any close releases the owner's locks on the inode.
    assert lock(assets, write_fd, 8, -1, 0, 3, 2)[0] == (0, False)
    assert lock(app, read_fd, 7, 2 * PAGE, 1, 1) == ((0, False), (2 * PAGE - 1, 0, 43, 3, 0))
    assert lock(assets, write_fd, 8, 0, 0, 2)[0] == (0, False)

    read_map, error = call(app, 197, 0, 2 * PAGE, UC_PROT_READ, 1, read_fd, 0, 0)
    assert not error
    copy_map, error = call(app, 197, 0, PAGE, UC_PROT_READ, 2, read_fd, 0, 0)
    assert not error
    write_map, error = call(assets, 197, 0, 2 * PAGE, UC_PROT_READ | UC_PROT_WRITE, 1, write_fd, 0, 0)
    assert not error
    view, = app.file_views
    assert view.pointer is not None and fcntl.fcntl(view.read_descriptor, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
    assert call(app, 197, 0, PAGE, UC_PROT_WRITE, 1, read_fd, 0, 0) == (errno.EACCES, True)
    assert app.vm_protect(read_map, PAGE, False, UC_PROT_READ | UC_PROT_WRITE) == 2
    assert load_word(app, read_map) == b'seed'

    assets.cpu.mem_write(write_map, b'shm!')
    assert load_word(app, read_map) == b'shm!'
    assert load_word(app, copy_map) == b'seed'
    app.cpu.mem_write(read_map, b'fake')  # A supervisor copyout cannot write through this read-only map.
    assert os.pread(assets.files[write_fd].fileno(), 4, 0) == b'shm!'
    assert load_word(app, read_map) == b'shm!'
    os.pwrite(assets.files[write_fd].fileno(), b'tail', PAGE)
    assert load_word(app, read_map + PAGE) == b'tail'
    assert source.read_bytes()[:4] == b'seed'

    app.close_fd(read_fd)
    assets.deallocate_memory(write_map, 2 * PAGE)
    assert call(assets, 201, write_fd, PAGE, 0) == (errno.EBUSY, True)
    assert load_word(app, read_map + PAGE) == b'tail'
    app.deallocate_memory(read_map + PAGE, PAGE)
    assert call(assets, 201, write_fd, PAGE, 0) == (0, False)
    assert load_word(app, read_map) == b'shm!'
    app.deallocate_memory(read_map, PAGE)
    app.deallocate_memory(copy_map, PAGE)
    assets.close_fd(write_fd)
    assert not volume.file_views and not volume.record_locks.files

    app.filesystem.close()
    assert assets.guest_path(WAL).read_bytes()[:4] == b'shm!'
    assets.filesystem.rename(WAL, WAL + '.backup')
    assert not assets.guest_path(WAL).exists() and private.guest_path(WAL).read_bytes()[:4] == b'seed'
    overlay_path = Path(volume.overlay.name)
    assets.filesystem.close()
    private.close_fd(private_fd)
    private.filesystem.close()
    volume.close()
    assert not overlay_path.exists() and source.exists()

print('PASS: shared guest files, per-process record locks, and coherent read-only ARM mappings')
