"""Address lookups for the firmware's DNS-SD Unix socket."""
import array
import errno
import ipaddress
import os
import socket
import struct
import threading

DNS_PATH = b'/var/run/mDNSResponder'
HEADER = struct.Struct('>4I8sI')
STATUS = struct.Struct('>i')
SINGLE_LOOKUP = {8: 68, 15: 71}  # QueryRecord and GetAddrInfo request/reply opcodes.
AF_BY_RECORD = {1: socket.AF_INET, 28: socket.AF_INET6}
BAD_PARAM = -65540
UNSUPPORTED = -65544
NO_SUCH_RECORD = -65554
NO_MEMORY = -65539
MAX_REQUEST = 4096
MAX_RESULTS = 32
LOOKUP_SLOTS = threading.BoundedSemaphore(16)


def parse_query(operation, body):
    if operation == 8 and len(body) >= 13:
        name, separator, rest = body[8:].partition(b'\0')
        if separator and len(rest) == 4:
            record, dns_class = struct.unpack('>2H', rest)
            if dns_class != 1 or record not in (*AF_BY_RECORD, 12):
                return UNSUPPORTED, None
            records = (record,)
        else:
            return BAD_PARAM, None
    elif operation == 15 and len(body) >= 13 and body.endswith(b'\0'):
        protocols, = struct.unpack_from('>I', body, 8)
        if protocols & ~3:
            return UNSUPPORTED, None
        name = body[12:-1]
        records = tuple(record for bit, record in ((1, 1), (2, 28)) if not protocols or protocols & bit)
    else:
        return BAD_PARAM, None
    if not name or len(name) > 253 or b'\0' in name:
        return BAD_PARAM, None
    try:
        return 0, (name.decode('ascii'), records)
    except UnicodeDecodeError:
        return BAD_PARAM, None


def reverse_lookup(name):
    suffix = name.rstrip('.').lower()
    labels = suffix.split('.')
    if labels[-2:] == ['in-addr', 'arpa'] and len(labels) == 6:
        host = str(ipaddress.IPv4Address('.'.join(reversed(labels[:-2]))))
        family, address = socket.AF_INET, (host, 0)
    elif labels[-2:] == ['ip6', 'arpa'] and len(labels) == 34:
        host = str(ipaddress.IPv6Address(int(''.join(reversed(labels[:-2])), 16)))
        family, address = socket.AF_INET6, (host, 0, 0, 0)
    else:
        return []
    hostname, _ = socket.getnameinfo(address, socket.NI_NAMEREQD)
    if family == socket.AF_INET6 and '%' in hostname:
        hostname = hostname.partition('%')[0]
    labels = hostname.rstrip('.').encode('idna').split(b'.')
    return [b''.join(bytes([len(label)]) + label for label in labels) + b'\0']


def lookup_records(name, record):
    try:
        if record == 12:
            return reverse_lookup(name)
        family = AF_BY_RECORD[record]
        addresses = socket.getaddrinfo(name, None, family, socket.SOCK_STREAM)
        records = dict.fromkeys(socket.inet_pton(family, info[4][0].partition('%')[0]) for info in addresses)
        return list(records)[:MAX_RESULTS]
    except (OSError, ValueError):
        return []


def reply(operation, context, name, record, answer, more):
    full_name = name.rstrip('.').encode('ascii') + b'.\0'
    flags, error = 2 | int(more), 0 if answer else NO_SUCH_RECORD
    data = (struct.pack('>IIi', flags, 0, error) + full_name
            + struct.pack('>3H', record, 1, len(answer)) + answer + struct.pack('>I', 0))
    return HEADER.pack(1, len(data), 0, SINGLE_LOOKUP[operation], context, 0) + data


class ResolverSession:
    def __init__(self, backend):
        self.backend = backend
        self.lock = threading.Lock()
        self.pending = {}
        self.separate_status = False
        self.closed = False

    def read(self, size, rights):
        buffer = bytearray()
        while len(buffer) < size:
            data, control, _, _ = self.backend.recvmsg(size - len(buffer), socket.CMSG_SPACE(4))
            for level, kind, value in control:
                if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                    descriptors = array.array('i')
                    descriptors.frombytes(value[:len(value) // descriptors.itemsize * descriptors.itemsize])
                    rights.extend(descriptors)
            if not data:
                raise EOFError
            buffer.extend(data)
        return buffer

    def send_status(self, status, rights):
        if rights:
            with socket.socket(fileno=rights.pop()) as channel:
                channel.settimeout(1)
                channel.sendall(STATUS.pack(status))
        else:
            with self.lock:
                self.backend.sendall(STATUS.pack(status))

    def resolve(self, operation, context, query, active, suppress):
        try:
            name, wanted = query
            results = [(record, answer) for record in wanted for answer in (lookup_records(name, record) or [b''])]
            with self.lock:
                if self.closed or self.pending.get(context) is not active:
                    return
                del self.pending[context]
                if not suppress:
                    frames = (reply(operation, context, name, record, answer, index < len(results) - 1)
                              for index, (record, answer) in enumerate(results))
                    self.backend.sendall(b''.join(frames))
        except OSError:
            pass
        finally:
            LOOKUP_SLOTS.release()

    def request(self, operation, flags, context, body, rights):
        if operation == 63:  # Cancellation names the asynchronous operation by its opaque cookie.
            with self.lock:
                self.pending.pop(context, None)
            return
        if self.separate_status:
            if len(rights) != 1 or not body or body[0] != 0:
                raise EOFError
            body = body[1:]
        if operation == 1 and not body:  # Shared DNSServiceCreateConnection.
            self.send_status(0, rights)
            self.separate_status = True
            return
        if operation not in SINGLE_LOOKUP:
            self.send_status(UNSUPPORTED, rights)
            return
        status, query = parse_query(operation, body)
        if status or not LOOKUP_SLOTS.acquire(blocking=False):
            self.send_status(status or NO_MEMORY, rights)
            return
        try:
            self.send_status(0, rights)
            active = object()
            with self.lock:
                self.pending[context] = active
            threading.Thread(target=self.resolve, args=(operation, context, query, active, flags & 1),
                             daemon=True).start()
        except (OSError, RuntimeError):
            LOOKUP_SLOTS.release()
            raise

    def serve(self):
        with self.backend:
            try:
                while True:
                    rights = []
                    try:
                        version, size, flags, operation, context, _ = HEADER.unpack(self.read(HEADER.size, rights))
                        if version != 1 or size > MAX_REQUEST:
                            return
                        self.request(operation, flags, context, self.read(size, rights), rights)
                    finally:
                        for fd in rights:
                            os.close(fd)
            except (EOFError, OSError, RuntimeError):
                pass
            finally:
                with self.lock:
                    self.closed = True
                    self.pending.clear()


def open_resolver():
    guest, service = socket.socketpair()
    try:
        worker = ResolverSession(service)
        threading.Thread(target=worker.serve, daemon=True).start()
    except RuntimeError:
        guest.close()
        service.close()
        raise OSError(errno.EAGAIN, 'could not start guest DNS service') from None
    return guest
