// Freestanding ARMv7 tests for the original Darwin syscall ABI.
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;

extern int guest_call(int trap, const u32 args[7]);
extern u64 guest_wide_call(int trap, const u32 args[7]);
extern int guest_long_call(int trap, const u32 args[11]);
extern void guest_write(int, const void *, unsigned);
extern void guest_exit(int) __attribute__((noreturn));
extern void thread_entry(void);

#define CALL(trap, ...) guest_call((trap), (const u32[7]){__VA_ARGS__})
#define LONG_CALL(trap, ...) guest_long_call((trap), (const u32[11]){__VA_ARGS__})
#define ADDR(value) ((u32)(value))

enum { USER_FILTER = -10, SIGNAL_FILTER = -6, ADD_CLEAR = 0x21, TRIGGER = 0x01000000 };
enum { DARWIN_THREAD_PRIORITY = 3, DARWIN_BACKGROUND = 0x1000 };

struct event32 {
    u32 ident;
    short filter;
    u16 flags;
    u32 fflags;
    int data;
    u32 udata;
};

struct event64 {
    u64 ident;
    short filter;
    u16 flags;
    u32 fflags;
    long long data;
    u64 udata;
    u64 ext[2];
};

static struct event32 change32 = {13, USER_FILTER, ADD_CLEAR, 0, 0, 0x12345678};
static struct event32 result32;
static struct event64 change64 = {0x100000013ULL, USER_FILTER, ADD_CLEAR, 0, 0,
                                  0x1234567890ULL, {0, 0}};
static struct event64 result64;
static const int immediate[2] = {0, 0};
static const int half_second[2] = {0, 500000000};

static void expect(int truth, int code) {
    if (!truth)
        guest_exit(code);
}

static void guarded_file_roundtrip(void) {
    static const char path[] = "/dev/null";
    static const u64 guard = 0x1122334455667788ULL;
    static const u64 other_guard = 0x9922334455667788ULL;
    const u32 cloexec = 0x01000000;
    expect(CALL(441, ADDR(path), ADDR(&guard), 0xf, 0, 0) == -1, 140);
    int fd = CALL(441, ADDR(path), ADDR(&guard), 0xf, cloexec, 0);
    expect(fd >= 3 && CALL(92, fd, 1, 0) == 1, 141);
    expect(CALL(41, fd) == -1 && CALL(90, 1, fd) == -1 && CALL(92, fd, 2, 0) == -1, 142);
    expect(CALL(6, fd) == -1 && CALL(442, fd, ADDR(&other_guard)) == -1, 143);
    expect(CALL(442, fd, ADDR(&guard)) == 0, 144);
    expect(CALL(5, ADDR(path), 0, 0) == fd && CALL(6, fd) == 0, 145);
}

static void process_dirty_roundtrip(void) {
    int pid = CALL(20, 0);
    expect(CALL(336, 8, pid, 3, 0, 0, 0, 0) == 0, 153);
    expect(CALL(336, 8, pid, 2, 1, 0, 0, 0) == -1, 154);
    expect(CALL(336, 8, pid, 1, 2, 0, 0, 0) == -1, 155);
    expect(CALL(336, 8, pid, 1, 3, 0, 0, 0) == 0, 156);
    expect(CALL(336, 8, pid, 2, 1, 0, 0, 0) == 0, 157);
    expect(CALL(336, 8, pid, 2, 1, 0, 0, 0) == -1, 158);
    expect(CALL(336, 8, pid, 3, 0, 0, 0, 0) == 7, 159);
    expect(CALL(336, 8, pid, 2, 0, 0, 0, 0) == 0, 160);
    expect(CALL(336, 8, pid, 3, 0, 0, 0, 0) == 3, 161);
}

