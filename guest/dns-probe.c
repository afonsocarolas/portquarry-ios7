// Resolve through the guest shared cache's getaddrinfo, with no host libc linked.
typedef unsigned int u32;

typedef struct AddrInfo {
    int flags, family, type, protocol;
    u32 address_length;
    char *canonical_name;
    void *address;
    struct AddrInfo *next;
} AddrInfo;

extern int getaddrinfo(const char *, const char *, const AddrInfo *, AddrInfo **);
extern void freeaddrinfo(AddrInfo *);
extern int net_call(u32 number, const u32 *arguments);

int network_test(int argc, const char **argv) {
    if (argc != 2)
        return 1;
    AddrInfo hints = {0};
    hints.family = 2;
    hints.type = 1;
    AddrInfo *answer = 0;
    int error = getaddrinfo(argv[1], 0, &hints, &answer);
    if (error)
        return error < 0 ? -error : error;
    if (!answer || answer->family != 2 || answer->address_length != 16)
        return 100;
    static const char pass[] = "PASS: guest libSystem getaddrinfo returned an IPv4 address\n";
    net_call(4, (u32[7]){1, (u32)pass, sizeof pass - 1});
    freeaddrinfo(answer);
    return 0;
}
