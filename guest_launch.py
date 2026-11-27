"""The original 9A334 liblaunch stream protocol inside the virtual device."""
import errno
import struct


LAUNCH_SOCKET = b'/var/run/portquarry-launchd.sock'
HEADER = struct.Struct('<2Q')
NODE = struct.Struct('<3Q')
MAGIC = 0xd2fea02366b39a41
MAX_FRAME = 1024 * 1024


def decode(data, offset=0, depth=0):
    if depth > 12 or offset + NODE.size > len(data):
        raise ValueError('invalid launch data node')
    kind, scalar, count = NODE.unpack_from(data, offset)
    offset += NODE.size
    if kind in (1, 2):  # dictionary, array
        offset += count * 8  # packed C pointer table, replaced by the receiver
        if offset + count * NODE.size > len(data):
            raise ValueError('invalid launch data array')
        items = []
        for _ in range(count):
            item, offset = decode(data, offset, depth + 1)
            items.append(item)
        if kind == 2:
            return items, offset
        keys = items[::2]
        if count % 2 or not all(isinstance(key, str) for key in keys) or len(set(keys)) != len(keys):
            raise ValueError('invalid launch data dictionary')
        return dict(zip(keys, items[1::2])), offset
    if kind in (7, 8):  # string, opaque
        end = offset + ((count + (8 if kind == 7 else 7)) & -8)
        if end > len(data) or (kind == 7 and data[offset + count]):
            raise ValueError('invalid launch data string or opaque byte range')
        raw = data[offset:offset + count]
        return (raw.decode('utf-8') if kind == 7 else raw), end
    if kind == 6:
        return bool(scalar), offset
    if kind == 4:
        return scalar if scalar < 2**63 else scalar - 2**64, offset
    if kind == 5:
        return struct.unpack('<d', struct.pack('<Q', scalar))[0], offset
    raise ValueError('unsupported launch data type')


def encode(value):
    if isinstance(value, dict):
        items = [item for pair in value.items() for item in pair]
        return NODE.pack(1, 0, len(items)) + bytes(len(items) * 8) + b''.join(map(encode, items))
    if isinstance(value, str):
        data = value.encode('utf-8')
        return NODE.pack(7, 0, len(data)) + data + bytes(8 - len(data) % 8)
    if isinstance(value, int):
        return NODE.pack(4, value & 0xffffffffffffffff, 0)
    raise ValueError('unsupported launch data response')


class LaunchConnection:
    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.requests = bytearray()
        self.responses = bytearray()

    def read(self, size):
        if size and not self.responses:
            raise OSError(errno.EAGAIN, 'no pending launchd reply')
        data = bytes(self.responses[:size])
        del self.responses[:size]
        return data

    def write(self, data):
        if len(self.requests) + len(data) > MAX_FRAME:
            raise OSError(errno.EMSGSIZE, 'launchd request exceeds the guest limit')
        self.requests.extend(data)
        while len(self.requests) >= HEADER.size:
            magic, length = HEADER.unpack_from(self.requests)
            if magic != MAGIC or not HEADER.size < length <= MAX_FRAME:
                raise OSError(errno.EPROTO, 'invalid launchd frame')
            if len(self.requests) < length:
                break
            payload = bytes(self.requests[HEADER.size:length])
            del self.requests[:length]
            try:
                request, end = decode(payload)
                if end != len(payload):
                    raise ValueError('trailing launchd request bytes')
                reply = self.dispatch(request)
            except (UnicodeError, ValueError):
                reply = errno.EINVAL
            if isinstance(reply, int):  # LAUNCH_DATA_ERRNO, including zero for success
                encoded = NODE.pack(9, reply, 0)
            else:
                encoded = encode(reply)
            size = HEADER.size + len(encoded)
            if len(self.responses) + size > MAX_FRAME:
                raise OSError(errno.ENOBUFS, 'launchd response exceeds the guest limit')
            self.responses.extend(HEADER.pack(MAGIC, size))
            self.responses.extend(encoded)
        return len(data)