static void event_roundtrip(void) {
    int a = CALL(362, 0);
    int b = CALL(362, 0);
    expect(a >= 3 && b >= 3 && a != b, 10);
    expect(CALL(363, a, ADDR(&change32), 1, 0, 0, 0) == 0, 11);
    expect(CALL(369, b, ADDR(&change64), 1, 0, 0, 0, 0) == 0, 12);
    expect(CALL(369, a, 0, 0, 0, 0, 0, 0) == -1, 13);

    change32.flags = change64.flags = 0;
    change32.fflags = change64.fflags = TRIGGER;
    expect(CALL(363, a, ADDR(&change32), 1, ADDR(&result32), 1, ADDR(immediate)) == 1, 14);
    expect(CALL(369, b, ADDR(&change64), 1, ADDR(&result64), 1, 0, ADDR(immediate)) == 1, 15);
    expect(result32.ident == change32.ident && result32.filter == USER_FILTER
           && result32.udata == change32.udata, 16);
    expect(result64.ident == change64.ident && result64.filter == USER_FILTER
           && result64.udata == change64.udata && !result64.ext[0] && !result64.ext[1], 17);
    expect(CALL(363, a, 0, 0, ADDR(&result32), 1, ADDR(immediate)) == 0, 18);
    expect(CALL(6, a) == 0 && CALL(6, b) == 0, 19);
}

static void signal_roundtrip(void) {
    const int terminate = 15;
    u32 pid = CALL(20, 0);
    const u32 ignore[4] = {1, 0, 0, 0};
    const u32 defaults[4] = {0};
    expect(CALL(37, pid, 0) == 0 && CALL(37, pid, 32) == -1
           && CALL(37, pid + 1, terminate) == -1 && CALL(37, pid, terminate) == -1, 178);
    expect(CALL(46, terminate, ADDR(ignore), 0) == 0, 179);
    int a = CALL(362, 0), b = CALL(362, 0), alias = CALL(41, a);
    expect(a >= 3 && b >= 3 && alias >= 3, 180);
    struct event32 note32 = {15, SIGNAL_FILTER, 0x45, 0, 0, 0x321};
    struct event64 note64 = {15, SIGNAL_FILTER, 0x11, 0, 0, 0x1234567890ULL, {0, 0}};
    expect(CALL(363, a, ADDR(&note32), 1, ADDR(&result32), 1, ADDR(immediate)) == 1
           && result32.flags == 0x4000 && result32.data == 0, 181);
    expect(CALL(369, b, ADDR(&note64), 1, 0, 0, 0, 0) == 0, 182);
    expect(CALL(363, a, 0, 0, ADDR(&result32), 1, ADDR(immediate)) == 0, 183);
    expect(CALL(37, pid, terminate) == 0 && CALL(37, pid, terminate) == 0, 184);
    expect(CALL(363, alias, 0, 0, ADDR(&result32), 1, ADDR(immediate)) == 1
           && result32.filter == SIGNAL_FILTER && result32.ident == 15 && result32.flags == 0x65
           && result32.data == 2 && result32.fflags == 0 && result32.udata == 0x321, 185);
    expect(CALL(369, b, 0, 0, ADDR(&result64), 1, 0, ADDR(immediate)) == 1
           && result64.filter == SIGNAL_FILTER && result64.ident == 15 && result64.flags == 0x31
           && result64.data == 2 && result64.udata == 0x1234567890ULL, 186);
    expect(CALL(363, a, 0, 0, ADDR(&result32), 1, ADDR(immediate)) == 0, 187);

    note32.flags = 0x8;  // EV_DISABLE
    expect(CALL(363, a, ADDR(&note32), 1, 0, 0, 0) == 0 && CALL(37, pid, terminate) == 0, 188);
    expect(CALL(363, a, 0, 0, ADDR(&result32), 1, ADDR(immediate)) == 0
           && CALL(369, b, 0, 0, ADDR(&result64), 1, 0, ADDR(immediate)) == 0, 189);
    note32.flags = 0x4;  // EV_ENABLE
    note32.udata = 0x654;
    expect(CALL(363, a, ADDR(&note32), 1, ADDR(&result32), 1, ADDR(immediate)) == 1
           && result32.data == 1 && result32.udata == 0x654, 190);
    expect(CALL(46, terminate, ADDR(defaults), 0) == 0
           && CALL(6, alias) == 0 && CALL(6, a) == 0 && CALL(6, b) == 0, 191);
}

