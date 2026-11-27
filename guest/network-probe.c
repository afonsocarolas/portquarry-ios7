// Run TCP, UDP, select and kevent through the actual ARM iOS 5 syscall ABI.
typedef unsigned int u32;
typedef unsigned short u16;
typedef unsigned char u8;
extern int net_call(u32 number, const u32 *arguments);
#define CALL(number, ...) net_call(number, (u32[7]){__VA_ARGS__})
#define ADDRESS(value) ((u32)(value))

typedef struct {
    u8 length, family, port[2], address[24];
} SockAddr;

typedef struct {
    u32 ident;
    short filter;
    u16 flags;
    u32 fflags;
    int data;
    u32 udata;
} Event;

typedef struct { u32 pointer, size; } Vector;
typedef struct {
    u32 name, name_size, vector, count, control, control_size, flags;
} Message;

static int port_number(const char *text) {
    int value = 0;
    for (; *text >= '0' && *text <= '9'; ++text)
        value = value * 10 + (*text - '0');
    return value;
}

static void sockaddr_loopback(SockAddr *address, int family, int port) {
    address->length = family == 2 ? 16 : 28;
    address->family = family;
    address->port[0] = (u8)(port >> 8);
    address->port[1] = (u8)port;
    if (family == 2) {
        address->address[0] = 127;
        address->address[3] = 1;
    } else {
        address->address[19] = 1;
    }
}

static int tcp(int family, int port, int wait) {
    SockAddr target = {0}, actual = {0};
    sockaddr_loopback(&target, family, port);
    int descriptor = CALL(97, family, 1, 0);
    if (descriptor < 0)
        return 1;
    if (!wait && CALL(92, descriptor, 4, 4) != 0)
        return 2;
    int connection = CALL(98, descriptor, ADDRESS(&target), target.length);
    if (connection && (wait || connection != -36))  // EINPROGRESS
        return 3;
    int alias = CALL(41, descriptor);
    int queue = CALL(362, 0);
    if (alias < 0 || queue < 0)
        return 4;
    Event change = {(u32)alias, -2, 17, 0, 0, 0x314159};
    Event event = {0};
    int timeout[2] = {2, 0};
    if (CALL(363, queue, ADDRESS(&change), 1, ADDRESS(&event), 1, ADDRESS(timeout)) != 1
        || event.ident != (u32)alias || event.filter != -2 || event.udata != 0x314159)
        return 5;
    int error = -1;
    u32 length = sizeof error;
    if (CALL(118, descriptor, 0xffff, 0x1007, ADDRESS(&error), ADDRESS(&length)) || error || length != sizeof error)
        return 6;
    length = sizeof actual;
    if (CALL(31, descriptor, ADDRESS(&actual), ADDRESS(&length))
        || length != target.length || actual.family != family
        || actual.port[0] != target.port[0] || actual.port[1] != target.port[1])
        return 7;
    if (CALL(92, alias, 4, 0) || CALL(92, descriptor, 3, 0) != 2 || CALL(6, alias))
        return 8;
    static const char request[] = "GET /portquarry HTTP/1.0\r\n\r\n";
    if (CALL(4, descriptor, ADDRESS(request), sizeof request - 1) != sizeof request - 1)
        return 9;
    char response[80];
    int cursor = 0;
    while (cursor < (int)sizeof response) {
        int count = CALL(3, descriptor, ADDRESS(response + cursor), sizeof response - cursor);
        if (count < 0)
            return 10;
        if (!count)
            break;
        cursor += count;
    }
    if (cursor < 2 || response[cursor - 2] != 'O' || response[cursor - 1] != 'K')
        return 11;
    return CALL(6, descriptor) || CALL(6, queue) ? 12 : 0;
}

