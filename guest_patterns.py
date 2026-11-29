"""Give the original compositor larger tiles for pattern colours.

The software compositor of iOS 6 draws a pattern colour one tile at a time, and the pinstripes
behind every grouped table are a tile of 8 × 1 points: some fifteen thousand polygons for one
frame of Settings. When UIKit makes a pattern colour from a small image, the guest is asked
to draw that image as a pattern into a larger one first, and the colour is made from that.
The picture on screen is the same; the tiles are a few hundred times fewer.
"""
import math
import os
import struct

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_R2

from guest_calls import GuestCalls, float_bits
from guest_symbols import CacheSymbols

MINIMUM_SIDE = 64.0   # points; tiles at least this large are left alone
MAXIMUM_SIDE = 512.0
# -[UIColor initWithPatternImage:] in UIKit of the iPhone3,1 10A403 cache.
INIT_WITH_PATTERN_IMAGE = 0x34e37810


def install_pattern_tiling(runtime, cache_path):
    """Call before the guest starts, and only for the verified original 10A403 cache."""
    if os.environ.get('PQ_NO_PATTERN_TILING'):
        return
    symbols = CacheSymbols(cache_path)
    try:
        objc = lambda name: symbols.address('libobjc.A.dylib', name)
        uikit = lambda name: symbols.address('UIKit', name)
        send, send_struct = objc('_objc_msgSend'), objc('_objc_msgSend_stret')
        register_selector = objc('_sel_registerName')
        begin_context = uikit('_UIGraphicsBeginImageContextWithOptions')
        context_image = uikit('_UIGraphicsGetImageFromCurrentImageContext')
        end_context = uikit('_UIGraphicsEndImageContext')
    finally:
        symbols.close()
    cpu = runtime.cpu
    calls = GuestCalls(runtime)
    selectors = {}
    busy, passing = set(), set()

    def enlarge(cpu, _address, _size, _data):
        thread = runtime.thread.tid
        if thread in passing:
            passing.discard(thread)
            return
        if thread in busy:
            return  # drawing the image as a pattern makes a pattern colour of its own
        image = cpu.reg_read(UC_ARM_REG_R2)
        if not image:
            return
        busy.add(thread)
        larger = []

        def sequence(scratch):
            if not selectors:
                for name in (b'size', b'scale', b'drawAsPatternInRect:'):
                    cpu.mem_write(scratch, name + b'\0')
                    selectors[name] = yield (register_selector, scratch)
            yield (send_struct, scratch, image, selectors[b'size'])
            width, height = struct.unpack('<2f', cpu.mem_read(scratch, 8))
            scale = yield (send, image, selectors[b'scale'])
            if not (math.isfinite(width) and math.isfinite(height) and 0.5 <= width <= MAXIMUM_SIDE
                    and 0.5 <= height <= MAXIMUM_SIDE) or (width >= MINIMUM_SIDE and height >= MINIMUM_SIDE):
                return
            across = max(1, min(math.ceil(MINIMUM_SIDE / width), int(MAXIMUM_SIDE // width)))
            down = max(1, min(math.ceil(MINIMUM_SIDE / height), int(MAXIMUM_SIDE // height)))
            if across * down == 1:
                return
            total = (float_bits(width * across), float_bits(height * down))
            yield (begin_context, *total, 0, scale)
            yield (send, image, selectors[b'drawAsPatternInRect:'], 0, 0, *total)
            result = yield (context_image,)
            yield (end_context,)
            if result:
                larger.append(result)
                runtime.log(f'pattern tile of {width:g} × {height:g} points drawn {across} × {down} times')

        def finish(cpu):
            busy.discard(thread)
            passing.add(thread)
            if larger:
                cpu.reg_write(UC_ARM_REG_R2, larger[0])

        calls.start(sequence, finish)

    cpu.hook_add(UC_HOOK_CODE, enlarge, begin=INIT_WITH_PATTERN_IMAGE, end=INIT_WITH_PATTERN_IMAGE)