static void vm_and_timer_roundtrip(void) {
    int fd = CALL(362, 0);
    expect(fd >= 3, 30);
    static const struct event32 vm = {0, -12, 0x0041, 0x80000000, 0, 0x45};
    expect(CALL(363, fd, ADDR(&vm), 1, ADDR(&result32), 1, ADDR(immediate)) == 1, 31);
    expect(result32.filter == -12 && result32.flags == 0x4000 && result32.data == 0, 32);
    expect(CALL(363, fd, 0, 0, ADDR(&result32), 1, ADDR(immediate)) == 0, 33);
    expect(CALL(197, 0, 0x30000000, 3, 0x1002, 0, 0, 0) == -1, 34);
    expect(CALL(363, fd, 0, 0, ADDR(&result32), 1, ADDR(immediate)) == 1, 35);
    expect(result32.filter == -12 && result32.fflags == 0x80000000 && result32.udata == 0x45, 36);

    static const struct event32 timer = {43, -7, 0x0011, 0, 15, 0x87};
    expect(CALL(363, fd, ADDR(&timer), 1, ADDR(&result32), 1, ADDR(half_second)) == 1, 37);
    // kqueue reports elapsed timer periods before it delivers and removes the one-shot note.
    expect(result32.ident == 43 && result32.filter == -7 && result32.udata == 0x87
           && result32.data >= 1 && CALL(363, fd, 0, 0, ADDR(&result32), 1, ADDR(immediate)) == 0, 38);
    expect(CALL(6, fd) == 0, 39);
}

static u32 request[32];

static void mach_timer_roundtrip(void) {
    int port = CALL(-91, 0);
    expect(port > 0, 72);
    u64 expires = guest_wide_call(-3, (const u32[7]){0}) + 1000000000ULL;
    u64 cancelled;
    expect(CALL(-93, port, (u32)expires, (u32)(expires >> 32)) == 0, 73);
    expect(CALL(-94, port, ADDR(&cancelled)) == 0 && cancelled == expires, 74);
    expect(CALL(-31, ADDR(request), 0x102, 0, sizeof request, port, 0, 0) == 0x10004003, 75);
    expires = guest_wide_call(-3, (const u32[7]){0}) + 10000000ULL;
    expect(CALL(-93, port, (u32)expires, (u32)(expires >> 32)) == 0, 76);
    expect(CALL(-31, ADDR(request), 0x7000102, 0, sizeof request, port, 250, 0) == 0, 77);
    expect(request[1] == 48 && request[3] == (u32)port && request[5] == 0 && request[13] == 68, 78);
    // Expire twice while the timer port's preallocated message is still queued.
    for (int attempt = 0; attempt < 2; attempt++) {
        expect(CALL(-93, port, 1, 0) == 0, 172);
        expect(CALL(-61, 0, 0, 0) == 0, 173);
    }
    expect(CALL(-31, ADDR(request), 0x102, 0, sizeof request, port, 0, 0) == 0, 174);
    expect(CALL(-31, ADDR(request), 0x102, 0, sizeof request, port, 0, 0) == 0x10004003, 175);
    expect(CALL(-93, port, 1, 0) == 0 && CALL(-61, 0, 0, 0) == 0, 176);
    expect(CALL(-31, ADDR(request), 0x102, 0, sizeof request, port, 0, 0) == 0, 177);
    expect(CALL(-92, port) == 0, 79);
}

static void allocate_roundtrip(void) {
    u32 address = 0;
    u32 task = CALL(-28, 0);
    expect(CALL(-11, task, ADDR(&address), 4096, 1) == 0 && address, 96);
    volatile u32 *page = (u32 *)address;
    expect(!page[0] && !page[1023], 97);
    page[1023] = 0xcafe;
    u32 target;
    expect(CALL(-11, task, ADDR(&target), 4096, 1) == 0, 118);
    u32 message[16] = {0x1513, 44, task, CALL(-26, 0), 0, 3808, 0, 1, address, 4096, target};
    expect(CALL(-31, ADDR(message), 3, 44, sizeof message, message[3], 0, 0) == 0
           && message[5] == 3908 && !message[8] && ((u32 *)target)[1023] == 0xcafe, 119);
    expect(CALL(-15, task, address, 4096, 1, 1) == 0 && CALL(-15, task, address, 4096, 0, 3) == 2, 120);
    expect(page[1023] == 0xcafe && CALL(-13, task, address, 4096) == 0 && CALL(-13, task, target, 4096) == 0, 98);
}

