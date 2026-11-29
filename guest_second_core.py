"""Runs one guest thread on a second interpreter core, in its own host thread.

A guest process has one interpreter core, and its threads take turns on it. The original
compositor runs in a thread of each app and does little but compute, so while it draws, the
app's other threads wait. With a second core that thread runs beside them.

The second core only executes guest code. As soon as the thread makes a supervisor call, reaches
a hooked address or faults, it stops with the PC still on that instruction; the scheduler takes
the thread back, the first core repeats the instruction, and everything the kernel layer does
keeps happening in one host thread. Unicorn has no second core, and there threads take turns as
before. PQ_SECOND_CORE=0 turns this off.
"""
import os
import threading

from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_PC

# The thread CoreAnimation starts for its render server in every app that has a window.
RENDER_SERVER_THREAD = b'com.apple.CoreAnimation.render-server'
# On the first core such a thread gets short turns, so that it is back on its own core soon.
FIRST_CORE_QUANTUM = 20_000


def second_core_for(cpu):
    """Returns a runner for `cpu`, or None where a second core is not available or not wanted."""
    if os.environ.get('PQ_SECOND_CORE') == '0' or os.environ.get('PQ_NATIVE_CHECK'):
        return None
    if not hasattr(cpu, 'second_core'):
        return None
    return SecondCoreRunner(cpu)


class SecondCoreRunner:
    def __init__(self, cpu):
        self.core = cpu.second_core()
        self._first = cpu
        self.thread = None  # the guest thread on the core
        self.turns = 0
        self._start = threading.Event()
        self._finished = threading.Event()
        self._recalled = False
        self._closing = False
        # Tells a scheduler that waits for descriptors that the thread has come back.
        self.wake_read, self._wake_write = os.pipe()
        os.set_blocking(self.wake_read, False)
        os.set_blocking(self._wake_write, False)
        self._host = threading.Thread(target=self._work, name='guest-second-core', daemon=True)
        self._host.start()

    def _work(self):
        while True:
            self._start.wait()
            self._start.clear()
            if self._closing:
                return
            while True:
                reason = self.core.run()
                # The core also stops when the memory map changes under it or a request was left
                # over from the previous thread; only a recall ends the turn.
                if reason != self.core.STOPPED_ON_REQUEST or self._recalled:
                    break
            self._finished.set()
            # The scheduler is either waiting for descriptors or running another thread.
            try:
                os.write(self._wake_write, b'\0')
            except OSError:
                pass
            self._first.emu_stop()

    @staticmethod
    def suits(thread):
        return thread.name == RENDER_SERVER_THREAD

    def give(self, thread):
        """Starts `thread`, whose registers are in its saved context, on the second core."""
        self.core.context_restore(thread.context)
        self.thread = thread
        self.turns += 1
        self._recalled = False
        self._finished.clear()
        self._start.set()

    def take(self, wait=False):
        """Returns the thread once it has stopped, with its context saved; `wait` stops it first."""
        if self.thread is None:
            return None
        if not self._finished.is_set():
            if not wait:
                return None
            self._recalled = True
            self.core.stop()
            self._finished.wait()
        thread, self.thread = self.thread, None
        self.core.context_update(thread.context)
        thread.entry = self.core.reg_read(UC_ARM_REG_PC) | bool(self.core.reg_read(UC_ARM_REG_CPSR) & 0x20)
        try:
            os.read(self.wake_read, 64)
        except OSError:
            pass
        return thread

    def wait(self, seconds):
        """Waits until the thread on the core has stopped, at most `seconds`."""
        self._finished.wait(seconds)

    def close(self):
        """Stops the host thread. The thread on the core, if any, has to be taken first."""
        self._closing = True
        self._start.set()
        self._host.join()
        for descriptor in (self.wake_read, self._wake_write):
            os.close(descriptor)
