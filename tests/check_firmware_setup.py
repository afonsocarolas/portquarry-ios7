"""Check the IPSW reader against a small encrypted HFSX image made with the macOS disk tools."""
import ctypes
import hashlib
import hmac
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import firmware_setup  # noqa: E402
from firmware_image import _common_crypto  # noqa: E402

KEY = bytes(range(1, 37))
BLOCK = 4096


def run(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def populate(root):
    """Files of every kind the reader handles."""
    (root / 'System/Library/CoreServices').mkdir(parents=True)
    (root / 'System/Library/CoreServices/SystemVersion.plist').write_text('<plist/>')
    (root / 'usr/bin').mkdir(parents=True)
    (root / 'usr/bin/tool').write_bytes(os.urandom(300_000))
    os.chmod(root / 'usr/bin/tool', 0o755)
    (root / 'usr/standalone').mkdir()
    (root / 'usr/standalone/update').write_bytes(b'left out of a trimmed installation')
    (root / 'System/Library/TextInput/TextInput_en.bundle').mkdir(parents=True)
    (root / 'System/Library/TextInput/TextInput_en.bundle/Info.plist').write_text('english')
    (root / 'System/Library/TextInput/TextInput_ja.bundle').mkdir(parents=True)
    (root / 'System/Library/TextInput/TextInput_ja.bundle/Info.plist').write_text('japanese')
    (root / 'empty').write_bytes(b'')
    (root / 'private/etc').mkdir(parents=True)
    (root / 'private/etc/hosts').write_text('127.0.0.1 localhost\n')
    os.symlink('private/etc', root / 'etc')
    os.link(root / 'usr/bin/tool', root / 'usr/bin/alias')
    # Sparse on purpose: long runs of zeroes become zero chunks in the image.
    with open(root / 'sparse', 'wb') as output:
        output.write(b'head')
        output.seek(3_000_000)
        output.write(b'tail')
    for path in sorted(root.rglob('*'), reverse=True):
        os.utime(path, (1_347_000_000, 1_347_000_000), follow_symlinks=False)


LARGE = ''.join(f'"key {n}" = "value {n}";\n' for n in range(40_000)).encode()
SMALL = b'"key" = "value";\n' * 8
COMPRESSED = {'small.strings': SMALL, 'large.strings': LARGE, 'stored': b'x', 'plain': os.urandom(40)}


def compressed(root):
    """Files that the file system stores compressed, the way the iOS 6 image does: zlib, inline or in the resource fork.

    The attributes are written by hand because current macOS tools pick a newer algorithm.
    """
    system = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
    system.setxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
    system.chflags.argtypes = [ctypes.c_char_p, ctypes.c_uint32]

    def store(name, kind, attribute, resource=None):
        path = os.fsencode(root / 'compressed' / name)
        open(path, 'wb').close()
        content = COMPRESSED[name]
        header = struct.pack('<4sIQ', b'fpmc', kind, len(content))
        # XATTR_SHOWCOMPRESSION lets a program touch the attributes the kernel normally hides.
        if resource is not None:
            assert system.setxattr(path, b'com.apple.ResourceFork', resource, len(resource), 0, 0x20) == 0, ctypes.get_errno()
        assert system.setxattr(path, b'com.apple.decmpfs', header + attribute, 16 + len(attribute), 0, 0x20) == 0, ctypes.get_errno()
        assert system.chflags(path, 0x20) == 0, ctypes.get_errno()  # UF_COMPRESSED
        os.utime(path, (1_347_000_000, 1_347_000_000))
        assert Path(os.fsdecode(path)).read_bytes() == content, f'the kernel reads {name} differently'

    (root / 'compressed').mkdir()
    store('plain', 1, COMPRESSED['plain'])
    store('small.strings', 3, zlib.compress(SMALL))
    store('stored', 3, b'\xff' + COMPRESSED['stored'])
    blocks = [zlib.compress(LARGE[offset:offset + 65536]) for offset in range(0, len(LARGE), 65536)]
    table = struct.pack('<I', len(blocks))
    offset = 4 + 8 * len(blocks)
    for block in blocks:
        table += struct.pack('<II', offset, len(block))
        offset += len(block)
    data = table + b''.join(blocks)
    trailer = bytes(24) + bytes.fromhex('001c0032 0000 636d7066 0000000a 0001ffff 00000000 00000000'.replace(' ', ''))
    resource = struct.pack('>IIII', 0x100, 0x104 + len(data), 4 + len(data), len(trailer)).ljust(0x100, b'\0')
    resource += struct.pack('>I', len(data)) + data + trailer
    store('large.strings', 4, b'', resource)


def encrypt(image, output):
    """Wrap a disk image the way a restore IPSW wraps its root file system."""
    crypt = _common_crypto()
    data = image.read_bytes()
    padded = data + bytes(-len(data) % BLOCK)
    result = bytearray()
    moved = ctypes.c_size_t()
    for number in range(len(padded) // BLOCK):
        vector = hmac.digest(KEY[16:], struct.pack('>I', number), 'sha1')[:16]
        buffer = ctypes.create_string_buffer(BLOCK)
        # kCCEncrypt, kCCAlgorithmAES, no options: CBC without padding
        assert crypt(0, 0, 0, KEY[:16], 16, vector, padded[number * BLOCK:(number + 1) * BLOCK], BLOCK,
                     buffer, BLOCK, ctypes.byref(moved)) == 0
        result += buffer.raw
    start = 8192
    header = bytearray(start)
    header[:8] = b'encrcdsa'
    struct.pack_into('>IQQ', header, 52, BLOCK, len(data), start)
    output.write_bytes(bytes(header) + bytes(result))


def tree(root):
    found = {}
    for path in sorted(root.rglob('*')):
        name = str(path.relative_to(root))
        info = path.lstat()
        if path.is_symlink():
            found[name] = ('link', os.readlink(path))
        elif path.is_dir():
            found[name] = ('folder', int(info.st_mtime))
        else:
            found[name] = ('file', hashlib.sha1(path.read_bytes()).hexdigest(), info.st_mode & 0o111, int(info.st_mtime))
    return found


with tempfile.TemporaryDirectory(prefix='portquarry-check-') as scratch:
    scratch = Path(scratch)
    writable = scratch / 'writable.dmg'
    run('hdiutil', 'create', '-size', '24m', '-fs', 'HFSX', '-layout', 'SPUD', '-volname', 'Root', str(writable))
    mount = scratch / 'mount'
    mount.mkdir()
    run('hdiutil', 'attach', '-nobrowse', '-owners', 'on', '-mountpoint', str(mount), str(writable))
    try:
        populate(mount)
        compressed(mount)
        for junk in ('.fseventsd', '.Trashes', '.Spotlight-V100'):
            shutil.rmtree(mount / junk, ignore_errors=True)
        expected = tree(mount)
    finally:
        run('hdiutil', 'detach', '-force', str(mount))
    packed = scratch / 'packed.dmg'
    run('hdiutil', 'convert', str(writable), '-format', 'UDZO', '-o', str(packed))
    wrapped = scratch / 'wrapped.dmg'
    encrypt(packed, wrapped)
    ipsw = scratch / 'Test_Restore.ipsw'
    with zipfile.ZipFile(ipsw, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('BuildManifest.plist', '<plist/>')
        archive.writestr('small.dmg', b'ramdisk')
        archive.write(wrapped, 'root.dmg')
    firmware = firmware_setup.Firmware('Test', 'iPhone3,1', 'TEST', '', hashlib.sha1(ipsw.read_bytes()).hexdigest(),
                                       ipsw.stat().st_size)

    stages = []
    full = scratch / 'full'
    firmware_setup.install(str(ipsw), KEY, str(full), firmware=firmware, full=True, scratch=str(scratch),
                           progress=lambda stage, done, total: stages.append((stage, done, total)))
    found = tree(full)
    for junk in [name for name in found if name.split('/')[0] in ('.fseventsd', '.Trashes', '.Spotlight-V100')]:
        del found[junk]
    assert found.keys() == expected.keys(), sorted(found.keys() ^ expected.keys())
    for name, value in expected.items():
        if value[0] == 'folder':
            continue  # the mounted volume updates folder times as files are added
        assert found[name] == value, (name, found[name], value)
    for name, content in COMPRESSED.items():
        assert (full / 'compressed' / name).read_bytes() == content, name
    assert found['etc'] == ('link', 'private/etc')
    assert found['usr/bin/alias'][:3] == found['usr/bin/tool'][:3] and found['usr/bin/tool'][2] == 0o111
    assert [stage for stage, _, _ in stages if stage] and {stage for stage, _, _ in stages} == {'verify', 'decrypt', 'unpack'}
    for stage in ('verify', 'decrypt', 'unpack'):
        last = [(done, total) for name, done, total in stages if name == stage][-1]
        assert last[0] == last[1], (stage, last)
    assert not (scratch / 'full.partial').exists() and not list(scratch.glob('portquarry-image-*'))

    trimmed = scratch / 'trimmed'
    firmware_setup.install(str(ipsw), KEY, str(trimmed), firmware=firmware, scratch=str(scratch))
    kept = tree(trimmed)
    assert 'usr/standalone' not in kept and 'usr/standalone/update' not in kept
    assert 'System/Library/TextInput/TextInput_ja.bundle' not in kept
    assert 'System/Library/TextInput/TextInput_en.bundle/Info.plist' in kept and 'usr/bin/tool' in kept

    # A wrong key, a damaged download and a wrong size are all refused, and nothing is left behind.
    for label, arguments in (
        ('key', dict(key=bytes(36), firmware=firmware)),
        ('checksum', dict(key=KEY, firmware=firmware_setup.Firmware('Test', 'iPhone3,1', 'TEST', '', '0' * 40, firmware.size))),
        ('size', dict(key=KEY, firmware=firmware_setup.Firmware('Test', 'iPhone3,1', 'TEST', '', firmware.sha1, 1))),
    ):
        target = scratch / f'refused-{label}'
        try:
            firmware_setup.install(str(ipsw), arguments['key'], str(target), firmware=arguments['firmware'], scratch=str(scratch))
        except ValueError:
            pass
        else:
            raise AssertionError(f'a wrong {label} was accepted')
        assert not target.exists() and not list(scratch.glob('portquarry-image-*')), label

listing = '{"keys": [{"image": "AppleLogo", "key": "00"}, {"image": "RootFileSystem", "key": "%s"}]}' % KEY.hex()
assert firmware_setup.root_key_from_listing(listing) == KEY
for bad in ('{"keys": []}', '{"keys": [{"image": "RootFileSystem", "key": "abcd"}]}'):
    try:
        firmware_setup.root_key_from_listing(bad)
    except ValueError:
        pass
    else:
        raise AssertionError('a listing without a usable key was accepted')
assert firmware_setup.essential('System/Library/Frameworks/UIKit.framework/UIKit')
assert not firmware_setup.essential('usr/standalone/firmware/x')
print('PASS: an encrypted HFSX image inside an IPSW unpacks to the same files, and bad input is refused')
