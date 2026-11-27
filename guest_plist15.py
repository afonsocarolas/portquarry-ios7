"""The inline binary property list used by the original iOS 6 XPC client."""

from datetime import datetime, timedelta, timezone
import struct


MAGIC = b'bplist15'
MAX_SIZE = 1 << 20
MAX_DEPTH = 64
EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)


def _integer(value, width=None):
    for exponent, size in enumerate((1, 2, 4, 8, 16)):
        bias = 1 << (8 * size - 1)
        if (width is None or width == size) and -bias <= value < bias:
            return bytes((0x10 | exponent,)) + (value + bias).to_bytes(size, 'little')
    raise ValueError('integer outside bplist15 range')


def _counted(marker, count):
    if count < 15:
        return bytes((marker | count,))
    return bytes((marker | 0x0f,)) + _integer(count)


class _Reader:
    def __init__(self, data):
        self.data = memoryview(data)
        self.offset = len(MAGIC)
        self.end = len(data)

    def take(self, count):
        if not 0 <= count <= self.end - self.offset:
            raise ValueError('truncated bplist15 object')
        start = self.offset
        self.offset += count
        return self.data[start:self.offset].tobytes()

    def integer(self, marker, max_exponent=4):
        if not 0x10 <= marker <= 0x10 + max_exponent:
            raise ValueError('invalid bplist15 integer marker')
        width = 1 << (marker & 0x0f)
        return int.from_bytes(self.take(width), 'little') - (1 << (8 * width - 1))

    def value(self, depth):
        if depth > MAX_DEPTH:
            raise ValueError('bplist15 nesting exceeds the limit')
        marker = self.take(1)[0]
        if marker == 0x00:
            return None
        if marker in (0x08, 0x09):
            return marker == 0x09
        kind = marker & 0xf0
        if kind == 0x10:
            return self.integer(marker)
        if marker == 0x22:
            return struct.unpack('>f', self.take(4))[0]
        if marker == 0x23:
            return struct.unpack('>d', self.take(8))[0]
        if marker == 0x33:
            seconds = struct.unpack('>d', self.take(8))[0]
            try:
                return EPOCH + timedelta(seconds=seconds)
            except OverflowError as exc:
                raise ValueError('date outside bplist15 range') from exc
        if kind not in (0x40, 0x50, 0x60, 0x70, 0xa0, 0xd0):
            raise ValueError(f'unsupported bplist15 object marker {marker:#x}')

        count = marker & 0x0f
        if count == 15:
            count = self.integer(self.take(1)[0], max_exponent=3)
        minimum = count * 2 if kind in (0x60, 0xd0) else count
        if not 0 <= minimum <= self.end - self.offset:
            raise ValueError('invalid bplist15 object count')
        if kind == 0x40:
            return self.take(count)
        if kind == 0x50:
            return self.take(count).decode('ascii')
        if kind == 0x60:
            return self.take(minimum).decode('utf-16-be')
        if kind == 0x70:
            return self.take(count).decode('utf-8')
        if kind == 0xa0:
            return [self.value(depth + 1) for _ in range(count)]

        keys = [self.value(depth + 1) for _ in range(count)]
        if any(not isinstance(key, str) for key in keys) or len(set(keys)) != count:
            raise ValueError('invalid bplist15 dictionary keys')
        return {key: self.value(depth + 1) for key in keys}


def loads(data):
    """Decode an inline plist, including an XPC Data page with trailing padding."""
    if len(data) > MAX_SIZE or not data.startswith(MAGIC):
        raise ValueError('invalid bplist15 header')
    reader = _Reader(data)
    size = reader.integer(reader.take(1)[0], max_exponent=3)
    if not reader.offset + 6 <= size <= len(data) or reader.take(1) != b'\x12':
        raise ValueError('invalid bplist15 size or checksum marker')
    reader.take(4)
    reader.end = size
    value = reader.value(0)
    if reader.offset != size:
        raise ValueError('unconsumed data inside bplist15 object')
    return value


def dumps(value):
    """Encode a plist with the original iOS 6 integer and string representation."""
    data = bytearray(MAGIC + _integer(0, width=8) + b'\x12\x00\x00\x00\x00')

    def append(block):
        if len(block) > MAX_SIZE - len(data):
            raise ValueError('bplist15 size exceeds the limit')
        data.extend(block)

    def write(item, depth):
        if depth > MAX_DEPTH:
            raise ValueError('bplist15 nesting exceeds the limit')
        if item is None:
            append(b'\x00')
        elif isinstance(item, bool):
            append(b'\x09' if item else b'\x08')
        elif isinstance(item, int):
            append(_integer(item))
        elif isinstance(item, float):
            append(b'\x23' + struct.pack('>d', item))
        elif isinstance(item, datetime):
            if item.tzinfo is None:
                item = item.replace(tzinfo=timezone.utc)
            append(b'\x33' + struct.pack('>d', (item - EPOCH).total_seconds()))
        elif isinstance(item, (str, bytes)):
            marker, contents = (0x70, item.encode('utf-8')) if isinstance(item, str) else (0x40, item)
            append(_counted(marker, len(contents)))
            append(contents)
        elif isinstance(item, (list, tuple)):
            append(_counted(0xa0, len(item)))
            for child in item:
                write(child, depth + 1)
        elif isinstance(item, dict):
            if any(not isinstance(key, str) for key in item):
                raise ValueError('bplist15 dictionary keys must be strings')
            append(_counted(0xd0, len(item)))
            for key in item:
                write(key, depth + 1)
            for child in item.values():
                write(child, depth + 1)
        else:
            raise ValueError(f'unsupported bplist15 object type {type(item).__name__}')

    write(value, 0)
    data[len(MAGIC):len(MAGIC) + 9] = _integer(len(data), width=8)
    return bytes(data)
