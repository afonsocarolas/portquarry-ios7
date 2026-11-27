// Verify the original iOS 5 Security.framework client against PortQuarry's service.
typedef unsigned int u32;
typedef unsigned char u8;
extern const void *CFDataCreate(const void *, const u8 *, int);
extern const void *CFStringCreateWithCString(const void *, const char *, u32);
extern void CFRelease(const void *);
extern const void *SecCertificateCreateWithData(const void *, const void *);
extern const void *SecPolicyCreateSSL(unsigned char, const void *);
extern int SecTrustCreateWithCertificates(const void *, const void *, const void **);
extern int SecTrustEvaluate(const void *, u32 *);
extern int net_call(u32 number, const u32 *arguments);

static u8 der[8192];

static int hex_digit(char ch) {
    if (ch >= '0' && ch <= '9')
        return ch - '0';
    if (ch >= 'a' && ch <= 'f')
        return ch - 'a' + 10;
    return -1;
}

int network_test(int argc, const char **argv) {
    if (argc != 4)
        return 1;
    unsigned length = 0;
    const char *hex = argv[1];
    while (*hex) {
        int first = hex_digit(hex[0]);
        int second = hex_digit(hex[1]);
        if (first < 0 || second < 0 || length == sizeof der)
            return 2;
        der[length++] = (u8)((first << 4) | second);
        hex += 2;
    }
    const void *data = CFDataCreate(0, der, length);
    const void *cert = SecCertificateCreateWithData(0, data);
    const void *name = CFStringCreateWithCString(0, argv[2], 0x08000100);
    const void *policy = SecPolicyCreateSSL(1, name);
    const void *trust = 0;
    if (!cert || !name || !policy || SecTrustCreateWithCertificates(cert, policy, &trust))
        return 3;
    u32 result = 0;
    int status = SecTrustEvaluate(trust, &result);
    CFRelease(trust);
    CFRelease(policy);
    CFRelease(name);
    CFRelease(cert);
    CFRelease(data);
    if (status)
        return 100 + (-status % 100);
    if (result != (u32)(argv[3][0] - '0'))
        return 10 + result;
    static const char pass[] = "PASS: guest Security.framework received the expected trust decision\n";
    net_call(4, (u32[7]){1, (u32)pass, sizeof pass - 1});
    return 0;
}
