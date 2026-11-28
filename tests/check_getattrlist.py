"""Check Darwin getattrlist layout used by iOS wallpaper discovery."""

import errno
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from unicorn import UC_PROT_ALL

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emulate import Emulator


with TemporaryDirectory(prefix='portquarry-getattrlist-') as temporary:
    root = Path(temporary)
    directory = root / 'Library/Wallpaper/iPhone'
    directory.mkdir(parents=True)
    runtime = Emulator(root=root)
    cpu = runtime.cpu
    cpu.mem_map(0x1000, 0x1000, UC_PROT_ALL)
    cpu.mem_write(0x1100, b'/Library/Wallpaper/iPhone\0')
    common = 0x8800000a  # RETURNED_ATTRS, FULLPATH, OBJTYPE, DEVID
    cpu.mem_write(0x1200, struct.pack('<2H5I', 5, 0, common, 0, 0, 0, 0))
    assert runtime.file_attributes(0x1100, 0x1200, 0x1300, 4096, 9) == (0, False)
    length, returned, volume, directory_bits, file_bits, fork = struct.unpack(
        '<6I', cpu.mem_read(0x1300, 24)
    )
    assert (returned, volume, directory_bits, file_bits, fork) == (common, 0, 0, 0, 0)
    device, kind, offset, path_length = struct.unpack('<4I', cpu.mem_read(0x1318, 16))
    assert (device, kind) == (directory.stat().st_dev & 0xffffffff, 2)
    assert (offset, path_length) == (8, len('/Library/Wallpaper/iPhone') + 1)
    assert cpu.mem_read(0x1320 + offset, path_length) == b'/Library/Wallpaper/iPhone\0'
    assert length == 40 + (path_length + 3 & ~3)
    assert runtime.file_attributes(0x1100, 0x1200, 0x1300, 4096, 8) == (0, False)
    cpu.mem_write(0x1200, struct.pack('<2H5I', 5, 0, 0xa, 0, 0, 0, 0))
    assert runtime.file_attributes(0x1100, 0x1200, 0x1300, 4096, 8) == (errno.ENOTSUP, True)
    common = 0x8627de2f  # Foundation directory metadata request
    cpu.mem_write(0x1200, struct.pack('<2H5I', 5, 0, common, 0, 5, 0x3601, 0))
    assert runtime.file_attributes(0x1100, 0x1200, 0x1300, 4096, 5) == (0, False)
    length, returned, volume, directory_bits, file_bits, fork = struct.unpack(
        '<6I', cpu.mem_read(0x1300, 24)
    )
    assert 100 < length < 4096
    assert (returned, volume, directory_bits, file_bits, fork) == (common, 0, 5, 0, 0)
    name_offset, name_length = struct.unpack('<2I', cpu.mem_read(0x1318, 8))
    assert cpu.mem_read(0x1318 + name_offset, name_length) == b'iPhone\0'
    wallpaper = directory / 'default@2x.png'
    wallpaper.write_bytes(b'wallpaper pixels')
    cpu.mem_write(0x1100, b'/Library/Wallpaper/iPhone/default@2x.png\0')
    common = 0x8627de2d
    cpu.mem_write(0x1200, struct.pack('<2H5I', 5, 0, common, 0, 5, 0x3601, 0))
    assert runtime.file_attributes(0x1100, 0x1200, 0x1300, 4096, 5) == (0, False)
    returned, _, directory_bits, file_bits, _ = struct.unpack('<5I', cpu.mem_read(0x1304, 20))
    assert (returned, directory_bits, file_bits) == (common, 0, 0x3601)
    name_offset, name_length = struct.unpack('<2I', cpu.mem_read(0x1318, 8))
    extra = 0x1318 + name_offset
    assert cpu.mem_read(extra, name_length) == b'default@2x.png\0'
    link_count, size, allocation, resource_size, resource_allocation = struct.unpack(
        '<I4Q', cpu.mem_read(extra - 36, 36)
    )
    assert (link_count, size, allocation, resource_size, resource_allocation) == (
        wallpaper.stat().st_nlink, wallpaper.stat().st_size, wallpaper.stat().st_blocks * 512, 0, 0
    )
    assert runtime.bsd(347, [0, 0, 2]) == (2, False)
    record_size = struct.calcsize('<Ii5Q6I16s1024s1024s32x')
    assert runtime.bsd(347, [0x1400, record_size, 2]) == (1, False)
    assert cpu.mem_read(0x1400 + 72, 16).startswith(b'hfs\0')
    assert cpu.mem_read(0x1400 + 88, 2) == b'/\0'

print('PASS: Darwin full path attributes and mount list have the correct packed layout')
