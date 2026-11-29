"""Two interpreter cores on one guest memory.

Usage: check_second_core.py

Needs the interpreter (PYTHONPATH=cpu/python).
"""
import struct
import threading

from unicorn import UC_ARCH_ARM, UC_HOOK_INTR, UC_MODE_ARM, UC_PROT_ALL, Uc
from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1

CODE, DATA, SCRATCH = 0x10000, 0x20000, 0x30000
ROUNDS = 1_500_000
# loop: ldrex r2, [r0]; adds r2, #1; strex r3, r2, [r0]; cmp r3, #0; bne loop; subs r1, #1; bne loop; svc 0x80
COUNTER_LOOP = struct.pack('<10H', 0xe850, 0x2f00, 0x3201, 0xe840, 0x2300, 0x2b00, 0xd1f8, 0x3901, 0xd1f6, 0xdf80)
SUPERVISOR_CALL = CODE + 18


def main():
    first = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    if not hasattr(first, 'second_core'):
        raise SystemExit('run this check on the interpreter: PYTHONPATH=cpu/python')
    first.mem_map(CODE, 0x1000, UC_PROT_ALL)
    first.mem_map(DATA, 0x1000, UC_PROT_ALL)
    first.mem_write(CODE, COUNTER_LOOP)
    first.hook_add(UC_HOOK_INTR, lambda cpu, number, user: cpu.emu_stop())
    first.reg_write(UC_ARM_REG_R0, DATA)
    first.reg_write(UC_ARM_REG_R1, ROUNDS)
    first.reg_write(UC_ARM_REG_CPSR, 0x30)
    second = first.second_core()
    context = first.context_save()  # the same registers: both count on one word
    context.reg_write(UC_ARM_REG_PC, CODE | 1)
    second.context_restore(context)
    reasons = []
    worker = threading.Thread(target=lambda: reasons.append(second.run()))
    worker.start()
    first.emu_start(CODE | 1, 0)
    # The memory map changes while the second core may still be counting.
    changes = 0
    while worker.is_alive() or changes < 200:
        first.mem_map(SCRATCH, 0x1000, UC_PROT_ALL)
        first.mem_unmap(SCRATCH, 0x1000)
        changes += 1
    worker.join()
    count, = struct.unpack('<I', first.mem_read(DATA, 4))
    # Holding the second core for the map changes must not end its run.
    assert reasons == [1], f'the second core stopped for reason {reasons}, not on its supervisor call'
    assert count == 2 * ROUNDS, f'two cores counted {count} instead of {2 * ROUNDS}: an exclusive store was lost'
    assert second.reg_read(UC_ARM_REG_PC) == SUPERVISOR_CALL, 'the second core did not leave the PC on the call'
    assert first.reg_read(UC_ARM_REG_PC) == SUPERVISOR_CALL + 2, 'the first core did not step over the call'
    print(f'PASS: two cores made {count} exclusive updates of one word without losing any, '
          f'through {changes} changes of the memory map')

    # A stop request ends the second core's run, also when it comes before the run starts.
    first.reg_write(UC_ARM_REG_R1, 0)  # 2^32 rounds: effectively endless
    context = first.context_save()
    context.reg_write(UC_ARM_REG_PC, CODE | 1)
    second.context_restore(context)
    second.stop()
    assert second.run() == second.STOPPED_ON_REQUEST, 'an early stop request was lost'
    worker = threading.Thread(target=lambda: reasons.append(second.run()))
    worker.start()
    second.stop()
    worker.join(10)
    assert not worker.is_alive() and reasons[-1] == second.STOPPED_ON_REQUEST, 'the second core did not stop on request'
    print('PASS: the second core stops on request')


if __name__ == '__main__':
    main()