static void shared_memory_roundtrip(void) {
    static const char name[] = "portquarry-probe";
    int writer = CALL(266, ADDR(name), 0xa02, 0600);
    expect(writer >= 3 && CALL(201, writer, 4096, 0) == 0, 99);
    volatile u32 *first = (u32 *)CALL(197, 0, 4096, 3, 1, writer, 0, 0);
    expect(ADDR(first) != (u32)-1, 100);
    int reader = CALL(266, ADDR(name), 0, 0);
    expect(reader >= 3 && CALL(197, 0, 4096, 3, 1, reader, 0, 0) == -1, 101);
    volatile const u32 *second = (const u32 *)CALL(197, 0, 4096, 1, 1, reader, 0, 0);
    expect(ADDR(second) != (u32)-1 && second != first && !second[0], 102);
    expect(CALL(131, writer, 2) == 0 && CALL(131, reader, 5) == -1, 106);
    expect(CALL(131, writer, 8) == 0 && CALL(131, reader, 5) == 0, 107);
    first[2] = 0x9865;
    expect(second[2] == 0x9865, 103);
    expect(CALL(267, ADDR(name)) == 0 && CALL(266, ADDR(name), 0, 0) == -1, 104);
    first[2] = 0x1234;
    expect(second[2] == 0x1234 && CALL(6, reader) == 0 && CALL(6, writer) == 0, 105);
}

static volatile u32 *map_mach_entry(u32 task, u32 reply, u32 entry) {
    u32 message[32] = {0x80001513, 100, task, reply, 0, 4811,
                       1, entry, 0, 0x00130000, 0, 1,
                       0, 0, 4096, 0, 4095, 0, 1, 0, 0, 0, 3, 3, 2};
    expect(CALL(-31, ADDR(message), 3, 100, sizeof message, reply, 0, 0) == 0
           && message[1] == 44 && message[5] == 4911 && !message[8] && message[9] && !message[10], 132);
    return (volatile u32 *)message[9];
}

static void mach_memory_roundtrip(void) {
    u32 task = CALL(-28, 0), reply = CALL(-26, 0);
    u32 create[32] = {0x80001513, 68, task, reply, 0, 3825,
                      1, 0, 0, 0x00130000, 0, 1, 4096, 0, 0, 0, 0x60003};
    expect(CALL(-31, ADDR(create), 3, 68, sizeof create, reply, 0, 0) == 0
           && create[1] == 56 && create[5] == 3925 && create[6] == 1 && create[7]
           && create[12] == 4096 && !create[13], 131);

    u32 entry = create[7];
    volatile u32 *first = map_mach_entry(task, reply, entry);
    volatile u32 *second = map_mach_entry(task, reply, entry);
    expect(first != second && !first[0] && !second[0], 133);
    first[0] = 0x44332211;
    expect(second[0] == 0x44332211, 134);
    expect(CALL(-18, task, entry) == 0, 135);
    second[1] = 0x77665544;
    expect(first[1] == 0x77665544, 136);

    u32 read[32] = {0x1513, 40, task, reply, 0, 3805, 0, 1, ADDR(first) + 1, 3};
    expect(CALL(-31, ADDR(read), 3, 40, sizeof read, reply, 0, 0) == 0
           && read[1] == 52 && read[5] == 3905 && read[6] == 1 && read[7] != ADDR(first) + 1 && read[8] == 3
           && read[12] == 3, 137);
    volatile unsigned char *copy = (volatile unsigned char *)read[7];
    expect(copy[0] == 0x22 && copy[1] == 0x33 && copy[2] == 0x44, 138);
    expect(CALL(-13, task, read[7], 3) == 0 && CALL(-13, task, ADDR(first), 4096) == 0
           && CALL(-13, task, ADDR(second), 4096) == 0, 139);
}

