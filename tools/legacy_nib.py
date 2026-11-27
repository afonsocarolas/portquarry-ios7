"""Convert known modern Interface Builder class records for iOS 5 UIKit."""
from pathlib import Path
import struct
import sys


def convert_nib(nib):
    data = nib.read_bytes()
    if data.startswith(b"bplist00"):  # NSKeyedArchiver is supported by iOS 5.
        return
    if not data.startswith(b"NIBArchive") or len(data) < 50:
        raise ValueError(f"unsupported compiled nib {nib.name}")
    major, coder, objects, offset, _, _, _, _, classes, class_offset = struct.unpack_from(
        "<10I", data, 10,
    )
    if major != 1 or coder not in (9, 10):
        raise ValueError(f"unsupported nib version {major}.{coder} in {nib.name}")

    def read_varint(position):
        value = 0
        for shift in range(0, 35, 7):
            digit = data[position]
            position += 1
            value |= (digit & 0x7f) << shift
            if digit & 0x80:
                return value, position
        raise ValueError(f"invalid nib encoded integer in {nib.name}")

    object_classes = set()
    for _ in range(objects):
        class_index, offset = read_varint(offset)
        object_classes.add(class_index)
        _, offset = read_varint(offset)
        _, offset = read_varint(offset)

    position = class_offset
    entries = []
    for _ in range(classes):
        length, position = read_varint(position)
        count, position = read_varint(position)
        fallback = struct.unpack_from(f"<{count}I", data, position)
        position += 4 * count
        entries.append((data[position:position + length], fallback))
        position += length

    # iOS 5 requires fallback classes to occur before their references.
    # Modern ibtool appends these UIKit classes' AppKit fallbacks. Only the
    # real UIKit classes are needed, and the two appended classes have no objects.
    fallback_names = {b"UIColor\0": b"NSColor\0", b"UIFont\0": b"NSFont\0"}
    names = tuple(name for name, _ in entries)
    while (entries and entries[-1][0] in fallback_names.values()
           and len(entries) - 1 not in object_classes):
        entries.pop()

    converted = bytearray(data[:class_offset])
    struct.pack_into("<I", converted, 14, 9)
    struct.pack_into("<I", converted, 42, len(entries))
    for index, (name, fallback) in enumerate(entries):
        if (name in fallback_names and fallback
                and tuple(names[item] for item in fallback) == (fallback_names[name],)):
            fallback = ()
        if len(name) >= 128 or len(fallback) >= 128 or any(item >= index for item in fallback):
            raise ValueError(f"unexpected nib class entry for {name!r} in {nib.name}")
        converted += bytes((0x80 | len(name), 0x80 | len(fallback)))
        converted += struct.pack(f"<{len(fallback)}I", *fallback)
        converted += name
    nib.write_bytes(converted)


if __name__ == "__main__":
    convert_nib(Path(sys.argv[1]))
