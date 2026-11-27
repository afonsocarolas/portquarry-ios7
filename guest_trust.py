"""Certificate evaluation for the original iOS 5 and iOS 6 securityd clients."""
import ctypes as c
import datetime
import hashlib
import plistlib
import queue
import re
import socket
import ssl
import struct
import threading
from contextlib import ExitStack

SECURITY_SERVICE = b'com.apple.securityd'
TRUST_REQUEST = 1000
TRUST_REPLY = 1001
TRUST_EVALUATE = 8
ERR_SEC_PARAM = -50
ERR_SEC_UNIMPLEMENTED = -4
ERR_SEC_NOT_AVAILABLE = -25291
TRUST_UNSPECIFIED = 4
TRUST_FATAL_FAILURE = 6
MAX_TRUST_BYTES = 256 * 1024
MAX_CERTIFICATES = 32
SECURITYD_ANCHOR_TABLES = {
    '6dfa0c64267e54bafbe5f9bb26bafa9fcf84966fe7f74357db32eccc399a829e': (0x48bec, 0x49480),  # 9A334
    '83f01d391887774fe9026e36b9f7dca409f0c5c17f7b222f0243c60aaf76bb70': (0x4a04c, 0x4a8e0),  # 10A403
}
APPLE_EPOCH = datetime.datetime(2001, 1, 1)
# Option keys are the exact policy emitted by SecPolicyCreateSSL in 9A334.
# The misspelling of BasicContraints is part of the historical wire format.
SSL_POLICY_CHECKS = {
    'CriticalExtensions', 'ValidIntermediates', 'ValidRoot', 'QualifiedCertStatements',
    'NonEmptySubject', 'BasicContraints', 'IdLinkage', 'ValidLeaf', 'BlackListedLeaf',
}
SSL_SERVER_EKU = {
    b'', b'U\x1d%\x00', b'+\x06\x01\x05\x05\x07\x03\x01',
    b'+\x06\x01\x04\x01\x827\n\x03\x03', b'`\x86H\x01\x86\xf8B\x04\x01',
}
TRUST_SLOTS = threading.BoundedSemaphore(8)


def firmware_anchors(path):
    # SecSystemAnchorSource reads these fixed-build records from securityd's __DATA.
    data = path.read_bytes()
    table = SECURITYD_ANCHOR_TABLES.get(hashlib.sha256(data).hexdigest())
    if table is None:
        raise ValueError('unrecognized securityd anchor table')
    start, end = table
    anchors = []
    for offset in range(start, end, 12):
        _, size, address = struct.unpack_from('<3I', data, offset)
        position = address - 0x1000  # __TEXT VM base from this fixed Mach-O build.
        anchor = data[position:position + size]
        if anchor[:2] != b'\x30\x82' or int.from_bytes(anchor[2:4], 'big') + 4 != size:
            raise ValueError('invalid securityd anchor record')
        anchors.append(anchor)
    return tuple(anchors)


def read_trust_anchor(path):
    data = path.read_bytes()
    if not 0 < len(data) <= MAX_TRUST_BYTES:
        raise ValueError('invalid trust anchor file size')
    if data.lstrip().startswith(b'-----BEGIN CERTIFICATE-----'):
        certs = re.findall(rb'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----', data, re.S)
        if not certs:
            raise ValueError('no complete PEM trust anchors')
        return tuple(ssl.PEM_cert_to_DER_cert(cert.decode('ascii')) for cert in certs)
    return (data,)


