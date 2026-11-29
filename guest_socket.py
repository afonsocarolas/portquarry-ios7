"""Guest Unix services and opt-in TCP/UDP transport."""
import errno
import fcntl
import io
import ipaddress
import plistlib
import select
import socket
import struct
import termios
import time

import guest_clock
from dataclasses import dataclass

from guest_launch import LAUNCH_SOCKET, LaunchConnection


LOCKDOWN_PATH = b'/var/run/lockdown.sock'
PLIST_LENGTH = struct.Struct('>I')
MAX_MESSAGE = 1024 * 1024


class LocalSocket(io.RawIOBase):
    def __init__(self, socket_type):
        super().__init__()
        self.socket_type = socket_type
        self.service = None
        self.no_sigpipe = False
        self.read_shutdown = False
        self.write_shutdown = False

    def connect(self, path, device_info, trace, launch_request=None):
        if self.service is not None:
            raise OSError(errno.EISCONN, 'guest socket is already connected')
        if self.socket_type != 1:
            raise OSError(errno.ENOENT, 'guest socket path unavailable')
        if path == LOCKDOWN_PATH and device_info:
            self.service = Lockdown(device_info, trace)
        elif path == LAUNCH_SOCKET and launch_request is not None:
            self.service = LaunchConnection(launch_request)
        else:
            raise OSError(errno.ENOENT, 'guest socket path unavailable')

    def read(self, size):
        if self.service is None:
            raise OSError(errno.ENOTCONN, 'unconnected guest socket')
        if self.read_shutdown:
            return b''
        return self.service.read(size)

    def write(self, data):
        if self.service is None:
            raise OSError(errno.ENOTCONN, 'unconnected guest socket')
        if self.write_shutdown:
            raise OSError(errno.EPIPE, 'guest socket write side is shut down')
        return self.service.write(data)

    def shutdown(self, how):
        if how not in (0, 1, 2):
            raise OSError(errno.EINVAL, 'invalid guest socket shutdown mode')
        if self.service is None:
            raise OSError(errno.ENOTCONN, 'unconnected guest socket')
        if how in (0, 2):
            self.read_shutdown = True
        if how in (1, 2):
            self.write_shutdown = True


class Lockdown:
    def __init__(self, device_info, trace):
        self.device_info = device_info
        self.trace = trace
        self.requests = bytearray()
        self.responses = bytearray()

    def read(self, size):
        if size and not self.responses:
            raise OSError(errno.EAGAIN, 'no pending lockdown reply')
        data = bytes(self.responses[:size])
        del self.responses[:size]
        return data

    def write(self, data):
        if len(self.requests) + len(data) > MAX_MESSAGE + PLIST_LENGTH.size:
            raise OSError(errno.EMSGSIZE, 'lockdown request too large')
        self.requests.extend(data)
        while len(self.requests) >= PLIST_LENGTH.size:
            length, = PLIST_LENGTH.unpack_from(self.requests)
            if not 0 < length <= MAX_MESSAGE:
                raise OSError(errno.EPROTO, 'invalid lockdown message length')
            end = PLIST_LENGTH.size + length
            if len(self.requests) < end:
                break
            wire = bytes(self.requests[PLIST_LENGTH.size:end])
            del self.requests[:end]
            try:
                request = plistlib.loads(wire)
            except (ValueError, plistlib.InvalidFileException):
                raise OSError(errno.EPROTO, 'invalid lockdown property list') from None
            if not isinstance(request, dict):
                raise OSError(errno.EPROTO, 'invalid lockdown request')
            reply = plistlib.dumps(self.reply(request))
            if len(self.responses) + len(reply) + PLIST_LENGTH.size > MAX_MESSAGE:
                raise OSError(errno.ENOBUFS, 'too many pending lockdown replies')
            self.responses.extend(PLIST_LENGTH.pack(len(reply)))
            self.responses.extend(reply)
        return len(data)

    def reply(self, request):
        operation = request.get('Request')
        if not isinstance(operation, str):
            return {'Error': 'InvalidArgument'}
        domain, key = request.get('Domain'), request.get('Key')
        self.trace(f'lockdown {operation}, domain={domain!r}, key={key!r}')
        if operation == 'QueryType':
            return {'Request': operation, 'Result': 'Success', 'Type': 'com.apple.mobile.lockdown'}
        if operation != 'GetValue':
            return {'Request': operation, 'Error': 'InvalidService'}
        if domain is None and key is None:
            return {'Request': operation, 'Result': 'Success', 'Value': self.device_info}
        if domain is None and isinstance(key, str) and key in self.device_info:
            return {'Request': operation, 'Result': 'Success', 'Value': self.device_info[key]}
        return {'Request': operation, 'Error': 'MissingValue'}


