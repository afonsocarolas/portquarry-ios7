// Check that ARM work items execute and return before the submitting thread resumes.
.text
.arm
.globl _start
_start:
    ldr     r0, =worker
    mov     r1, r0
    mov     r2, #4096
    mov     r3, #0
    mov     r4, #0
    mov     r5, #0
    mov     r6, #0
    movw    r12, #366             // bsdthread_register
    svc     #0x80
    bcs     fail

    mov     r0, #0x10             // WQOPS_QUEUE_NEWSPISUPP, before workq_open
    mov     r1, #0
    mov     r2, #0
    mov     r3, #0
    movw    r12, #368
    svc     #0x80
    bcs     fail

    movw    r12, #367             // workq_open
    svc     #0x80
    bcs     fail

    ldr     r8, =work_item
    mov     r9, #1
submit:
    mov     r0, #1                // WQOPS_QUEUE_ADD
    mov     r1, r8
    mov     r2, #0
    mov     r3, #0x10000          // high-priority queue, allow overcommit
    movw    r12, #368             // workq_kernreturn
    svc     #0x80
    bcs     fail
    ldr     r0, [r8]
    cmp     r0, r9
    bne     fail
    add     r9, r9, #1
    cmp     r9, #3
    bne     submit

    mov     r0, #0x20             // WQOPS_QUEUE_REQTHREADS
    mov     r1, #0
    mov     r2, #1
    ldr     r3, =0x10002          // low-priority queue, allow overcommit
    movw    r12, #368
    svc     #0x80
    bcs     fail
    ldr     r10, =new_worker_ran
    ldr     r0, [r10]
    cmp     r0, #1
    bne     fail

    mov     r0, #1
    adr     r1, success
    adr     r2, success_end
    sub     r2, r2, r1
    mov     r12, #4
    svc     #0x80
    bcs     fail
    mov     r0, #0
    b       finish

worker:
    tst     r4, #0x40000          // WQ_FLAG_THREAD_NEWSPI
    bne     new_worker
    ldr     r5, [r3]
    cmp     r5, r4                // first dispatch = 0, reused worker = 1
    bne     fail
    add     r5, r5, #1
    str     r5, [r3]
    b       worker_return

new_worker:
    cmp     r3, #0
    bne     fail
    ldr     r5, =0x70002          // NEWSPI, REUSE, OVERCOMMIT, low priority
    cmp     r4, r5
    bne     fail
    ldr     r5, =new_worker_ran
    mov     r6, #1
    str     r6, [r5]

worker_return:
    mov     r0, #4                // WQOPS_THREAD_RETURN
    movw    r12, #368
    svc     #0x80
    udf     #0

fail:
    mov     r0, #1
finish:
    mov     r12, #1
    svc     #0x80
    udf     #0

success:
    .ascii  "PASS: iOS work queues dispatched and reused ARM workers with both SPIs\n"
success_end:

.data
.p2align 2
work_item:
    .long 0
new_worker_ran:
    .long 0
