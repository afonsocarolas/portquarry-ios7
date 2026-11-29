"""Run the original compositor routines and their native equivalents on the same inputs.

Usage: check_native_spans.py --root FIRMWARE [--skip-session]

The pixel loops and the rasterizer's loops get random inputs. The routines that stand for whole
rasterizer functions need the compositor's own data, so the Home screen session is run once
with PQ_NATIVE_CHECK=1: there every call runs natively and as guest code from the same state,
and the registers and every byte written are compared.

Needs the interpreter (PYTHONPATH=cpu/python); Unicorn has no native routines to compare.
"""
import argparse
import os
import random
import re
import struct
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from unicorn import UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, Uc  # noqa: E402
from unicorn.arm_const import (UC_ARM_REG_CPSR, UC_ARM_REG_D0, UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_R1,  # noqa: E402
                               UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP)

from guest_fast_paths import (EDGE_SETUP, EDGE_STEP, GRAY_BILINEAR, MODULATE, QUARTZCORE_LOOPS,  # noqa: E402
                              QUARTZCORE_ROUTINES, ROW_END, ROW_SETUP, SPAN_BILINEAR, SPAN_BILINEAR_OPAQUE, SPAN_FILL,
                              SPAN_NEAREST, SPAN_NEAREST_OPAQUE, SPAN_OFFSET, SPAN_SOURCE_OVER, TEXTURE_SPAN)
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
    entries = [(address, routine) for address, routine in QUARTZCORE_ROUTINES]
    entries += [(address, routine) for address, _, routine in QUARTZCORE_LOOPS]
    first = min(address for address, _ in entries) & ~0xfff
    size = (max(address for address, _ in entries) & ~0xfff) + 0x2000 - first
    cpu.mem_map(first, size, UC_PROT_ALL)
    cpu.mem_write(first, cache_bytes(cache, first, size))
    if native:
        for address, routine in entries:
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


def run_loop(cpu, start, after, registers, doubles):
    """Runs the guest from `start` to `after` and returns every register and flag it leaves."""
    for index in range(13):
        cpu.reg_write(UC_ARM_REG_R0 + index, registers.get(index, 0x5a5a0000 + index))
    cpu.reg_write(UC_ARM_REG_SP, registers.get(13, STACK + 0x1000))
    cpu.reg_write(UC_ARM_REG_LR, registers.get(14, 0))
    cpu.reg_write(UC_ARM_REG_CPSR, 0x30 | registers.get('flags', 0))
    for index, value in enumerate(doubles):
        cpu.reg_write(UC_ARM_REG_D0 + index, value)
    cpu.emu_start(start | 1, after, count=5_000)
    state = [cpu.reg_read(UC_ARM_REG_R0 + index) for index in range(13)]
    state += [cpu.reg_read(UC_ARM_REG_SP), cpu.reg_read(UC_ARM_REG_LR), cpu.reg_read(UC_ARM_REG_CPSR)]
    return state + [cpu.reg_read(UC_ARM_REG_D0 + index) for index in range(32)]


def floats(random_source, count):
    """Ordinary values with a few zeros, denormals, infinities and NaNs among them."""
    words = []
    for _ in range(count):
        kind = random_source.random()
        if kind < 0.85:
            words.append(struct.unpack('<I', struct.pack('<f', random_source.uniform(-2000, 2000)))[0])
        elif kind < 0.9:
            words.append(random_source.choice((0, 0x80000000, 1, 0x807fffff, 0x7f800000, 0xff800000, 0x7fc00001, 0x7f800001)))
        else:
            words.append(random_source.getrandbits(32))
    return struct.pack(f'<{count}I', *words)


def mask_of(random_source):
    return random_source.getrandbits(random_source.choice((0, 1, 3, 5, 9, 13, 20, 20, 32)))


