.text
.arm
.globl _start
_start:
    ldr     r0, [sp]
    add     r1, sp, #4
    bl      _network_test
    mov     r12, #1
    svc     #0x80
    udf     #0

.globl _net_call
_net_call:
    push    {r4-r6, lr}
    mov     r12, r0
    ldmia   r1, {r0-r6}
    svc     #0x80
    rsbcs   r0, r0, #0
    pop     {r4-r6, pc}