static void local_mach_roundtrip(void) {
    u32 task = CALL(-28, 0);
    u32 service = CALL(-26, 0);
    u32 reply = CALL(-26, 0);
    expect(CALL(-21, task, service, service, 20) == 0, 108);
    request[0] = 0x1513;
    request[1] = 24;
    request[2] = service;
    request[3] = reply;
    request[4] = 0;
    request[5] = 801;
    expect(CALL(-31, ADDR(request), 1, 24, 0, 0, 0, 0) == 0, 109);
    expect(CALL(-31, ADDR(request), 0x102, 0, sizeof request, service, 0, 0) == 0, 110);
    u32 alias = request[2];
    expect(alias && alias != reply && request[0] == 0x1112 && request[3] == service, 111);
    u32 source;
    expect(CALL(-11, task, ADDR(&source), 4096, 1) == 0, 115);
    *(u32 *)source = 0x0ddcafe;
    request[0] = 0x80001112; // Complex, send-once destination, null MOVE_SEND reply.
    request[1] = 40;
    request[3] = 0;
    request[5] = 901;
    request[6] = 1;
    request[7] = source;
    request[8] = 4;
    request[9] = 0x01000101;
    expect(CALL(-31, ADDR(request), 1, 40, 0, 0, 0, 0) == 0, 112);
    expect(CALL(-31, ADDR(request), 1, 40, 0, 0, 0, 0) == 0x10000003, 113);
    expect(CALL(-31, ADDR(request), 0x102, 0, sizeof request, reply, 0, 0) == 0
           && request[0] == 0x80001211 && request[2] == 0 && request[3] == reply && request[5] == 901, 114);
    expect(request[6] == 1 && request[7] != source && request[8] == 4
           && *(u32 *)request[7] == 0x0ddcafe, 116);
    expect(CALL(-13, task, request[7], 4) == 0, 117);
}

static void iokit_iterator_roundtrip(void) {
    static const char matching[] = "<dict><key>IOProviderClass</key><string>IOAudio2Transformer</string></dict>";
    const u32 size = (40 + sizeof matching + 3) & ~3;
    const u32 reply = CALL(-26, 0);
    u32 message[32] = {0x1513, size, 0x11f, reply, 0, 2804, 0, 1, 1, sizeof matching};
    char *property = (char *)&message[10];
    for (unsigned i = 0; i < sizeof matching; ++i)
        property[i] = matching[i];
    expect(CALL(-31, ADDR(message), 3, size, sizeof message, reply, 0, 0) == 0, 167);
    expect(message[5] == 2904 && message[6] == 1 && message[7] && message[0] >> 31, 168);
    u32 iterator = message[7];
    for (int command = 2802; command <= 2803; ++command) {
        message[0] = 0x1513;
        message[1] = 24;
        message[2] = iterator;
        message[3] = reply;
        message[4] = 0;
        message[5] = command;
        expect(CALL(-31, ADDR(message), 3, 24, sizeof message, reply, 0, 0) == 0, 169);
        expect(message[5] == command + 100 && message[8] == (command == 2802 ? 0xe00002c0 : 0), 170);
    }
    expect(CALL(-18, CALL(-28, 0), iterator) == 0, 171);
}

static u32 create_semaphore(u32 initial) {
    u32 reply = CALL(-26, 0);
    request[0] = 0x1513;         // Copy send right and make a send-once reply right.
    request[1] = 40;
    request[2] = CALL(-28, 0);
    request[3] = reply;
    request[4] = 0;
    request[5] = 3418;           // task subsystem semaphore_create.
    request[6] = 0;
    request[7] = 1;              // NDR for little-endian integers.
    request[8] = 0;              // SYNC_POLICY_FIFO.
    request[9] = initial;
    expect(CALL(-31, ADDR(request), 3, 40, sizeof request, reply, 0, 0) == 0, 20);
    expect(request[5] == 3518 && request[6] == 1 && request[7] != 0, 21);
    return request[7];
}

static volatile u32 stage;
static u32 main_port, unlock, deliver, done, receiver;
static u32 mutex, condition, rwlock;
static int handshake_queue;
static const struct event32 handshake = {95, USER_FILTER, ADD_CLEAR, 0, 0, 0x66};
static const struct event32 handshake_trigger = {95, USER_FILTER, 0, TRIGGER, 0, 0x66};