static int udp(int family, int port) {
    SockAddr target = {0}, sender = {0};
    sockaddr_loopback(&target, family, port);
    int descriptor = CALL(97, family, 2, 17);
    if (descriptor < 0)
        return 1;
    u32 nonblock = 1;
    char response[16];
    if (CALL(54, descriptor, 0x8004667e, ADDRESS(&nonblock))
        || CALL(29, descriptor, ADDRESS(response), sizeof response, 0, 0, 0) != -35)
        return 2;
    static const char request[] = "ping";
    if (CALL(133, descriptor, ADDRESS(request), sizeof request - 1, 0, ADDRESS(&target), target.length) != 4)
        return 3;
    u32 readers = 1u << descriptor;
    int timeout[2] = {2, 0};
    if (CALL(93, descriptor + 1, ADDRESS(&readers), 0, 0, ADDRESS(timeout)) != 1 || readers != 1u << descriptor)
        return 4;
    Vector buffers[2] = {{ADDRESS(response), 2}, {ADDRESS(response + 2), sizeof response - 2}};
    Message message = {ADDRESS(&sender), sizeof sender, ADDRESS(buffers), 2, 0, 0, 0};
    if (CALL(27, descriptor, ADDRESS(&message), 0) != 4 || message.name_size != target.length
        || sender.family != family || sender.port[0] != target.port[0] || sender.port[1] != target.port[1]
        || response[0] != 'p' || response[1] != 'o' || response[2] != 'n' || response[3] != 'g')
        return 5;
    return CALL(6, descriptor) ? 6 : 0;
}

static int accept_loopback(void) {
    SockAddr local = {0}, peer = {0};
    sockaddr_loopback(&local, 2, 0);
    int listener = CALL(97, 2, 1, 0);
    if (listener < 0 || CALL(104, listener, ADDRESS(&local), local.length) || CALL(106, listener, 2))
        return 1;
    u32 length = sizeof local;
    if (CALL(32, listener, ADDRESS(&local), ADDRESS(&length)) || length != 16 || !(local.port[0] | local.port[1]))
        return 2;
    int client = CALL(97, 2, 1, 0);
    if (client < 0 || CALL(98, client, ADDRESS(&local), local.length))
        return 3;
    length = sizeof peer;
    int connection = CALL(30, listener, ADDRESS(&peer), ADDRESS(&length));
    if (connection < 0 || peer.family != 2 || length != 16)
        return 4;
    char data = 'P';
    if (CALL(4, client, ADDRESS(&data), 1) != 1 || CALL(134, client, 1))
        return 5;
    data = 0;
    if (CALL(3, connection, ADDRESS(&data), 1) != 1 || data != 'P')
        return 6;
    if (CALL(3, connection, ADDRESS(&data), 1) != 0)
        return 7;
    return CALL(6, connection) || CALL(6, client) || CALL(6, listener) ? 8 : 0;
}

static int local_socketpairs(void) {
    int streams[2], packets[2];
    if (CALL(135, 1, 1, 0, ADDRESS(streams)) || CALL(135, 1, 2, 0, ADDRESS(packets)))
        return 1;
    char data = 'A';
    if (CALL(4, streams[0], ADDRESS(&data), 1) != 1 || CALL(4, packets[0], ADDRESS(&data), 1) != 1)
        return 2;
    data = 'B';
    if (CALL(4, packets[0], ADDRESS(&data), 1) != 1)
        return 3;
    u32 readers = (1u << streams[1]) | (1u << packets[1]);
    u32 ready = readers;
    int timeout[2] = {0, 0};
    if (CALL(93, packets[1] + 1, ADDRESS(&ready), 0, 0, ADDRESS(timeout)) != 2 || ready != readers)
        return 4;
    char response[2];
    if (CALL(3, streams[1], ADDRESS(response), sizeof response) != 1 || response[0] != 'A')
        return 5;
    if (CALL(3, packets[1], ADDRESS(response), sizeof response) != 1 || response[0] != 'A'
        || CALL(3, packets[1], ADDRESS(response), sizeof response) != 1 || response[0] != 'B')
        return 6;
    return CALL(6, streams[0]) || CALL(6, streams[1]) || CALL(6, packets[0]) || CALL(6, packets[1]) ? 7 : 0;
}

int network_test(int argc, const char **argv) {
    if (argc != 5)
        return 100;
    if (port_number(argv[1]) == 0) {
        if (CALL(97, 2, 1, 0) != -47)  // EAFNOSUPPORT
            return 101;
        int result = local_socketpairs();
        return result ? 101 + result : 0;
    }
    int result = tcp(2, port_number(argv[1]), 0);
    if (result)
        return 10 + result;
    if (port_number(argv[2])) {
        result = tcp(30, port_number(argv[2]), 1);
        if (result)
            return 30 + result;
    }
    result = udp(2, port_number(argv[3]));
    if (result)
        return 50 + result;
    if (port_number(argv[4])) {
        result = udp(30, port_number(argv[4]));
        if (result)
            return 60 + result;
    }
    result = accept_loopback();
    return result ? 70 + result : 0;
}