# The firmware uses Darwin's sockaddr layout even when the host's socket
# constants differ. Host sockets always stay nonblocking for the guest scheduler.
AF_LOCAL = 1
AF_INET = 2
AF_INET6 = 30
ADDRESS_SIZES = {AF_INET: 16, AF_INET6: 28}
HOST_FAMILIES = {AF_INET: socket.AF_INET, AF_INET6: socket.AF_INET6}
LOOPBACK = {AF_INET: ('127.0.0.1', 0), AF_INET6: ('::1', 0, 0, 0)}
NONBLOCK = 4
MSG_DONTWAIT = 0x80
SOL_SOCKET = 0xffff
SO_RCVTIMEO = 0x1006
SO_SNDTIMEO = 0x1005
SO_NOSIGPIPE = 0x1022
SO_NREAD = 0x1020
SOCKET_OPTIONS = {
    0x0004: 'SO_REUSEADDR', 0x0008: 'SO_KEEPALIVE', 0x0010: 'SO_DONTROUTE',
    0x0020: 'SO_BROADCAST', 0x0100: 'SO_OOBINLINE', 0x0200: 'SO_REUSEPORT',
    0x1001: 'SO_SNDBUF', 0x1002: 'SO_RCVBUF', 0x1003: 'SO_SNDLOWAT',
    0x1004: 'SO_RCVLOWAT', 0x1007: 'SO_ERROR', 0x1008: 'SO_TYPE',
}
PROTOCOL_OPTIONS = {
    0: {4: 'IP_TTL', 3: 'IP_TOS'},
    6: {1: 'TCP_NODELAY', 0x10: 'TCP_KEEPALIVE'},
    41: {4: 'IPV6_UNICAST_HOPS', 27: 'IPV6_V6ONLY'},
}
MESSAGE_FLAGS = {
    0x01: 'MSG_OOB', 0x02: 'MSG_PEEK', 0x04: 'MSG_DONTROUTE',
    0x08: 'MSG_EOR', 0x10: 'MSG_TRUNC', 0x20: 'MSG_CTRUNC',
    0x40: 'MSG_WAITALL',
}
POLL_DIRECTIONS = (
    select.POLLIN | select.POLLHUP | select.POLLERR,
    select.POLLOUT | select.POLLHUP | select.POLLERR,
    select.POLLPRI,
)


def socket_address(raw):
    if len(raw) < 2:
        raise OSError(errno.EINVAL, 'short guest socket address')
    family = raw[1]
    size = ADDRESS_SIZES.get(family)
    if size is None:
        raise OSError(errno.EAFNOSUPPORT, 'unsupported network socket family')
    if len(raw) < size:
        raise OSError(errno.EINVAL, 'short guest socket address')
    port, = struct.unpack_from('>H', raw, 2)
    if family == AF_INET:
        return socket.inet_ntop(socket.AF_INET, raw[4:8]), port
    flow, = struct.unpack_from('>I', raw, 4)
    if flow > 0xfffff:
        raise OSError(errno.EINVAL, 'invalid IPv6 flow ID')
    scope, = struct.unpack_from('<I', raw, 24)
    return socket.inet_ntop(socket.AF_INET6, raw[8:24]), port, flow, scope


def pack_address(address):
    if not address:
        return b''
    if len(address) == 2:
        host, port = address
        return struct.pack('>BBH4s8x', 16, AF_INET, port, socket.inet_pton(socket.AF_INET, host))
    host, port, flow, scope = address
    return (struct.pack('>BBHI16s', 28, AF_INET6, port, flow,
                        socket.inet_pton(socket.AF_INET6, host.partition('%')[0]))
            + struct.pack('<I', scope))


def host_message_flags(flags):
    if flags & ~(sum(MESSAGE_FLAGS) | MSG_DONTWAIT):
        raise OSError(errno.EOPNOTSUPP, 'unsupported guest socket message flags')
    return sum(getattr(socket, name, 0) for bit, name in MESSAGE_FLAGS.items() if flags & bit)


def guest_message_flags(flags):
    return sum(bit for bit, name in MESSAGE_FLAGS.items() if flags & getattr(socket, name, 0))


@dataclass
class SocketWait:
    fd: int
    target: 'NetworkSocket'
    direction: int
    complete: object
    deadline: float | None