static void child(u32 argument) {
    expect(argument == 0x7788 && CALL(372, 0) == 2, 22);
    expect(CALL(100, DARWIN_THREAD_PRIORITY, 0) == 0
           && CALL(96, DARWIN_THREAD_PRIORITY, 0, DARWIN_BACKGROUND) == 0
           && CALL(100, DARWIN_THREAD_PRIORITY, 0) == 1, 192);
    stage = 1;
    expect(CALL(-36, unlock) == 0, 23);
    stage = 2;
    expect(CALL(363, handshake_queue, ADDR(&handshake_trigger), 1, 0, 0, 0) == 0, 40);
    expect(CALL(301, ADDR(&mutex), 0x203, 0, main_port, 0, 0) == 0x203, 45);
    stage = 3;
    expect(CALL(304, ADDR(&condition), 0x100, 1, 0, 0, 0, 0) == 0x101, 46);
    expect(CALL(-38, deliver, 4, 0) == 0, 55);
    u32 message[7] = {19, sizeof message, receiver, 0, 0, 4242, 0x1234};
    expect(CALL(-31, ADDR(message), 1, sizeof message, 0, 0, 0, 0) == 0, 56);
    expect(CALL(-36, unlock) == 0, 60);
    message[0] = 0x80000013;
    message[5] = 4243;
    message[6] = 0;
    expect(CALL(-31, ADDR(message), 1, sizeof message, 0, 0, 0, 0) == 0, 61);
    expect(CALL(307, ADDR(&rwlock), 0x285, 0, 0x200, 0) == 0x103, 85);
}

void thread_start(u32 self, u32 port, void (*routine)(u32), u32 argument, u32 stack, u32 flags) {
    expect(self && port != main_port && (u32)CALL(-27, 0) == port && stack == 0x12000 && !flags, 24);
    routine(argument);
    CALL(361, 0, 0, port, done);
    guest_exit(25);
}