def loop_case(routine, start, random_source):
    """Registers and memory for one of the rasterizer's loops over the interpolated values."""
    doubles = [struct.unpack('<Q', floats(random_source, 2))[0] for _ in range(32)]
    registers = {'flags': random_source.getrandbits(4) << 28}
    # Arrays as the rasterizer lays them out, 20 values apart, and sometimes one on another.
    slot = lambda: STATE + 0x100 + 4 * random_source.randint(0, 200)
    sp = STACK + 0x1000
    if routine == EDGE_SETUP:
        registers.update({4: mask_of(random_source), 2: slot(), 3: slot(), 14: slot(), 0: slot()})
    elif routine == EDGE_STEP:
        registers.update({4: mask_of(random_source), 9: mask_of(random_source), 2: sp + 0x2a0, 3: sp + 0x200})
        if random_source.random() < 0.3:
            registers.update({2: slot(), 3: slot()})
    else:
        registers.update({6: mask_of(random_source), 2: slot(), 3: slot(), 1: 0 if random_source.random() < 0.9 else 1})
    return {STATE: floats(random_source, 0x200), STACK: bytes(0x1000) + floats(random_source, 0x100)}, registers, doubles


def check_loops(original, native, cases, random_source):
    names = {EDGE_SETUP: 'edge setup loop', EDGE_STEP: 'edge step loops', SPAN_OFFSET: 'span offset loop'}
    for start, after, routine in QUARTZCORE_LOOPS:
        slower = faster = 0
        for case in range(cases):
            memory, registers, doubles = loop_case(routine, start, random_source)
            results = []
            for cpu in (original, native):
                for region, data in memory.items():
                    cpu.mem_write(region, data)
                before = cpu.instructions_executed
                state = run_loop(cpu, start, after, registers, doubles)
                results.append((state, bytes(cpu.mem_read(STATE, REGION)), bytes(cpu.mem_read(STACK, 0x2000)),
                                cpu.instructions_executed - before))
            if results[0][:3] != results[1][:3]:
                differing = [index for index, (a, b) in enumerate(zip(results[0][0], results[1][0])) if a != b]
                raise AssertionError(f'{names[routine]} at 0x{start:x}: case {case} differs (registers {differing}) '
                                     f'for {registers}')
            if registers.get(1) != 1:  # the span loop is left to the guest when its counter is not zero
                slower += results[0][3]
                faster += results[1][3]
        if faster >= slower / 5:
            raise AssertionError(f'{names[routine]}: the native routine did not run ({faster} against {slower} instructions)')
        print(f'PASS: {names[routine]} at 0x{start:x} leaves the registers, flags and memory of the original code '
              f'in {cases} random cases ({slower} guest instructions replaced)')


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


def gray_case(random_source):
    """An 8-bit grey texture for the bilinear sampler at 0x314bc478; otherwise as `sampler_case`."""
    width, height = random_source.randint(1, 96), random_source.randint(1, 64)
    stride = width + random_source.randint(0, 7)
    texels = random_source.randbytes(stride * height)
    count = random_source.randint(0, 300)
    span = lambda size: random_source.choice((1, 1, 1, 2, 3)) * random_source.randint(-size * 0x4000, size * 0x14000)
    step = lambda: random_source.choice((0x10000, 0x10000, 0x8000, 0x20000, random_source.randint(-0x30000, 0x30000)))
    state = bytearray(0x40)
    struct.pack_into('<I', state, 0, IMAGE)
    struct.pack_into('<4i', state, 0x20, span(width), step(), span(height), random_source.choice((0, 0, step())))
    image = bytearray(0x20)
    struct.pack_into('<2I', image, 0, TEXELS, stride)
    struct.pack_into('<2i', image, 0x10, (width - 1) << 16, (height - 1) << 16)
    return {STATE: bytes(state), IMAGE: bytes(image), TEXELS: texels, OUTPUT: bytes(4 * count + 8)}, (STATE, count, OUTPUT)