class CertificateEvaluator:
    def __init__(self):
        core = c.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        security = c.CDLL('/System/Library/Frameworks/Security.framework/Security')
        ptr, integer, size, boolean = c.c_void_p, c.c_int, c.c_long, c.c_bool
        data, out = c.c_char_p, c.POINTER(ptr)
        for lib, name, result, arguments in (
            (core, 'CFRelease', None, (ptr,)),
            (core, 'CFDataCreate', ptr, (ptr, data, size)),
            (core, 'CFDataGetLength', size, (ptr,)),
            (core, 'CFDataGetBytePtr', ptr, (ptr,)),
            (core, 'CFArrayCreate', ptr, (ptr, out, size, ptr)),
            (core, 'CFArrayGetCount', size, (ptr,)),
            (core, 'CFArrayGetValueAtIndex', ptr, (ptr, size)),
            (core, 'CFStringCreateWithCString', ptr, (ptr, data, c.c_uint32)),
            (core, 'CFDateCreate', ptr, (ptr, c.c_double)),
            (security, 'SecCertificateCreateWithData', ptr, (ptr, ptr)),
            (security, 'SecCertificateCopyData', ptr, (ptr,)),
            (security, 'SecPolicyCreateSSL', ptr, (boolean, ptr)),
            (security, 'SecTrustCreateWithCertificates', integer, (ptr, ptr, out)),
            (security, 'SecTrustSetAnchorCertificates', integer, (ptr, ptr)),
            (security, 'SecTrustSetAnchorCertificatesOnly', integer, (ptr, boolean)),
            (security, 'SecTrustSetKeychainsAllowed', integer, (ptr, boolean)),
            (security, 'SecTrustSetNetworkFetchAllowed', integer, (ptr, boolean)),
            (security, 'SecTrustSetVerifyDate', integer, (ptr, ptr)),
            (security, 'SecTrustEvaluateWithError', boolean, (ptr, out)),
            (security, 'SecTrustCopyCertificateChain', ptr, (ptr,)),
        ):
            function = getattr(lib, name)
            function.restype = result
            function.argtypes = arguments
            setattr(self, name, function)

    def evaluate(self, certificates, anchors, hostname, when):
        with ExitStack() as releases:
            def own(value):
                if not value:
                    raise ValueError('could not create certificate evaluation input')
                releases.callback(self.CFRelease, value)
                return value

            def cert_array(ders):
                values = []
                for der in ders:
                    data = own(self.CFDataCreate(None, der, len(der)))
                    values.append(own(self.SecCertificateCreateWithData(None, data)))
                pointers = (c.c_void_p * len(values))(*values)
                return own(self.CFArrayCreate(None, pointers, len(values), None))

            names = own(self.CFStringCreateWithCString(None, hostname.encode('ascii'), 0x08000100))
            policy = own(self.SecPolicyCreateSSL(True, names))
            trust = c.c_void_p()
            chain_array, anchor_array = cert_array(certificates), cert_array(anchors)
            if self.SecTrustCreateWithCertificates(chain_array, policy, c.byref(trust)):
                return None
            own(trust.value)
            timestamp = own(self.CFDateCreate(None, (when - APPLE_EPOCH).total_seconds()))
            if (self.SecTrustSetAnchorCertificates(trust, anchor_array)
                or self.SecTrustSetAnchorCertificatesOnly(trust, True)
                or self.SecTrustSetKeychainsAllowed(trust, False)
                or self.SecTrustSetNetworkFetchAllowed(trust, False)
                or self.SecTrustSetVerifyDate(trust, timestamp)):
                return None
            if not self.SecTrustEvaluateWithError(trust, None):
                return None
            chain = own(self.SecTrustCopyCertificateChain(trust))
            encoded = []
            for index in range(self.CFArrayGetCount(chain)):
                certificate = self.CFArrayGetValueAtIndex(chain, index)
                data = own(self.SecCertificateCopyData(certificate))
                encoded.append(c.string_at(self.CFDataGetBytePtr(data), self.CFDataGetLength(data)))
            return encoded


def is_der_list(value, *, nonempty=False):
    return (isinstance(value, list) and (not nonempty or bool(value))
            and len(value) <= MAX_CERTIFICATES
            and all(isinstance(item, bytes) and 0 < len(item) <= 32 * 1024 for item in value))


