"""Attach the interpreter to Unicorn as a block-by-block shadow.

Put this directory on PYTHONPATH and set PQ_SHADOW_OUT to a directory. Every
Unicorn instance in the process then has each translated block replayed by the
interpreter and compared with what Unicorn computed.
"""
import atexit
import ctypes as c
import os
import sys
import time

out = os.environ.get('PQ_SHADOW_OUT')
if out:
    import unicorn.unicorn_py3.unicorn as um
    from unicorn import arm_const as a

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    lib = c.CDLL(os.environ.get('PQ_LIB', os.path.join(root, 'target', 'release', 'libpqcpu.dylib')))
    uclib = um.uclib
    ids = ([a.UC_ARM_REG_R0 + n for n in range(13)] + [a.UC_ARM_REG_SP, a.UC_ARM_REG_LR, a.UC_ARM_REG_PC,
           a.UC_ARM_REG_CPSR, a.UC_ARM_REG_FPSCR, a.UC_ARM_REG_C13_C0_3, a.UC_ARM_REG_C13_C0_2]
           + [a.UC_ARM_REG_D0 + n for n in range(32)])
    table = (c.c_int * len(ids))(*ids)
    lib.pq_shadow_new.restype = c.c_void_p
    lib.pq_shadow_new.argtypes = [c.c_void_p, c.c_void_p, c.c_void_p]
    lib.pq_shadow_reset.argtypes = [c.c_void_p]
    lib.pq_shadow_report.argtypes = [c.c_void_p, c.c_char_p]
    add = uclib.uc_hook_add
    add.restype = c.c_int
    add.argtypes = [c.c_void_p, c.POINTER(c.c_size_t), c.c_int, c.c_void_p, c.c_void_p, c.c_uint64, c.c_uint64]
    shadows = {}
    state = {'last': time.monotonic()}
    name = os.path.basename(sys.argv[0]) or 'python'

    def report():
        for index, shadow in enumerate(shadows.values()):
            path = os.path.join(out, f'{name}-{os.getpid()}-{index}.json')
            lib.pq_shadow_report(shadow, path.encode())

    original = um.Uc.emu_start

    def emu_start(self, *args, **kwargs):
        shadow = shadows.get(id(self))
        if shadow is None:
            shadow = lib.pq_shadow_new(c.cast(uclib.uc_reg_read, c.c_void_p), c.cast(uclib.uc_mem_read, c.c_void_p),
                                       c.cast(table, c.c_void_p))
            shadows[id(self)] = shadow
            handle = c.c_size_t()
            assert add(self._uch, c.byref(handle), 8, c.cast(lib.pq_shadow_block, c.c_void_p), shadow, 1, 0) == 0
        lib.pq_shadow_reset(shadow)
        now = time.monotonic()
        if now - state['last'] > 5:
            state['last'] = now
            report()
        return original(self, *args, **kwargs)

    um.Uc.emu_start = emu_start
    atexit.register(report)
