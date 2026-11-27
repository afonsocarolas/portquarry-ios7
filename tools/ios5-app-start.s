// Legacy dyld enters LC_UNIXTHREAD with argc, argv, envp and apple on the stack.
.syntax unified
.text
.arm
.p2align 2
.globl _start
_start:
    ldr r0, [sp]
    add r1, sp, #4
    add r2, r1, r0, lsl #2
    add r2, r2, #4
    bic sp, sp, #7
    mov r3, r2
1:
    ldr r4, [r3], #4
    cmp r4, #0
    bne 1b
    bl _main
    bl _exit
