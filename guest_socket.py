"""Isolated Unix sockets for services emulated inside the guest."""
import errno
import io
import plistlib
import struct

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