static void semaphore_roundtrip(void) {
    main_port = CALL(-27, 0);
    unlock = create_semaphore(0);
    deliver = create_semaphore(0);
    done = create_semaphore(0);
    expect(CALL(-38, done, 0, 0) == 49, 162);
    expect(CALL(-38, done, 0, 2000000) == 49, 163);
    expect(CALL(-38, done, 0, 1000000000) == 18, 164);
    expect(CALL(-33, done) == 0 && CALL(-38, done, 0, 0) == 0, 165);
    expect(CALL(-38, 0, 0, 0) == 15 && CALL(-38, CALL(-28, 0), 0, 0) == 4, 166);
    receiver = CALL(-26, 0);
    expect(receiver && receiver != (u32)CALL(-26, 0), 50);
    expect(CALL(-21, CALL(-28, 0), receiver, receiver, 20) == 0, 51);
    u32 attributes[16] = {0x1513, 48, CALL(-28, 0), CALL(-26, 0), 0, 3218,
                          0, 1, receiver, 1, 1, 1};
    expect(CALL(-31, ADDR(attributes), 3, 48, sizeof attributes, attributes[3], 0, 0) == 0
           && attributes[5] == 3318 && attributes[8] == 0, 71);
    handshake_queue = CALL(362, 0);
    expect(handshake_queue >= 3 && CALL(363, handshake_queue, ADDR(&handshake), 1, 0, 0, 0) == 0, 41);
    expect(CALL(366, ADDR(thread_entry), 0, 4096, 0, 0, 0, 0) == 0, 26);
    expect(CALL(360, ADDR(child), 0x7788, 0x12000, 0, 0) > 0, 27);
    expect(stage == 1 && CALL(372, 0) == 1, 28);
    expect(CALL(100, DARWIN_THREAD_PRIORITY, 0) == 0
           && CALL(100, DARWIN_THREAD_PRIORITY, 1) == -1
           && CALL(96, DARWIN_THREAD_PRIORITY, 1, DARWIN_BACKGROUND) == -1, 193);
    expect(CALL(96, DARWIN_THREAD_PRIORITY, 0, DARWIN_BACKGROUND) == 0
           && CALL(100, DARWIN_THREAD_PRIORITY, 0) == 1
           && CALL(96, DARWIN_THREAD_PRIORITY, 0, 0) == 0
           && CALL(100, DARWIN_THREAD_PRIORITY, 0) == 0, 194);
    u32 thread_list[32] = {0x1513, 24, CALL(-28, 0), CALL(-26, 0), 0, 3402};
    expect(CALL(-31, ADDR(thread_list), 3, 24, sizeof thread_list, thread_list[3], 0, 0) == 0
           && thread_list[5] == 3502 && thread_list[6] == 1 && thread_list[8] == 2 && thread_list[12] == 2, 92);
    const u32 *ports = (const u32 *)thread_list[7];
    expect(ports[0] == main_port && ports[1] && ports[1] != ports[0], 93);
    static u32 state[40] = {0x1513, 40, 0, 0, 0, 3603, 0, 1, 1, 17};
    state[2] = ports[1];
    state[3] = CALL(-26, 0);
    expect(CALL(-31, ADDR(state), 3, 40, sizeof state, state[3], 0, 0) == 0
           && state[5] == 3703 && state[8] == 0 && state[9] == 17 && (state[26] & 0x3f) == 0x10, 95);
    expect(CALL(-13, CALL(-28, 0), thread_list[7], 8) == 0, 94);
    expect(CALL(-33, unlock) == 0, 29);
    expect(CALL(363, handshake_queue, 0, 0, ADDR(&result32), 1, ADDR(half_second)) == 1, 42);
    expect(result32.ident == 95 && result32.udata == 0x66 && stage == 2, 43);
    expect(LONG_CALL(305, ADDR(&condition), 0x100, 1, 0, ADDR(&mutex), 0x203, 0x100,
                     0x1060, 0, 0, 0) == 0 && stage == 3, 47);
    expect(LONG_CALL(305, ADDR(&condition), 0x200, 1, 0, 0, 0, 0, 0, 0, 0, 2000000) == -1, 48);
    expect(CALL(-31, ADDR(request), 0x102, 0, sizeof request, receiver, 1, 0) == 0x10004003, 52);
    u32 port_set;
    expect(CALL(-16, CALL(-28, 0), 3, ADDR(&port_set)) == 0, 58);
    expect(CALL(-20, CALL(-28, 0), receiver, port_set) == 0, 59);
    u32 other_set;
    expect(CALL(-16, CALL(-28, 0), 3, ADDR(&other_set)) == 0, 80);
    expect(CALL(-22, CALL(-28, 0), receiver, other_set) == 0, 81);
    expect(CALL(-22, CALL(-28, 0), receiver, other_set) == 11, 82);
    expect(CALL(-33, deliver) == 0, 53);
    expect(CALL(-31, ADDR(request), 0x3000006, 0, sizeof request, port_set, 0, 0) == 0, 54);
    expect(request[1] == 28 && !request[2] && request[3] == receiver && request[5] == 4242
           && request[6] == 0x1234 && request[7] == 0 && request[8] == 52 && request[9] == 0, 57);
    const struct event32 subscribe = {port_set, -8, ADD_CLEAR, 0, 0, 0x123};
    expect(CALL(363, handshake_queue, ADDR(&subscribe), 1, 0, 0, 0) == 0, 62);
    expect(CALL(-33, unlock) == 0, 63);
    expect(CALL(363, handshake_queue, 0, 0, ADDR(&result32), 1, ADDR(half_second)) == 1, 64);
    expect(result32.ident == port_set && result32.filter == -8 && (u32)result32.data == receiver
           && result32.udata == 0x123, 65);
    expect(CALL(363, handshake_queue, 0, 0, ADDR(&result32), 1, ADDR(immediate)) == 0, 66);
    expect(CALL(-31, ADDR(request), 0x102, 0, sizeof request, receiver, 0, 0) == 0
           && request[0] >> 31 && request[5] == 4243 && !request[6], 67);

    int direct_queue = CALL(362, 0);
    expect(direct_queue >= 3, 123);
    u32 envelope[7] = {0x13, sizeof envelope, receiver, 0, 0, 4244, 0x5678};
    expect(CALL(-31, ADDR(envelope), 1, sizeof envelope, 0, 0, 0, 0) == 0, 124);
    struct event64 direct = {port_set, -8, ADD_CLEAR, 0x04000006, 0, 0x321, {ADDR(request), 16}};
    expect(CALL(369, direct_queue, ADDR(&direct), 1, ADDR(&result64), 1, 0, ADDR(immediate)) == 1, 125);
    expect(result64.fflags == 0x10004004 && result64.ext[1] == sizeof envelope, 126);
    direct.ext[1] = sizeof request;
    expect(CALL(369, direct_queue, ADDR(&direct), 1, ADDR(&result64), 1, 0, ADDR(immediate)) == 1, 127);
    expect(result64.ident == port_set && result64.filter == -8 && !result64.fflags && !result64.data
           && result64.udata == 0x321 && result64.ext[0] == ADDR(request)
           && result64.ext[1] == sizeof envelope && request[3] == receiver && request[5] == 4244
           && request[6] == 0x5678 && !request[7] && request[8] == 60, 128);
    expect(CALL(369, direct_queue, 0, 0, ADDR(&result64), 1, 0, ADDR(immediate)) == 0, 129);
    expect(CALL(6, direct_queue) == 0, 130);

    expect(CALL(-17, CALL(-28, 0), port_set) == 0, 68);
    expect(CALL(-31, ADDR(request), 0x102, 0, sizeof request, port_set, 0, 0) == 0x10004002, 69);
    expect(CALL(-23, CALL(-28, 0), receiver, other_set) == 0, 83);
    expect(CALL(-23, CALL(-28, 0), receiver, other_set) == 12, 84);
    expect(CALL(-17, CALL(-28, 0), receiver) == 0, 70);
    expect(CALL(308, ADDR(&rwlock), 0x285, 0x100, 0x200, 0) == 0x103, 86);
    expect(CALL(334, done, 0, 0, 0, 0, 0, 0) == 0 && CALL(6, handshake_queue) == 0, 44);
    expect(CALL(423, done, 0, 1, 1, 0, 0, 2000000) == -1, 91);
    expect(CALL(308, ADDR(&rwlock), 0x300, 0x200, 0x300, 0) == 0x300, 87);
    expect(CALL(306, ADDR(&rwlock), 0x300, 0x200, 0x300, 0) == 0x100, 88);
}

