"""Run the original compositor span routines and their native equivalents on the same inputs.

Usage: check_native_spans.py --root FIRMWARE

Needs the interpreter (PYTHONPATH=cpu/python); Unicorn has no native routines to compare.
"""
import argparse
import random
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unicorn import UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, Uc  # noqa: E402
from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,  # noqa: E402
                               UC_ARM_REG_SP)

from guest_fast_paths import (QUARTZCORE_ROUTINES, SPAN_BILINEAR, SPAN_BILINEAR_OPAQUE, SPAN_NEAREST,  # noqa: E402
                              SPAN_NEAREST_OPAQUE, SPAN_SOURCE_OVER)
from guest_render import verify_ios6_cache  # noqa: E402

CACHE = 'System/Library/Caches/com.apple.dyld/dyld_shared_cache_armv7'
STATE, IMAGE, TEXELS, OUTPUT, UNDER, STACK, RETURN = (0x10000000, 0x10001000, 0x11000000, 0x12000000, 0x13000000,
                                                      0x14000000, 0x15000000)
REGION = 0x40000


def cache_bytes(path, address, size):
    with path.open('rb') as cache:
        offset, count = struct.unpack_from('<2I', cache.read(24), 16)
        cache.seek(offset)
        for _ in range(count):
            start, length, file_offset, _, _ = struct.unpack('<QQQII', cache.read(32))
            if start <= address and address + size <= start + length:
                cache.seek(file_offset + address - start)
                return cache.read(size)
    raise ValueError(f'0x{address:x} is not in the shared cache')


def machine(cache, native):
    cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    first = min(address for address, _ in QUARTZCORE_ROUTINES) & ~0xfff
    size = (max(address for address, _ in QUARTZCORE_ROUTINES) & ~0xfff) + 0x2000 - first
    cpu.mem_map(first, size, UC_PROT_ALL)
    cpu.mem_write(first, cache_bytes(cache, first, size))
    if native:
        for address, routine in QUARTZCORE_ROUTINES:
            cpu.native_add(address, routine)
    for region in (STATE, TEXELS, OUTPUT, UNDER, STACK, RETURN):
        cpu.mem_map(region, REGION, UC_PROT_ALL)
    cpu.mem_write(RETURN, b'\x00\xbf' * 8)  # Thumb NOPs to return to
    return cpu


def call(cpu, address, arguments):
    for register, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), arguments):
        cpu.reg_write(register, value & 0xffffffff)
    cpu.reg_write(UC_ARM_REG_SP, STACK + REGION - 0x100)
    cpu.reg_write(UC_ARM_REG_LR, RETURN | 1)
    cpu.emu_start(address | 1, RETURN, count=20_000_000)


def sampler_case(random_source):
    width, height = random_source.randint(1, 96), random_source.randint(1, 64)
    stride = (width + random_source.randint(0, 3)) * 4
    texels = random_source.randbytes(stride * height)
    count = random_source.randint(0, 300)
    # Coordinates run inside, across and far outside the texture, at any scale and direction.
    span = lambda size: random_source.choice((1, 1, 1, 2, 3)) * random_source.randint(-size * 0x4000, size * 0x14000)
    step = lambda: random_source.choice((0x10000, 0x10000, 0x8000, 0x20000, random_source.randint(-0x30000, 0x30000)))
    state = bytearray(0x40)
    struct.pack_into('<I', state, 0, IMAGE)
    struct.pack_into('<4i', state, 0x20, span(width), step(), span(height), random_source.choice((0, 0, step())))
    image = bytearray(0x20)
    struct.pack_into('<2I', image, 0, TEXELS, stride)
    struct.pack_into('<2i', image, 0x10, (width - 1) << 16, (height - 1) << 16)
    return {STATE: bytes(state), IMAGE: bytes(image), TEXELS: texels, OUTPUT: bytes(4 * count + 8)}, (STATE, count, OUTPUT)


def blend_case(random_source):
    count = random_source.randint(0, 301)
    over = bytearray(random_source.randbytes(4 * count + 8))
    for index in range(0, len(over), 4):  # mostly opaque or clear pixels, as real layers are
        kind = random_source.random()
        if kind < 0.3:
            over[index + 3] = 0xff
        elif kind < 0.5:
            over[index:index + 4] = bytes(4)
    arrangement = random_source.random()
    output = UNDER if arrangement < 0.5 else OUTPUT  # in place, as the compositor mostly calls it
    return ({TEXELS: bytes(over), UNDER: random_source.randbytes(4 * count + 8), OUTPUT: bytes(4 * count + 8)},
            (output, UNDER, TEXELS, count))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--cases', type=int, default=400)
    args = parser.parse_args()
    cache = args.root / CACHE
    verify_ios6_cache(cache, 'the native span check')
    original, native = machine(cache, False), machine(cache, True)
    if not hasattr(native, 'native_add'):
        raise SystemExit('run this check on the interpreter: PYTHONPATH=cpu/python')
    random_source = random.Random(6)
    makers = {SPAN_NEAREST: sampler_case, SPAN_BILINEAR_OPAQUE: sampler_case, SPAN_SOURCE_OVER: blend_case,
              SPAN_NEAREST_OPAQUE: sampler_case, SPAN_BILINEAR: sampler_case}
    names = {SPAN_NEAREST: 'nearest sampler', SPAN_BILINEAR_OPAQUE: 'opaque bilinear sampler',
             SPAN_SOURCE_OVER: 'source-over blend', SPAN_NEAREST_OPAQUE: 'opaque nearest sampler',
             SPAN_BILINEAR: 'bilinear sampler'}
    for address, routine in QUARTZCORE_ROUTINES:
        slower = faster = 0
        for case in range(args.cases):
            memory, arguments = makers[routine](random_source)
            results = []
            for cpu in (original, native):
                for region, data in memory.items():
                    cpu.mem_write(region, data)
                before = cpu.instructions_executed
                call(cpu, address, arguments)
                results.append((bytes(cpu.mem_read(OUTPUT, REGION)), bytes(cpu.mem_read(UNDER, REGION)),
                                cpu.instructions_executed - before))
            if results[0][:2] != results[1][:2]:
                raise AssertionError(f'{names[routine]}: case {case} differs for arguments {arguments}')
            slower += results[0][2]
            faster += results[1][2]
        if faster >= slower / 20:
            raise AssertionError(f'{names[routine]}: the native routine did not run ({faster} against {slower} instructions)')
        print(f'PASS: {names[routine]} matches the original code in {args.cases} random cases '
              f'({slower} guest instructions replaced)')


if __name__ == '__main__':
    main()
