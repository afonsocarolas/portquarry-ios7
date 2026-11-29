"""Call functions of the guest from a code hook, one after another, on the thread that hit the hook."""
import struct

from unicorn import UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm_const import (UC_ARM_REG_CPSR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4,
                               UC_ARM_REG_SP)

from macho import PAGE

ARGUMENT_REGISTERS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)


def float_bits(value):
    """A float as the guest passes it: iOS on ARMv7 hands floating-point arguments over in core registers."""
    return struct.unpack('<I', struct.pack('<f', value))[0]


class GuestCalls:
    """Runs generators that yield `(function, argument, ...)` and receive what the function returned in r0.

    The thread's registers are saved when a sequence starts and restored when it ends, so the
    guest continues at the hooked instruction as if nothing had happened, unless `finish`
    changes a register. A sequence may use `scratch` (256 bytes) for strings and results.
    """

    def __init__(self, runtime):
        self.runtime = runtime
        cpu = runtime.cpu
        stub = runtime.map_anonymous(PAGE, UC_PROT_READ | UC_PROT_WRITE)
        cpu.mem_write(stub, struct.pack('<2H', 0x47a0, 0xbf00))  # blx r4; nop
        cpu.mem_protect(stub, PAGE, UC_PROT_READ | UC_PROT_EXEC)
        self.stub = stub
        self.active = {}
        cpu.hook_add(UC_HOOK_CODE, self.returned, begin=stub + 2, end=stub + 2)

    def start(self, make_sequence, finish):
        cpu = self.runtime.cpu
        thread = self.runtime.thread.tid
        saved = cpu.context_save()
        # Unicorn keeps its own idea of the next instruction while a hook runs; restoring a
        # context is not enough to go back, the PC has to be written as well.
        resume = cpu.reg_read(UC_ARM_REG_PC) | bool(cpu.reg_read(UC_ARM_REG_CPSR) & 0x20)
        stack = (cpu.reg_read(UC_ARM_REG_SP) - 0x400) & ~7
        scratch = stack + 0x200
        self.active[thread] = (make_sequence(scratch), saved, finish, stack, resume)
        self.advance(cpu, thread, None)

    def returned(self, cpu, _address, _size, _data):
        thread = self.runtime.thread.tid
        if thread in self.active:
            self.advance(cpu, thread, cpu.reg_read(UC_ARM_REG_R0))

    def advance(self, cpu, thread, value):
        sequence, saved, finish, stack, resume = self.active[thread]
        try:
            function, *arguments = sequence.send(value)
        except StopIteration:
            del self.active[thread]
            cpu.context_restore(saved)
            cpu.reg_write(UC_ARM_REG_PC, resume)
            finish(cpu)
        else:
            for register, argument in zip(ARGUMENT_REGISTERS, arguments):
                cpu.reg_write(register, argument & 0xffffffff)
            rest = arguments[4:]
            top = (stack - 4 * len(rest)) & ~7
            if rest:
                cpu.mem_write(top, struct.pack(f'<{len(rest)}I', *(item & 0xffffffff for item in rest)))
            cpu.reg_write(UC_ARM_REG_SP, top)
            cpu.reg_write(UC_ARM_REG_R4, function)
            cpu.reg_write(UC_ARM_REG_PC, self.stub | 1)
        self.runtime.thread.yielded = True
        cpu.emu_stop()