void start(void) {
    u32 timeval[2] = {0, 0};
    expect(CALL(116, ADDR(timeval), 0) > 1000000000 && !timeval[0] && !timeval[1], 96);
    expect(CALL(-61, 0, 1, 1) == 0, 89);
    expect(CALL(-61, 0, 2, 1) == 0, 90);
    expect(CALL(60, 010027) == 022, 146);
    expect(CALL(60, 022) == 027, 147);
    expect(CALL(0x80000000u, ADDR(start), 4, 0, 0) == 0, 148);
    u32 platform_uuid[4] = {0}, second_uuid[4] = {0};
    expect(CALL(142, ADDR(platform_uuid), ADDR(immediate)) == 0, 149);
    expect(CALL(142, ADDR(second_uuid), ADDR(immediate)) == 0, 150);
    expect(platform_uuid[0] && platform_uuid[0] == second_uuid[0]
           && platform_uuid[1] == second_uuid[1] && platform_uuid[2] == second_uuid[2]
           && platform_uuid[3] == second_uuid[3], 151);
    expect(CALL(142, ADDR(platform_uuid), 0) == -1 && CALL(142, 0, ADDR(immediate)) == -1, 152);
    process_dirty_roundtrip();
    guarded_file_roundtrip();
    event_roundtrip();
    signal_roundtrip();
    vm_and_timer_roundtrip();
    mach_timer_roundtrip();
    allocate_roundtrip();
    shared_memory_roundtrip();
    mach_memory_roundtrip();
    local_mach_roundtrip();
    iokit_iterator_roundtrip();
    semaphore_roundtrip();
    static const char message[] = "PASS: Darwin event queues, Mach IPC, and ARM pthread synchronization\n";
    guest_write(1, message, sizeof message - 1);
    guest_exit(0);
}