def modulate_case(random_source):
    """`modulate(output, input, color, count)`: a layer's opacity, sometimes applied in place."""
    count = random_source.randint(0, 301)
    pixels = random_source.randbytes(4 * count + 8)
    color = random_source.choice((0xffffffff, 0, 0x80808080, 0x40404040, random_source.getrandbits(32)))
    if random_source.random() < 0.5:
        return {UNDER: pixels, OUTPUT: bytes(4 * count + 8)}, (UNDER, UNDER, color, count)
    return {TEXELS: pixels, OUTPUT: bytes(4 * count + 8)}, (OUTPUT, TEXELS, color, count)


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


def check_session(root):
    """Compares every native routine with the guest code while SpringBoard and Settings draw."""
    tests = Path(__file__).resolve().parent
    environment = dict(os.environ, PQ_NATIVE_CHECK='1')
    run = subprocess.run([sys.executable, str(tests / 'check_home_session.py'), '--root', str(root), '--output',
                          'build/ios6-native-check'], env=environment, capture_output=True, text=True, timeout=1500)
    if run.returncode:
        raise AssertionError(f'the Home screen session failed under the check:\n{run.stderr[-2000:]}')
    totals = {}
    for routine, ran, differed, declined in re.findall(
            r'native routine (\d+): compared (\d+) times, (\d+) differed, left to the guest (\d+) times', run.stderr):
        row = totals.setdefault(int(routine), [0, 0, 0])
        for index, count in enumerate((ran, differed, declined)):
            row[index] += int(count)
    differing = {routine: row[1] for routine, row in totals.items() if row[1]}
    if differing:
        report = '\n'.join(line for line in run.stderr.splitlines() if 'differs from the guest code' in line)
        raise AssertionError(f'native routines differ from the guest code: {differing}\n{report}')
    # The scanline routines draw every layer. The others serve cases the span routine now mostly
    # handles itself; they are compared whenever they run, and any difference fails above.
    required = ((ROW_SETUP, 'scanline setup'), (ROW_END, 'scanline end'), (SPAN_FILL, 'span routine'))
    optional = ((TEXTURE_SPAN, 'texture span routine'), (MODULATE, 'opacity routine'),
                (GRAY_BILINEAR, 'grey bilinear sampler'))
    for routine, name in required + optional:
        ran, _, declined = totals.get(routine, (0, 0, 0))
        if not ran:
            if (routine, name) in required:
                raise AssertionError(f'the {name} never ran natively in the Home screen session')
            continue
        print(f'PASS: {name} matches the original code in {ran} calls of the Home screen session '
              f'({declined} more were left to the guest)')


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--cases', type=int, default=400)
    parser.add_argument('--skip-session', action='store_true', help='only the random cases')
    args = parser.parse_args()
    cache = args.root / CACHE
    verify_ios6_cache(cache, 'the native span check')
    original, native = machine(cache, False), machine(cache, True)
    if not hasattr(native, 'native_add'):
        raise SystemExit('run this check on the interpreter: PYTHONPATH=cpu/python')
    random_source = random.Random(6)
    makers = {SPAN_NEAREST: sampler_case, SPAN_BILINEAR_OPAQUE: sampler_case, SPAN_SOURCE_OVER: blend_case,
              SPAN_NEAREST_OPAQUE: sampler_case, SPAN_BILINEAR: sampler_case, MODULATE: modulate_case,
              GRAY_BILINEAR: gray_case}
    names = {SPAN_NEAREST: 'nearest sampler', SPAN_BILINEAR_OPAQUE: 'opaque bilinear sampler',
             SPAN_SOURCE_OVER: 'source-over blend', SPAN_NEAREST_OPAQUE: 'opaque nearest sampler',
             SPAN_BILINEAR: 'bilinear sampler', MODULATE: 'opacity (modulate)', GRAY_BILINEAR: 'grey bilinear sampler'}
    for address, routine in QUARTZCORE_ROUTINES:
        if routine not in makers:
            continue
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
    check_loops(original, native, args.cases, random_source)
    if not args.skip_session:
        check_session(args.root)


if __name__ == '__main__':
    main()
