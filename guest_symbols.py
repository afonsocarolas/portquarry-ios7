"""Find exported symbols of the dylibs inside a dyld shared cache."""
import struct

LC_SEGMENT, LC_SYMTAB = 0x1, 0x2
N_EXT, N_TYPE, N_SECT, N_ARM_THUMB_DEF = 0x01, 0x0e, 0x0e, 0x0008


class CacheSymbols:
    def __init__(self, path):
        self.cache = open(path, 'rb')
        header = self.cache.read(32)
        mapping_offset, mapping_count, image_offset, image_count = struct.unpack_from('<4I', header, 16)
        self.cache.seek(mapping_offset)
        self.mappings = [struct.unpack('<QQQII', self.cache.read(32))[:3] for _ in range(mapping_count)]
        self.cache.seek(image_offset)
        records = self.cache.read(32 * image_count)
        self.images = {}
        for index in range(image_count):
            address, _, _, path_offset, _ = struct.unpack_from('<QQQII', records, 32 * index)
            self.cache.seek(path_offset)
            name = self.cache.read(256).split(b'\0')[0].decode()
            self.images[name.rsplit('/', 1)[-1]] = address
        self.tables = {}

    def close(self):
        self.cache.close()

    def read(self, address, size):
        for start, length, offset in self.mappings:
            if start <= address < start + length:
                self.cache.seek(offset + address - start)
                return self.cache.read(size)
        raise ValueError(f'0x{address:x} is outside the shared cache')

    def table(self, image):
        if image not in self.tables:
            base = self.images[image]
            _, _, _, _, command_count, command_size, _ = struct.unpack('<7I', self.read(base, 28))
            commands = self.read(base + 28, command_size)
            offset, symbols = 0, {}
            for _ in range(command_count):
                command, size = struct.unpack_from('<2I', commands, offset)
                if command == LC_SYMTAB:
                    symbol_offset, count, string_offset, string_size = struct.unpack_from('<4I', commands, offset + 8)
                    self.cache.seek(string_offset)
                    strings = self.cache.read(string_size)
                    self.cache.seek(symbol_offset)
                    entries = self.cache.read(12 * count)
                    for index in range(count):
                        name, kind, _, description, value = struct.unpack_from('<IBBHI', entries, 12 * index)
                        if kind & N_TYPE == N_SECT and kind & N_EXT:
                            end = strings.index(b'\0', name)
                            symbols[strings[name:end].decode()] = value | bool(description & N_ARM_THUMB_DEF)
                offset += size
            self.tables[image] = symbols
        return self.tables[image]

    def address(self, image, symbol):
        """The address to call, with bit 0 set for Thumb code."""
        try:
            return self.table(image)[symbol]
        except KeyError:
            raise ValueError(f'{image} does not export {symbol}') from None
