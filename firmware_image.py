"""Read an iPhone root file system straight out of a restore IPSW.

Three layers sit on top of one another, each offering `size` and `pread`:

* `EncryptedImage` decrypts the FileVault-style wrapper around the disk image.
* `DiskImage` expands the UDIF blocks of the image's HFS partition.
* `Volume` walks the HFS Plus catalog and extracts files.

Nothing here needs macOS tools, so the same code runs inside the iOS app.
"""
import bisect
import ctypes
import hmac
import os
import plistlib
import stat
import struct
import zipfile
import zlib
from collections import OrderedDict

SECTOR = 512
HFS_EPOCH = 2082844800
CHUNK_ZERO, CHUNK_RAW, CHUNK_IGNORE, CHUNK_ZLIB, CHUNK_END = 0, 1, 2, 0x80000005, 0xffffffff


def _common_crypto():
    library = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
    function = library.CCCrypt
    function.restype = ctypes.c_int
    function.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t,
                         ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
                         ctypes.POINTER(ctypes.c_size_t)]
    return function


_CCCrypt = None


def aes_ecb_decrypt(key, data):
    """AES decryption of whole blocks without chaining, through the system's CommonCrypto."""
    global _CCCrypt
    if _CCCrypt is None:
        _CCCrypt = _common_crypto()
    output = ctypes.create_string_buffer(len(data))
    moved = ctypes.c_size_t()
    # kCCDecrypt, kCCAlgorithmAES, kCCOptionECBMode
    status = _CCCrypt(1, 0, 2, key, len(key), None, data, len(data), output, len(data), ctypes.byref(moved))
    if status or moved.value != len(data):
        raise ValueError(f'AES decryption failed with status {status}')
    return output.raw


class FileSlice:
    """A byte range of an open file."""

    def __init__(self, descriptor, offset, size):
        self.descriptor, self.offset, self.size = descriptor, offset, size

    def pread(self, offset, size):
        size = max(0, min(size, self.size - offset))
        data = os.pread(self.descriptor, size, self.offset + offset)
        if len(data) != size:
            raise ValueError('truncated firmware file')
        return data


