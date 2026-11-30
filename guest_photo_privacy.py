"""Serve signed iOS 6 photo and address book preflights in the isolated guest."""
import hashlib
import plistlib
import struct

from guest_installation import XPC_DICTIONARY, XPC_MAGIC, XPC_OBJECT_HEADER, XPC_VERSION


TCC_SERVICE = b'com.apple.tccd'
XPC_REPLY = 0x20000000
XPC_NULL = 0x1000
XPC_BOOL = 0x2000
XPC_STRING = 0x9000
ASSETSD_PATH = '/System/Library/Frameworks/AssetsLibrary.framework/Support/assetsd'
ASSETSD_PROCESS = ASSETSD_PATH.encode('ascii') + b'\0'
PHOTOS_PATH = '/Applications/MobileSlideShow.app/MobileSlideShow'
PHOTOS_PROCESS = PHOTOS_PATH.encode('ascii') + b'\0'
CAMERA_PATH = '/Applications/Camera.app/Camera'
CAMERA_PROCESS = CAMERA_PATH.encode('ascii') + b'\0'
PHOTOS_DATABASE = '/var/mobile/Media/PhotoData/Photos.sqlite'
SANDBOX_CHECK = struct.Struct('<Qq4Q')
PHOTOS_SERVICE = b'kTCCServicePhotos'
ADDRESS_BOOK_SERVICE = b'kTCCServiceAddressBook'
PHOTO_PREFLIGHT = {
    b'function': b'TCCAccessRequest',
    b'preflight': True,
    b'service': PHOTOS_SERVICE,
    b'target_token': None,
}
# These original iPhone3,1 10A403 images carry Apple's kTCCServicePhotos entitlement.
PHOTOS_EXECUTABLES = {
    PHOTOS_PROCESS: '0f8ee34d952491514437b7463a9d3410f065ece26ad954a831fb7dc5fc53db2f',
    ASSETSD_PROCESS: 'fe35def5396b0d4883300f0e8a75bc45af266b5848b9e627a8f6f733380ccf7d',
    CAMERA_PROCESS: '8c006a0c5fa70f72c1a50776a322115ed763c1fb7b0f0af38ef14cc767f45e8d',
}
SETTINGS_PHOTOS_PROCESS = b'/Applications/Preferences.app/Preferences\0'
SETTINGS_PHOTOS_DIGEST = '099154cdbc65d7b7f590400fe451ae5652bb5fd036329351e87d9d0370156e06'
ADDRESS_BOOK_EXECUTABLES = {
    b'/System/Library/Frameworks/AddressBook.framework/Support/ABDatabaseDoctor\0':
        '490b719fa3367994da9a6641d5dda2413acd2a375edab49ccec817900272ecad',
    b'/System/Library/CoreServices/SpringBoard.app/SpringBoard\0':
        '2d4681440248d5f916e0c95ce8c517921f22c54b75c2d6c0ea9d9a1d0c1f4a8e',
}


# Apps of the firmware whose whole purpose is the address book. They are recognised by where
# they are installed; the caller checks that the image really is the firmware's own file.
ADDRESS_BOOK_APPLICATIONS = frozenset(path.encode('ascii') + b'\0' for path in (
    '/Applications/Contacts~iphone.app/Contacts~iphone',
    '/Applications/MobilePhone.app/MobilePhone',
    '/Applications/MobileSMS.app/MobileSMS',
    '/Applications/MobileMail.app/MobileMail',
))


def guest_privacy_service(path, image):
    if path == SETTINGS_PHOTOS_PROCESS and hashlib.sha256(image).hexdigest() == SETTINGS_PHOTOS_DIGEST:
        return PHOTOS_SERVICE
    for service, executables in ((PHOTOS_SERVICE, PHOTOS_EXECUTABLES), (ADDRESS_BOOK_SERVICE, ADDRESS_BOOK_EXECUTABLES)):
        if (expected := executables.get(path)) is not None and hashlib.sha256(image).hexdigest() == expected:
            return service
    return None


def signed_entitlements(image):
    """The entitlements in a 32-bit Mach-O's code signature, or an empty dictionary."""
    if image[:4] != b'\xce\xfa\xed\xfe' or len(image) < 28:
        return {}
    count, = struct.unpack_from('<I', image, 16)
    offset = 28
    for _ in range(min(count, 512)):
        if offset + 8 > len(image):
            break
        command, size = struct.unpack_from('<2I', image, offset)
        if command == 0x1d and offset + 16 <= len(image):  # LC_CODE_SIGNATURE
            start, length = struct.unpack_from('<2I', image, offset + 8)
            blob = image[start:start + length]
            if len(blob) < 12:
                return {}
            _, _, entries = struct.unpack_from('>3I', blob)
            for index in range(min(entries, 64)):
                if 12 + 8 * index + 8 > len(blob):
                    break
                _, place = struct.unpack_from('>2I', blob, 12 + 8 * index)
                if place + 8 > len(blob):
                    continue
                magic, size = struct.unpack_from('>2I', blob, place)
                if magic == 0xfade7171:  # embedded entitlements
                    try:
                        entitlements = plistlib.loads(blob[place + 8:place + size])
                    except (ValueError, plistlib.InvalidFileException):
                        return {}
                    return entitlements if isinstance(entitlements, dict) else {}
        if size < 8:
            break
        offset += size
    return {}


# Programs of the firmware itself; an imported app must not grant itself Apple's private entitlements.
FIRMWARE_PROGRAMS = (b'/Applications/', b'/System/', b'/usr/')


def entitled_services(path, image):
    """The privacy services a firmware program may use without asking, as on the device: Apple's own
    apps carry com.apple.private.tcc.allow in their signature (Maps: the address book and photos)."""
    if not path.startswith(FIRMWARE_PROGRAMS):
        return frozenset()
    allowed = signed_entitlements(image).get('com.apple.private.tcc.allow', ())
    if not isinstance(allowed, list):
        return frozenset()
    return frozenset(service.encode('ascii') for service in allowed
                     if isinstance(service, str) and service.startswith('kTCCService') and service.isascii())


def photos_database_write_result(request, address, pid, cstring):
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
    def __init__(self, port, *, service=PHOTOS_SERVICE, database_writer=False, services=None):
        self.port = port
        self.channels = {}
        self.services = frozenset(services) if services else frozenset((service,))
        self.database_writer = database_writer and PHOTOS_SERVICE in self.services

    def reply(self, message, trace):
        request = read_preflight(message)
        service = request.get(b'service')
        allowed = service in self.services and {**request, b'service': None} == {**PHOTO_PREFLIGHT, b'service': None}
        if allowed:
            trace(f'TCC authorized the stock guest preflight for {service.decode()}')
        result = b'result\0\0' + struct.pack('<2I', XPC_BOOL, int(allowed))
        header = XPC_OBJECT_HEADER.pack(XPC_MAGIC, XPC_VERSION, XPC_DICTIONARY, len(result) + 4, 1)
        return header + result
