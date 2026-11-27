.text
.arm
.globl _guest_call
.globl _guest_wide_call
_guest_call:
_guest_wide_call:
    push    {r4-r6, lr}
    mov     r12, r0
    ldmia   r1, {r0-r6}
    svc     #0x80
    b       finish_call

.globl _guest_long_call
_guest_long_call:
    push    {r4-r6, lr}
    sub     sp, sp, #48
    mov     r12, r0
    add     r2, r1, #28
    ldmia   r2, {r3-r6}
    add     r2, sp, #28
    stmia   r2, {r3-r6}         // Extra Darwin syscall operands in the caller's spill area.
    ldmia   r1, {r0-r6}
    svc     #0x80
    add     sp, sp, #48
finish_call:
    mrs     r3, cpsr
    tst     r12, #0x80000000     // Mach returns its own status in r0.
    bne     return_call
    tst     r3, #0x20000000      // BSD reports failure via carry.
    mvnne   r0, #0
return_call:
    pop     {r4-r6, pc}

.globl _thread_entry
_thread_entry:
    push    {r4, r5}             // The Darwin entry ABI puts arguments five and six in registers.
    bl      _thread_start
    udf     #0
