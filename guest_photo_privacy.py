"""Serve stock iOS 6 photo library permission checks inside the isolated guest."""
import hashlib
import struct

from guest_installation import XPC_DICTIONARY, XPC_MAGIC, XPC_OBJECT_HEADER, XPC_VERSION


TCC_SERVICE = b'com.apple.tccd'
XPC_REPLY = 0x20000000
XPC_NULL = 0x1000
XPC_BOOL = 0x2000
XPC_STRING = 0x9000
ASSETSD_PATH = '/System/Library/Frameworks/AssetsLibrary.framework/Support/assetsd'
ASSETSD_PROCESS = ASSETSD_PATH.encode('ascii') + b'\0'
PHOTOS_DATABASE = '/var/mobile/Media/PhotoData/Photos.sqlite'
SANDBOX_CHECK = struct.Struct('<Qq4Q')
PHOTO_PREFLIGHT = {
    b'function': b'TCCAccessRequest',
    b'preflight': True,
    b'service': b'kTCCServicePhotos',
    b'target_token': None,
}
# These original iPhone3,1 10A403 images carry Apple's kTCCServicePhotos entitlement.
PHOTOS_EXECUTABLES = {
    b'/Applications/MobileSlideShow.app/MobileSlideShow\0':
        '0f8ee34d952491514437b7463a9d3410f065ece26ad954a831fb7dc5fc53db2f',
    ASSETSD_PROCESS: 'fe35def5396b0d4883300f0e8a75bc45af266b5848b9e627a8f6f733380ccf7d',
}


def entitled_to_guest_photos(path, image):
    expected = PHOTOS_EXECUTABLES.get(path)
    return expected is not None and hashlib.sha256(image).hexdigest() == expected


def assetsd_write_result(request, address, pid, cstring):
    result, actor, operation, filter_type, argument, options = SANDBOX_CHECK.unpack(request)
    # The original ARM32 _sandbox_check places its 64-bit result right after the request.
    if (actor != pid or (filter_type, options) != (1, 1) or result != address + SANDBOX_CHECK.size
            or result % 8 or result + 8 > 2**32 or not 0 < operation < 2**32 or not 0 < argument < 2**32):
        return None
    if cstring(operation) == 'file-write-data' and cstring(argument) == PHOTOS_DATABASE:
        return result
    return None


def read_preflight(message):
    if not XPC_OBJECT_HEADER.size <= len(message) <= 512:
        raise ValueError('invalid TCC request size')
    magic, version, kind, length, count = XPC_OBJECT_HEADER.unpack_from(message)
    if ((magic, version, kind, length) != (XPC_MAGIC, XPC_VERSION, XPC_DICTIONARY, len(message) - 16)
            or count > len(PHOTO_PREFLIGHT)):
        raise ValueError('invalid TCC request dictionary')
    result = {}
    offset = XPC_OBJECT_HEADER.size
    for _ in range(count):
        key, terminator, _ = message[offset:].partition(b'\0')
        offset += (len(key) + 4) & -4
        if not terminator or key not in PHOTO_PREFLIGHT or key in result or offset + 4 > len(message):
            raise ValueError('invalid TCC property')
        kind, = struct.unpack_from('<I', message, offset)
        offset += 4
        if kind == XPC_NULL:
            value = None
        elif kind in (XPC_BOOL, XPC_STRING) and offset + 4 <= len(message):
            size, = struct.unpack_from('<I', message, offset)
            offset += 4
            if kind == XPC_BOOL and size in (0, 1):
                value = bool(size)
            elif kind == XPC_STRING and size and offset + ((size + 3) & -4) <= len(message):
                encoded = message[offset:offset + size]
                if encoded[-1] or b'\0' in encoded[:-1]:
                    raise ValueError('invalid TCC string')
                value = encoded[:-1]
                offset += (size + 3) & -4
            else:
                raise ValueError('invalid TCC value')
        else:
            raise ValueError('unsupported TCC value')
        result[key] = value
    if offset != len(message):
        raise ValueError('trailing TCC request bytes')
    return result


class GuestPhotoPrivacy:
    def __init__(self, port, *, assetsd=False):
        self.port = port
        self.channels = {}
        self.assetsd = assetsd

    @staticmethod
    def reply(message, trace):
        allowed = read_preflight(message) == PHOTO_PREFLIGHT
        if allowed:
            trace('TCC authorized the stock guest process to access its virtual photo library')
        result = b'result\0\0' + struct.pack('<2I', XPC_BOOL, int(allowed))
        header = XPC_OBJECT_HEADER.pack(XPC_MAGIC, XPC_VERSION, XPC_DICTIONARY, len(result) + 4, 1)
        return header + result
