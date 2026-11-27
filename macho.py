"""Read the 32-bit Mach-O records needed by the emulator."""
from dataclasses import dataclass
from pathlib import Path
from struct import Struct, unpack_from

CPU_ARM = 12
ARM_V7 = 9
MH_EXECUTE = 2
MH_DYLINKER = 7
PAGE = 4096

HEADER = Struct('<7I')
SEGMENT = Struct('<16s8I')
ARM_STATE = Struct('<17I')
FAT_ARCH = Struct('>5I')


@dataclass(frozen=True)
class Segment:
    name: str
    address: int
    size: int
    file_offset: int
    file_size: int
    protection: int


@dataclass(frozen=True)
class Image:
    path: Path
    data: memoryview
    file_type: int
    segments: tuple[Segment, ...]
    entry: int | None
    interpreter: str | None

    @property
    def header_address(self):
        for segment in self.segments:
            if segment.file_offset == 0 and segment.file_size >= HEADER.size:
                return segment.address
        raise ValueError(f'{self.path}: no mapped Mach-O header')


def arm_slice(data):
    if data[:4] != bytes.fromhex('cafebabe'):
        return data

    if len(data) < 8:
        raise ValueError('truncated fat header')
    count, = unpack_from('>I', data, 4)
    if count > (len(data) - 8) // FAT_ARCH.size:
        raise ValueError('truncated fat architecture table')
    for cpu, subtype, offset, size, _ in FAT_ARCH.iter_unpack(data[8:8 + count * FAT_ARCH.size]):
        if cpu == CPU_ARM and subtype & 0xFFFFFF == ARM_V7:
            if offset + size > len(data):
                raise ValueError('truncated ARMv7 slice')
            return data[offset:offset + size]
    raise ValueError('no ARMv7 slice in universal binary')


def read_image(path):
    data = arm_slice(memoryview(path.read_bytes()))
    if len(data) < HEADER.size:
        raise ValueError(f'{path}: truncated Mach-O header')
    magic, cpu, subtype, file_type, count, command_bytes, _ = HEADER.unpack_from(data)
    if (magic, cpu, subtype & 0xFFFFFF) != (0xFEEDFACE, CPU_ARM, ARM_V7):
        raise ValueError(f'{path}: expected a 32-bit ARMv7 Mach-O')
    if file_type not in (MH_EXECUTE, MH_DYLINKER):
        raise ValueError(f'{path}: expected MH_EXECUTE or MH_DYLINKER')
    end = HEADER.size + command_bytes
    if end > len(data):
        raise ValueError(f'{path}: truncated load commands')

    segments, entry, interpreter = [], None, None
    offset = HEADER.size
    for _ in range(count):
        if end - offset < 8:
            raise ValueError(f'{path}: truncated load command')
        kind, size = unpack_from('<2I', data, offset)
        if size < 8 or size % 4 or offset + size > end:
            raise ValueError(f'{path}: invalid load command size {size}')
        body = data[offset + 8:offset + size]
        offset += size

        if kind == 1 and len(body) >= SEGMENT.size:  # LC_SEGMENT
            raw_name, addr, length, file_off, file_len, _, prot, _, _ = SEGMENT.unpack_from(body)
            name = bytes(raw_name).rstrip(b'\0').decode('ascii')
            if file_off + file_len > len(data) or file_len > length or addr + length > 2**32:
                raise ValueError(f'{path}: invalid segment {name}')
            if length and name != '__PAGEZERO':
                segments.append(Segment(name, addr, length, file_off, file_len, prot))
        elif kind == 5 and len(body) >= 8 + ARM_STATE.size:  # LC_UNIXTHREAD
            flavor, words = unpack_from('<2I', body)
            if flavor == 1 and words == 17:  # ARM_THREAD_STATE
                registers = ARM_STATE.unpack_from(body, 8)
                pc, cpsr = registers[-2:]
                entry = pc | bool(cpsr & 0x20)
        elif kind == 0xE and len(body) >= 4:  # LC_LOAD_DYLINKER
            string_offset, = unpack_from('<I', body)
            name, terminator, _ = bytes(body[max(0, string_offset - 8):]).partition(b'\0')
            if string_offset < 12 or not name or not terminator:
                raise ValueError(f'{path}: invalid interpreter path')
            interpreter = name.decode('ascii')
        elif kind == 0x21 and len(body) >= 12:  # LC_ENCRYPTION_INFO
            _, _, crypt_id = unpack_from('<3I', body)
            if crypt_id:
                raise ValueError(f'{path}: Mach-O contains encrypted code')
    if offset != end:
        raise ValueError(f'{path}: load command count does not match the declared size')
    return Image(path, data, file_type, tuple(segments), entry, interpreter)