def trust_reply(data, default_anchors, evaluator):
    try:
        request = plistlib.loads(data, fmt=plistlib.FMT_BINARY)
    except (ValueError, TypeError, plistlib.InvalidFileException, RecursionError):
        return ERR_SEC_PARAM, b''
    if not isinstance(request, dict):
        return ERR_SEC_PARAM, b''
    certs = request.get('certificates')
    anchors = request.get('anchors', [])
    anchors_only = request.get('anchorsOnly', False)
    when = request.get('verifyDate')
    if (not is_der_list(certs, nonempty=True) or not is_der_list(anchors)
        or not isinstance(anchors_only, bool) or not isinstance(when, datetime.datetime) or when.tzinfo is not None):
        return ERR_SEC_PARAM, b''
    policies = request.get('policies')
    if not isinstance(policies, list) or len(policies) != 1:
        return ERR_SEC_UNIMPLEMENTED, b''
    policy = policies[0]
    if not isinstance(policy, list) or len(policy) != 2 or policy[0] != 'sslServer' or not isinstance(policy[1], dict):
        return ERR_SEC_UNIMPLEMENTED, b''
    checks = policy[1]
    eku = checks.get('ExtendedKeyUsage')
    if (checks.keys() != SSL_POLICY_CHECKS | {'ExtendedKeyUsage', 'SSLHostname'}
        or any(checks[key] is not True for key in SSL_POLICY_CHECKS)
        or not isinstance(eku, list) or any(not isinstance(oid, bytes) for oid in eku)
        or set(eku) != SSL_SERVER_EKU):
        return ERR_SEC_UNIMPLEMENTED, b''
    hostname = checks['SSLHostname']
    if (not isinstance(hostname, str) or not hostname.isascii() or not 0 < len(hostname) <= 253
        or not re.fullmatch(r'[a-zA-Z0-9.:-]+', hostname)):
        return ERR_SEC_PARAM, b''
    allowed_anchors = tuple(anchors) + (() if anchors_only else default_anchors)
    try:
        chain = evaluator.evaluate(certs, allowed_anchors, hostname, when) if allowed_anchors else None
    except (ValueError, OSError, OverflowError):
        chain = None
    result = {
        'chain': chain or certs,
        'details': [{} for _ in (chain or certs)],
        'info': {},
        'result': TRUST_UNSPECIFIED if chain else TRUST_FATAL_FAILURE,
    }
    return 0, plistlib.dumps(result, fmt=plistlib.FMT_BINARY)


class TrustService:
    def __init__(self, anchors):
        self.anchors = anchors
        self.reader, self.writer = socket.socketpair()
        self.reader.setblocking(False)
        self.writer.setblocking(False)
        self.results = queue.SimpleQueue()
        self.pending = 0

    def fileno(self):
        return self.reader.fileno()

    def close(self):
        self.reader.close()
        self.writer.close()

    def submit(self, port, sequence, data):
        if not TRUST_SLOTS.acquire(blocking=False):
            return False
        try:
            threading.Thread(target=self.evaluate, args=(port, sequence, data), daemon=True).start()
        except RuntimeError:
            TRUST_SLOTS.release()
            return False
        self.pending += 1
        return True

    def evaluate(self, port, sequence, data):
        try:
            status, result = trust_reply(data, self.anchors, CertificateEvaluator())
        except (OSError, AttributeError, ValueError, OverflowError):
            status, result = ERR_SEC_NOT_AVAILABLE, b''
        finally:
            TRUST_SLOTS.release()
        self.results.put((port, sequence, status, result))
        try:
            self.writer.send(b'\0')
        except OSError:
            pass

    def collect(self):
        try:
            self.reader.recv(4096)
        except BlockingIOError:
            pass
        while self.pending:
            try:
                result = self.results.get_nowait()
            except queue.Empty:
                return
            self.pending -= 1
            yield result