class NetworkSocket:
    def __init__(self, family, kind, protocol=0, *, backend=None):
        if family not in HOST_FAMILIES and (family != AF_LOCAL or backend is None):
            raise OSError(errno.EAFNOSUPPORT, 'unsupported network socket family')
        if kind not in (1, 2):
            raise OSError(errno.ESOCKTNOSUPPORT, 'unsupported network socket type')
        if protocol not in (0, 6 if kind == 1 else 17):
            raise OSError(errno.EPROTONOSUPPORT, 'unsupported network socket protocol')
        self.family = family
        self.kind = kind
        self.dns = False
        self.backend = backend if backend is not None else socket.socket(
            HOST_FAMILIES[family], socket.SOCK_STREAM if kind == 1 else socket.SOCK_DGRAM, protocol
        )
        try:
            self.backend.setblocking(False)
            if hasattr(socket, 'SO_NOSIGPIPE'):
                self.backend.setsockopt(socket.SOL_SOCKET, socket.SO_NOSIGPIPE, 1)
        except OSError:
            self.backend.close()
            raise
        self.no_sigpipe = False
        self.timeouts = {SO_RCVTIMEO: (0, 0), SO_SNDTIMEO: (0, 0)}

    def close(self):
        self.backend.close()

    def fileno(self):
        return self.backend.fileno()

    def ready(self, direction):
        watcher = select.poll()
        watcher.register(self.backend, POLL_DIRECTIONS[direction])
        return any(flags & POLL_DIRECTIONS[direction] for _, flags in watcher.poll(0))

    def bind(self, address):
        host = ipaddress.ip_address(address[0])
        if host.is_unspecified:
            address = (LOOPBACK[self.family][0], *address[1:])
        elif not host.is_loopback:
            raise OSError(errno.EADDRNOTAVAIL, 'guest listeners bind to host loopback')
        self.backend.bind(address)

    def listen(self, backlog):
        if self.family in LOOPBACK and self.kind == 1 and not self.backend.getsockname()[1]:
            # An implicit host bind would otherwise listen on every interface.
            self.backend.bind(LOOPBACK[self.family])
        self.backend.listen(min(backlog, socket.SOMAXCONN))

    def accept(self):
        conn, address = self.backend.accept()
        accepted = NetworkSocket(self.family, 1, backend=conn)
        accepted.no_sigpipe = self.no_sigpipe
        accepted.timeouts.update(self.timeouts)
        return accepted, address

    def deadline(self, direction):
        sec, usec = self.timeouts[SO_RCVTIMEO if direction == 0 else SO_SNDTIMEO]
        return guest_clock.monotonic() + sec + usec / 1_000_000 if sec or usec else None

    def option(self, level, name, value=None):
        if level == SOL_SOCKET:
            if name == SO_NOSIGPIPE:
                if value is not None:
                    self.no_sigpipe = bool(self.option_int(value))
                return struct.pack('<i', int(self.no_sigpipe))
            if name == SO_NREAD:
                # CFNetwork asks this after every read and waits for the socket's read callback again
                # only when nothing is left; without an answer a kept-alive connection never wakes.
                if value is not None:
                    raise OSError(errno.ENOPROTOOPT, 'the bytes waiting on a socket cannot be set')
                return fcntl.ioctl(self.backend.fileno(), termios.FIONREAD, bytes(4))
            if name in self.timeouts:
                if value is not None:
                    if len(value) != 8:
                        raise OSError(errno.EINVAL, 'invalid guest timeval size')
                    sec, usec = struct.unpack('<2i', value)
                    if sec < 0 or not 0 <= usec < 1_000_000:
                        raise OSError(errno.EDOM, 'invalid guest timeval')
                    self.timeouts[name] = sec, usec
                return struct.pack('<2i', *self.timeouts[name])
            if name in (0x0080, 0x1080):  # SO_LINGER / SO_LINGER_SEC
                if value is not None:
                    if len(value) != 8:
                        raise OSError(errno.EINVAL, 'invalid guest linger size')
                    self.backend.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, value)
                    return b''
                return self.backend.getsockopt(socket.SOL_SOCKET, socket.SO_LINGER, 8)
            host_level, host_name = socket.SOL_SOCKET, SOCKET_OPTIONS.get(name)
        else:
            host_level = level
            host_name = PROTOCOL_OPTIONS.get(level, {}).get(name)
        if host_name is None or not hasattr(socket, host_name):
            raise OSError(errno.ENOPROTOOPT, 'unsupported guest socket option')
        option = getattr(socket, host_name)
        if value is not None:
            self.backend.setsockopt(host_level, option, self.option_int(value))
            return b''
        return struct.pack('<i', self.backend.getsockopt(host_level, option))

    @staticmethod
    def option_int(value):
        if len(value) != 4:
            raise OSError(errno.EINVAL, 'invalid guest integer socket option')
        return struct.unpack('<i', value)[0]