class EncryptedImage:
    """An `encrcdsa` version 2 image: AES-128-CBC per block, each IV an HMAC-SHA1 of the block number."""

    def __init__(self, source, key):
        if len(key) != 36:
            raise ValueError('the root file system key must be 36 bytes')
        header = source.pread(0, 72)
        if header[:8] != b'encrcdsa':
            raise ValueError('unexpected root image header')
        self.block, self.size, self.start = struct.unpack_from('>IQQ', header, 52)
        if self.block % 16 or not 512 <= self.block <= 65536 or self.size < 512 or self.start < 72:
            raise ValueError('unexpected root image block metadata')
        self.source = source
        self.aes_key, self.hmac_key = key[:16], key[16:]
        if self.pread(self.size - 512, 4) != b'koly':
            raise ValueError('the root file system key does not match this image')

    def pread(self, offset, size):
        size = max(0, min(size, self.size - offset))
        if not size:
            return b''
        first = offset // self.block
        last = (offset + size - 1) // self.block
        encrypted = self.source.pread(self.start + first * self.block, (last - first + 1) * self.block)
        skip = offset - first * self.block
        return self.decrypt(encrypted, first)[skip:skip + size]

    def decrypt(self, encrypted, first):
        """Decrypt whole image blocks, the first of which has number `first`."""
        plain = aes_ecb_decrypt(self.aes_key, encrypted)
        # CBC: every decrypted AES block is combined with the ciphertext block before it,
        # and the first one of each image block with that block's own IV.
        previous = bytearray(len(encrypted))
        previous[16:] = encrypted[:-16]
        for index in range(len(encrypted) // self.block):
            position = index * self.block
            previous[position:position + 16] = hmac.digest(self.hmac_key, struct.pack('>I', first + index), 'sha1')[:16]
        mixed = int.from_bytes(plain, 'little') ^ int.from_bytes(previous, 'little')
        return mixed.to_bytes(len(plain), 'little')


class DiskImage:
    """The HFS partition of a UDIF image, expanded on demand."""

    def __init__(self, source, cache=24):
        trailer = source.pread(source.size - 512, 512)
        if trailer[:4] != b'koly':
            raise ValueError('not a UDIF disk image')
        data_offset, = struct.unpack_from('>Q', trailer, 24)
        xml_offset, xml_length = struct.unpack_from('>QQ', trailer, 216)
        if not 0 < xml_length <= 16 * 1024 * 1024:
            raise ValueError('unexpected UDIF property list')
        properties = plistlib.loads(source.pread(xml_offset, xml_length))
        partition = next((entry for entry in properties['resource-fork']['blkx'] if 'Apple_HFS' in entry.get('Name', '')), None)
        if partition is None:
            raise ValueError('the disk image has no HFS partition')
        table = partition['Data']
        if table[:4] != b'mish':
            raise ValueError('unexpected UDIF block table')
        _, sectors, table_data_offset = struct.unpack_from('>QQQ', table, 8)
        count, = struct.unpack_from('>I', table, 200)
        self.chunks = []
        for index in range(count):
            kind, _, start, length, offset, compressed = struct.unpack_from('>IIQQQQ', table, 204 + 40 * index)
            if kind == CHUNK_END:
                break
            if kind not in (CHUNK_ZERO, CHUNK_RAW, CHUNK_IGNORE, CHUNK_ZLIB):
                raise ValueError(f'unsupported UDIF block type 0x{kind:x}')
            self.chunks.append((start * SECTOR, length * SECTOR, kind, data_offset + table_data_offset + offset, compressed))
        self.starts = [chunk[0] for chunk in self.chunks]
        self.size = sectors * SECTOR
        self.source = source
        self.cache = OrderedDict()
        self.cache_limit = cache

    def _chunk(self, index):
        data = self.cache.get(index)
        if data is not None:
            self.cache.move_to_end(index)
            return data
        _, length, kind, offset, compressed = self.chunks[index]
        if kind == CHUNK_ZLIB:
            data = zlib.decompress(self.source.pread(offset, compressed))
        elif kind == CHUNK_RAW:
            data = self.source.pread(offset, compressed)
        else:
            data = bytes(length)
        if len(data) != length:
            raise ValueError('a UDIF block has the wrong size')
        self.cache[index] = data
        if len(self.cache) > self.cache_limit:
            self.cache.popitem(last=False)
        return data

    def pread(self, offset, size):
        size = max(0, min(size, self.size - offset))
        parts = []
        while size:
            index = bisect.bisect_right(self.starts, offset) - 1
            start, length = self.chunks[index][:2]
            if not start <= offset < start + length:
                raise ValueError('a read falls outside the UDIF block table')
            part = self._chunk(index)[offset - start:offset - start + size]
            parts.append(part)
            offset += len(part)
            size -= len(part)
        return parts[0] if len(parts) == 1 else b''.join(parts)


class Fork:
    def __init__(self, volume, file_id, kind, record):
        self.size, _, _ = struct.unpack_from('>QII', record, 0)
        self.extents = [pair for pair in struct.iter_unpack('>II', record[16:80]) if pair[1]]
        blocks = sum(count for _, count in self.extents)
        needed = -(-self.size // volume.block)
        # More than eight extents continue in the extents overflow file.
        while blocks < needed:
            more = volume.overflow.get((file_id, kind, blocks))
            if more is None:
                raise ValueError(f'file {file_id} is missing extents')
            self.extents.extend(more)
            blocks += sum(count for _, count in more)
        self.volume = volume

    def chunks(self, limit=8 * 1024 * 1024):
        remaining = self.size
        for start, count in self.extents:
            offset = start * self.volume.block
            length = min(count * self.volume.block, remaining)
            while length > 0:
                step = min(length, limit)
                yield self.volume.source.pread(offset, step)
                offset += step
                length -= step
                remaining -= step
            if remaining <= 0:
                return

    def read(self):
        return b''.join(self.chunks())


def _leaf_records(tree):
    """Yield `(key, data)` for every record in the leaves of a B-tree held in memory."""
    node_size, = struct.unpack_from('>H', tree, 14 + 18)
    node, = struct.unpack_from('>I', tree, 14 + 10)  # first leaf
    while node:
        base = node * node_size
        forward, _, kind, _, records = struct.unpack_from('>IIbBH', tree, base)
        if kind != -1:
            raise ValueError('expected a B-tree leaf node')
        offsets = struct.unpack_from(f'>{records + 1}H', tree, base + node_size - 2 * (records + 1))[::-1]
        for index in range(records):
            start = base + offsets[index]
            key_length, = struct.unpack_from('>H', tree, start)
            data = start + 2 + key_length + (key_length & 1)
            yield tree[start + 2:start + 2 + key_length], tree[data:base + offsets[index + 1]]
        node = forward


class Compressed:
    """A file stored with HFS compression: its bytes live in an attribute or the resource fork."""

    def __init__(self, attribute, resource):
        magic, self.kind, self.size = struct.unpack_from('<4sIQ', attribute, 0)
        if magic != b'fpmc':
            raise ValueError('unexpected compression attribute')
        self.inline = attribute[16:]
        self.resource = resource

    @staticmethod
    def _expand(block):
        # A leading 0xFF byte (low nibble 0xF) marks a block that was stored as is.
        return block[1:] if block[:1] and block[0] & 0x0f == 0x0f else zlib.decompress(block)

    def chunks(self):
        if self.kind == 1:
            yield self.inline[:self.size]
        elif self.kind == 3:
            yield self._expand(self.inline)
        elif self.kind == 4:
            data = self.resource.read()
            start, = struct.unpack_from('>I', data, 0)
            count, = struct.unpack_from('<I', data, start + 4)
            for index in range(count):
                offset, length = struct.unpack_from('<II', data, start + 8 + 8 * index)
                yield self._expand(data[start + 4 + offset:start + 4 + offset + length])
        else:
            raise ValueError(f'unsupported HFS compression type {self.kind}')

    def read(self):
        return b''.join(self.chunks())


class Entry:
    __slots__ = ('identifier', 'parent', 'name', 'mode', 'folder', 'fork', 'modified')

    def __init__(self, identifier, parent, name, mode, folder, fork=None, modified=0):
        self.identifier, self.parent, self.name, self.mode = identifier, parent, name, mode
        self.folder, self.fork, self.modified = folder, fork, modified


class Volume:
    """An HFS Plus (or case-sensitive HFSX) volume."""

    def __init__(self, source):
        header = source.pread(1024, 512)
        if header[:2] not in (b'H+', b'HX'):
            raise ValueError('the partition is not HFS Plus')
        self.block, = struct.unpack_from('>I', header, 40)
        self.source = source
        self.overflow = {}
        extents = Fork(self, 3, 0, header[192:272]).read()
        for key, data in _leaf_records(extents):
            kind, _, file_id, start = struct.unpack('>BBII', key)
            self.overflow[(file_id, kind, start)] = [pair for pair in struct.iter_unpack('>II', data[:64]) if pair[1]]
        catalog = Fork(self, 4, 0, header[272:352]).read()
        compression = {}
        attributes = Fork(self, 8, 0, header[352:432])
        if attributes.size:
            for key, data in _leaf_records(attributes.read()):
                file_id, _, length = struct.unpack_from('>IIH', key, 2)
                if key[12:12 + 2 * length].decode('utf-16-be') == 'com.apple.decmpfs' and data[:4] == b'\x00\x00\x00\x10':
                    size, = struct.unpack_from('>I', data, 12)
                    compression[file_id] = data[16:16 + size]
        self.entries = {}
        self.children = {}
        hard_links = {}
        for key, data in _leaf_records(catalog):
            parent, length = struct.unpack_from('>IH', key, 0)
            kind, = struct.unpack_from('>h', data, 0)
            if kind not in (1, 2):
                continue
            # On disk a slash in a name is what POSIX shows as a colon.
            name = key[6:6 + 2 * length].decode('utf-16-be').replace('/', ':')
            identifier, = struct.unpack_from('>I', data, 8)
            mode, special = struct.unpack_from('>HI', data, 42)
            # HFS Plus counts seconds from 1904; guests compare modification times with caches.
            modified = max(struct.unpack_from('>I', data, 16)[0] - HFS_EPOCH, 0)
            if kind == 1:
                entry = Entry(identifier, parent, name, mode, True, modified=modified)
            else:
                entry = Entry(identifier, parent, name, mode, False, Fork(self, identifier, 0, data[88:168]), modified)
                if identifier in compression:
                    entry.fork = Compressed(compression[identifier], Fork(self, identifier, 0xff, data[168:248]))
                if data[48:56] == b'hlnkhfs+':
                    hard_links[identifier] = special
            self.entries[identifier] = entry
            self.children.setdefault(parent, []).append(entry)
        # Hard links are stubs that point at "iNode<number>" files in a private folder.
        private = next((entry for entry in self.children.get(2, ()) if entry.folder and 'HFS+ Private Data' in entry.name), None)
        inodes = {entry.name: entry for entry in self.children.get(private.identifier, ())} if private else {}
        for identifier, number in hard_links.items():
            target = inodes.get(f'iNode{number}')
            if target is not None:
                self.entries[identifier].fork = target.fork
                self.entries[identifier].mode = target.mode
                self.entries[identifier].modified = target.modified
        self.private = private.identifier if private else None

    def walk(self, parent=2, prefix=''):
        """Yield `(path, entry)` for everything under a folder, parents before children."""
        for entry in sorted(self.children.get(parent, ()), key=lambda item: item.name):
            if entry.identifier == self.private or entry.name.startswith(('\x00', '.journal', '.HFS+ Private')):
                continue
            path = f'{prefix}{entry.name}'
            yield path, entry
            if entry.folder:
                yield from self.walk(entry.identifier, path + '/')

    def extract(self, destination, *, keep=None, progress=None):
        """Write the volume's files under `destination`. `keep(path, entry)` may veto an entry."""
        selected = [(path, entry) for path, entry in self.walk() if keep is None or keep(path, entry)]
        total = sum(entry.fork.size for _, entry in selected if not entry.folder) or 1
        done = 0
        folders = []
        for path, entry in selected:
            target = os.path.join(destination, path)
            if entry.folder:
                os.makedirs(target, exist_ok=True)
                os.chmod(target, (entry.mode & 0o777) | 0o700)
                folders.append((target, entry.modified))
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if stat.S_ISLNK(entry.mode):
                if os.path.lexists(target):
                    os.unlink(target)
                os.symlink(os.fsdecode(entry.fork.read()), target)
            elif stat.S_ISREG(entry.mode) or not stat.S_IFMT(entry.mode):
                with open(target, 'wb') as output:
                    for chunk in entry.fork.chunks():
                        output.write(chunk)
                os.chmod(target, (entry.mode & 0o777) | 0o600)
            os.utime(target, (entry.modified, entry.modified), follow_symlinks=False)
            done += entry.fork.size
            if progress is not None:
                progress(done, total)
        # Writing children touched their folders, so folder times go last, deepest first.
        for target, modified in reversed(folders):
            os.utime(target, (modified, modified))
        return len(selected)


def decrypt_root(ipsw, key, output, progress=None):
    """Write the decrypted root disk image from a restore IPSW to `output`.

    The image is deflated inside the IPSW, so it is inflated and decrypted in one pass.
    """
    if len(key) != 36:
        raise ValueError('the root file system key must be 36 bytes')
    with zipfile.ZipFile(ipsw) as archive:
        images = [info for info in archive.infolist() if info.filename.endswith('.dmg')]
        if not images:
            raise ValueError('the IPSW holds no disk image')
        member = max(images, key=lambda info: info.file_size)  # the root file system is the largest
        with archive.open(member) as source, open(output, 'wb') as result:
            header = source.read(72)
            if header[:8] != b'encrcdsa':
                raise ValueError('unexpected root image header')
            block, size, start = struct.unpack_from('>IQQ', header, 52)
            if block % 16 or not 512 <= block <= 65536 or size < 512 or start < 72:
                raise ValueError('unexpected root image block metadata')
            source.read(start - 72)
            image = EncryptedImage.__new__(EncryptedImage)
            image.block, image.aes_key, image.hmac_key = block, key[:16], key[16:]
            step = block * (1024 * 1024 // block)
            written = 0
            tail = b''
            while written < size:
                encrypted = source.read(min(step, -(-(size - written) // block) * block))
                if not encrypted or len(encrypted) % block:
                    raise ValueError('truncated root image')
                plain = image.decrypt(encrypted, written // block)[:size - written]
                result.write(plain)
                written += len(plain)
                tail = (tail + plain)[-512:]
                if progress is not None:
                    progress(written, size)
            if tail[:4] != b'koly':
                raise ValueError('the root file system key does not match this image')


def open_image(path):
    """Open the HFS volume of a decrypted disk image. Returns `(volume, close)`."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        return Volume(DiskImage(FileSlice(descriptor, 0, os.fstat(descriptor).st_size))), lambda: os.close(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
