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

# Thumb entry points in QuartzCore of the iPhone3,1 10A403 cache, at its preferred address.
QUARTZCORE_ROUTINES = (
    (0x314b972c, SPAN_NEAREST),
    (0x314ba13c, SPAN_BILINEAR_OPAQUE),
    (0x314bdddc, SPAN_SOURCE_OVER),
    (0x314b9f9c, SPAN_NEAREST_OPAQUE),
    (0x314b98c4, SPAN_BILINEAR),
)


def install_fast_paths(runtime):
    """Call only after the cache has been verified to be the original 10A403 one."""
    register = getattr(runtime.cpu, 'native_add', None)
    if register is None or os.environ.get('PQ_NO_FAST_PATHS') or runtime.cache_base != 0x30000000:
        return 0
    for address, routine in QUARTZCORE_ROUTINES:
        register(address, routine)
    runtime.log(f'{len(QUARTZCORE_ROUTINES)} compositor routines run natively')
    return len(QUARTZCORE_ROUTINES)
