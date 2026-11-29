"""Native equivalents for pixel loops of the original iOS 6 compositor.

QuartzCore draws every frame in software, and most of that time goes into a handful of
short span routines. The interpreter carries exact native versions of them (`cpu/src/native.rs`);
this module tells it where they start in the 10A403 shared cache. Unicorn has no such
interface, and there the guest code simply runs as it is.
"""
import os

# Routine numbers in cpu/src/native.rs.
SPAN_NEAREST = 1
SPAN_BILINEAR_OPAQUE = 2
SPAN_SOURCE_OVER = 3
SPAN_NEAREST_OPAQUE = 4
SPAN_BILINEAR = 5
EDGE_SETUP = 6
EDGE_STEP = 7
SPAN_OFFSET = 8
SPAN_FILL = 9
TEXTURE_SPAN = 10
ROW_SETUP = 11
ROW_END = 12
MODULATE = 13
GRAY_BILINEAR = 14

# Thumb entry points in QuartzCore of the iPhone3,1 10A403 cache, at its preferred address. The
# first five are whole functions; the others are loops inside the polygon rasterizer, given as
# the address of the loop and of the instruction after it.
QUARTZCORE_ROUTINES = (
    (0x314b972c, SPAN_NEAREST),
    (0x314ba13c, SPAN_BILINEAR_OPAQUE),
    (0x314bdddc, SPAN_SOURCE_OVER),
    (0x314b9f9c, SPAN_NEAREST_OPAQUE),
    (0x314b98c4, SPAN_BILINEAR),
    (0x314b6990, SPAN_FILL),
    (0x314b5398, TEXTURE_SPAN),
    (0x314b5b30, MODULATE),  # a layer's opacity, applied to a span
    (0x314bc478, GRAY_BILINEAR),  # bilinear sampling of an 8-bit grey texture
)
QUARTZCORE_LOOPS = (
    (0x314b7762, 0x314b77ae, EDGE_SETUP),
    (0x314b781c, 0x314b7884, EDGE_STEP),
    (0x314b6cee, 0x314b6d1e, SPAN_OFFSET),
    (0x314b6d30, 0x314b6d60, SPAN_OFFSET),
)
# Code that stands for a whole stretch of a function and goes on at one of several places.
QUARTZCORE_STRETCHES = (
    (0x314b7678, ROW_SETUP),  # a scanline up to the call of the span routine
    (0x314b780c, ROW_END),  # the rest of it, after the span routine
)


def install_fast_paths(runtime):
    """Call only after the cache has been verified to be the original 10A403 one."""
    register = getattr(runtime.cpu, 'native_add', None)
    if register is None or os.environ.get('PQ_NO_FAST_PATHS') or runtime.cache_base != 0x30000000:
        return 0
    for address, routine in QUARTZCORE_ROUTINES:
        register(address, routine)
    for address, _, routine in QUARTZCORE_LOOPS:
        register(address, routine)
    for address, routine in QUARTZCORE_STRETCHES:
        register(address, routine)
    count = len(QUARTZCORE_ROUTINES) + len(QUARTZCORE_LOOPS) + len(QUARTZCORE_STRETCHES)
    runtime.log(f'{count} compositor routines run natively')
    return count
