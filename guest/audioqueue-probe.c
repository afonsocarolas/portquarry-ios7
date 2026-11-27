// A real ARM caller checks CoreAudio playback and native CFRunLoop refills.
typedef unsigned u32;
typedef void *Queue;

struct format {
    double sample_rate;
    u32 kind, flags, bytes_per_packet, frames_per_packet, bytes_per_frame, channels, bits, reserved;
};

struct buffer {
    u32 capacity;
    short *samples;
    u32 size;
};

typedef void (*buffer_callback)(void *, Queue, struct buffer *);
typedef void (*property_callback)(void *, Queue, u32);

extern void *CFRunLoopGetCurrent(void);
extern int CFRunLoopRunInMode(const void *, double, unsigned char);
extern const void *kCFRunLoopDefaultMode;
extern int AudioQueueNewOutput(const struct format *, buffer_callback, void *, void *, const void *, u32, Queue *);
extern int AudioQueueAllocateBuffer(Queue, u32, struct buffer **);
extern int AudioQueueEnqueueBuffer(Queue, struct buffer *, u32, const void *);
extern int AudioQueueFreeBuffer(Queue, struct buffer *);
extern int AudioQueueStart(Queue, const void *);
extern int AudioQueueStop(Queue, unsigned char);
extern int AudioQueueDispose(Queue, unsigned char);
extern int AudioQueueSetParameter(Queue, u32, float);
extern int AudioQueueGetCurrentTime(Queue, void *, void *, unsigned char *);
extern int AudioQueueGetProperty(Queue, u32, void *, u32 *);
extern int AudioQueueAddPropertyListener(Queue, u32, property_callback, void *);
extern int AudioQueueRemovePropertyListener(Queue, u32, property_callback, void *);
extern void guest_write(int, const void *, unsigned);
extern void guest_exit(int) __attribute__((noreturn));

enum { FRAMES = 8820, RUNNING = 0x6171726e };
static volatile unsigned refills;
static volatile unsigned did_run;
static volatile int callback_error;
static u32 owner;

static u32 thread_id(void) {
    register u32 r0 __asm__("r0");
    register int r12 __asm__("r12") = 372;
    __asm__ volatile("svc #0x80" : "=r"(r0) : "r"(r12) : "r1", "cc", "memory");
    return r0;
}

static void refill(void *user, Queue queue, struct buffer *buffer) {
    if (thread_id() != owner || user != &owner)
        callback_error = 1;
    refills++;
    if (refills < 4 && AudioQueueEnqueueBuffer(queue, buffer, 0, 0))
        callback_error = 2;
}

static void observed_running(void *user, Queue queue, u32 property) {
    u32 value = 0, size = sizeof value;
    if (thread_id() != owner || user != &owner || property != RUNNING
            || AudioQueueGetProperty(queue, property, &value, &size))
        callback_error = 3;
    if (value == 1)
        did_run = 1;
}

void start(void) {
    static const struct format pcm = {44100., 0x6c70636d, 12, 2, 1, 2, 1, 16, 0};
    Queue queue = 0;
    struct buffer *buffer = 0;
    struct format invalid = pcm;
    invalid.bytes_per_frame = ~0U;
    owner = thread_id();
    void *runloop = CFRunLoopGetCurrent();
    if (!AudioQueueNewOutput(&invalid, refill, &owner, runloop, kCFRunLoopDefaultMode, 0, &queue) || queue)
        guest_exit(5);
    if (!AudioQueueNewOutput(&pcm, refill, &owner, runloop, kCFRunLoopDefaultMode, 0, (Queue *)&pcm))
        guest_exit(6);
    if (!AudioQueueNewOutput(&pcm, refill, &owner, (void *)0x1000, kCFRunLoopDefaultMode, 0, &queue) || queue)
        guest_exit(8);
    if (AudioQueueNewOutput(&pcm, refill, &owner, runloop, kCFRunLoopDefaultMode, 0, &queue)
            || !queue || AudioQueueAllocateBuffer(queue, FRAMES * 2, &buffer) || !buffer
            || AudioQueueSetParameter(queue, 1, 0.35f))
        guest_exit(1);
    for (int i = 0; i < FRAMES; i++) {
        int step = i % 100;
        buffer->samples[i] = (step < 50 ? step : 100 - step) * 24 - 600;
    }
    buffer->size = FRAMES * 2;
    if (AudioQueueAddPropertyListener(queue, RUNNING, observed_running, &owner)
            || AudioQueueEnqueueBuffer(queue, buffer, 0, 0) || AudioQueueStart(queue, 0))
        guest_exit(2);
    if (!AudioQueueEnqueueBuffer(queue, buffer, 0, 0) || !AudioQueueFreeBuffer(queue, buffer))
        guest_exit(7);

    union { double sample_time; unsigned char storage[64]; } timestamp;
    double first = 0, latest = 0;
    for (unsigned step = 0; step < 40 && (!did_run || refills < 3 || latest - first < 1500); step++) {
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.05, 0);
        if (!AudioQueueGetCurrentTime(queue, 0, &timestamp, 0) && timestamp.sample_time > 0) {
            latest = timestamp.sample_time;
            if (!first)
                first = latest;
        }
    }
    if (callback_error || !did_run || refills < 3 || !first || latest - first < 1500)
        guest_exit(3);
    if (AudioQueueStop(queue, 1) || AudioQueueRemovePropertyListener(queue, RUNNING, observed_running, &owner)
            || AudioQueueEnqueueBuffer(queue, buffer, 0, 0) || AudioQueueStart(queue, 0)
            || AudioQueueStop(queue, 1) || AudioQueueFreeBuffer(queue, buffer) || AudioQueueDispose(queue, 1))
        guest_exit(4);
    static const char result[] = "PASS: iOS 6 AudioQueue refilled on its original CF run loop and native playback advanced\n";
    guest_write(1, result, sizeof result - 1);
    guest_exit(0);
}
