"""Inspect a local iOS application and stage the application bundle from an IPA."""
import plistlib
import re
import shutil
import stat
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from struct import unpack_from
from tempfile import TemporaryDirectory
from xml.parsers.expat import ExpatError
from zipfile import BadZipFile, ZipFile

from macho import HEADER, LC_MAIN, MH_EXECUTE, read_image

MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_BUNDLE_BYTES = 1024 * 1024 * 1024
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_EXECUTABLE_BYTES = 256 * 1024 * 1024
MAX_METADATA_BYTES = 4 * 1024 * 1024
MAX_ENTRIES = 50_000
MAX_ENTRY_PATH = 1024
MAX_ENTRY_DEPTH = 64
SIGNATURE_ALIAS = "CodeResources"
SIGNATURE_RESOURCES = "_CodeSignature/CodeResources"

LC_ENCRYPTION_INFO = 0x21
LC_VERSION_MIN_IPHONEOS = 0x25
LC_ENCRYPTION_INFO_64 = 0x2C
LC_BUILD_VERSION = 0x32
OTHER_OS_COMMANDS = (0x24, 0x2F, 0x30)  # macOS, tvOS, watchOS minimums
PLATFORM_IOS = 2


@dataclass(frozen=True)
class AppBundle:
    path: Path
    info: dict
    executable: Path

    @property
    def identifier(self):
        return self.info['CFBundleIdentifier']

    @property
    def name(self):
        for key in ('CFBundleDisplayName', 'CFBundleName'):
            name = self.info.get(key)
            if isinstance(name, str) and name.strip():
                return name.strip()
        return self.path.stem


def parse_version(version):
    if not isinstance(version, str) or not re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,5}){0,2}', version):
        raise ValueError(f'invalid OS version {version!r}')
    parts = [int(part) for part in version.split('.')]
    return tuple(parts + [0] * (3 - len(parts)))


def check_minimum(minimum, target, source):
    if minimum > target:
        release = '.'.join(map(str, minimum if minimum[2] else minimum[:2]))
        raise ValueError(f'{source} requires iOS {release} or later')


def validate_bundle_files(bundle):
    count = total = 0
    directories = [bundle]
    while directories:
        for entry in directories.pop().iterdir():
            mode = entry.lstat()
            count += 1
            if count > MAX_ENTRIES:
                raise ValueError('application bundle has too many files')
            if (stat.S_ISLNK(mode.st_mode) and entry == bundle / SIGNATURE_ALIAS and
                    entry.readlink() == Path(SIGNATURE_RESOURCES) and
                    entry.resolve() == bundle / SIGNATURE_RESOURCES and entry.is_file()):
                continue  # Legacy iOS bundles use this confined alias for signing metadata.
            if stat.S_ISDIR(mode.st_mode):
                directories.append(entry)
            elif stat.S_ISREG(mode.st_mode):
                total += mode.st_size
                if total > MAX_BUNDLE_BYTES or mode.st_size > MAX_FILE_BYTES:
                    raise ValueError('application bundle exceeds the extraction size limit')
            else:
                raise ValueError(f'application bundle contains a link or unsupported file: {entry.name}')


def validate_image(path, target):
    if path.stat().st_size > MAX_EXECUTABLE_BYTES:
        raise ValueError('application executable is too large')
    image = read_image(path)
    if image.file_type != MH_EXECUTE:
        raise ValueError('expected an ARM application executable')
    image.header_address
    if image.interpreter not in (None, '/usr/lib/dyld'):
        raise ValueError(f'unsupported application dynamic linker: {image.interpreter}')

    _, _, _, _, count, _, _ = HEADER.unpack_from(image.data)
    offset = HEADER.size
    for _ in range(count):
        command, length = unpack_from('<2I', image.data, offset)
        if command in (LC_ENCRYPTION_INFO, LC_ENCRYPTION_INFO_64):
            if length != 20 or command == LC_ENCRYPTION_INFO_64:
                raise ValueError('invalid 32-bit Mach-O encryption command')
        elif command in OTHER_OS_COMMANDS:
            raise ValueError('the application executable targets a platform other than iOS')
        elif command in (LC_VERSION_MIN_IPHONEOS, LC_BUILD_VERSION):
            if command == LC_VERSION_MIN_IPHONEOS:
                if length != 16:
                    raise ValueError('invalid Mach-O minimum OS version command')
                packed, = unpack_from('<I', image.data, offset + 8)
            else:
                if length < 24:
                    raise ValueError('invalid Mach-O build version command')
                platform, packed, _, tools = unpack_from('<4I', image.data, offset + 8)
                if length != 24 + tools * 8:
                    raise ValueError('invalid Mach-O build version command')
                if platform != PLATFORM_IOS:
                    raise ValueError('the application executable targets a platform other than iOS')
            minimum = (packed >> 16, packed >> 8 & 255, packed & 255)
            check_minimum(minimum, target, 'Mach-O')
        elif command == LC_MAIN:
            check_minimum((6, 0, 0), target, 'Mach-O LC_MAIN')
        offset += length

    if image.entry is None:
        raise ValueError('the application executable has no ARM entry point')
    entry = image.entry & ~1
    if not any(segment.protection & 4
               and segment.address <= entry < segment.address + segment.file_size
               for segment in image.segments):
        raise ValueError('application entry point is outside its executable segments')


def inspect_app(path, *, ios_version='5.0'):
    """Validate an existing .app directory without changing its contents."""
    bundle = Path(path).expanduser().resolve(strict=True)
    if bundle.suffix.lower() != '.app' or not bundle.is_dir():
        raise ValueError('expected an iOS .app directory')
    target = parse_version(ios_version)
    validate_bundle_files(bundle)

    metadata = bundle / 'Info.plist'
    if not metadata.is_file() or metadata.stat().st_size > MAX_METADATA_BYTES:
        raise ValueError('application bundle has no usable Info.plist')
    try:
        with metadata.open('rb') as source:
            info = plistlib.load(source)
    except (ValueError, plistlib.InvalidFileException, ExpatError, OverflowError) as error:
        raise ValueError(f'invalid application Info.plist: {error}') from error
    if not isinstance(info, dict):
        raise ValueError('application Info.plist must contain a dictionary')
    if info.get('CFBundlePackageType', 'APPL') != 'APPL':
        raise ValueError('application Info.plist does not describe an app')
    platforms = info.get('CFBundleSupportedPlatforms')
    if platforms is not None and (not isinstance(platforms, list) or 'iPhoneOS' not in platforms):
        raise ValueError('application bundle does not target an iOS device')

    identifier = info.get('CFBundleIdentifier')
    if (not isinstance(identifier, str) or
            not re.fullmatch(r'[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*', identifier)):
        raise ValueError('invalid CFBundleIdentifier')
    name = info.get('CFBundleExecutable')
    if (not isinstance(name, str) or not name or name in ('.', '..') or
            any(character in name for character in ('/', '\\', ':', '\0'))):
        raise ValueError('invalid CFBundleExecutable')
    executable = bundle / name
    if not executable.is_file():
        raise ValueError(f'missing application executable: {name}')

    if 'MinimumOSVersion' in info:
        check_minimum(parse_version(info['MinimumOSVersion']), target, 'Info.plist')
    validate_image(executable, target)
    return AppBundle(bundle, info, executable)


def ipa_bundle(archive, destination):
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES:
        raise ValueError('IPA has too many entries')
    bundles, selected, seen = set(), [], set()
    total = 0
    signature_alias = False
    for entry in entries:
        name = entry.orig_filename
        parts = tuple(name.removesuffix('/').split('/'))
        if (len(name) > MAX_ENTRY_PATH or len(parts) > MAX_ENTRY_DEPTH or
                any(character in name for character in ('\\', ':', '\0')) or
                any(part in ('', '.', '..') for part in parts)):
            raise ValueError(f'unsafe IPA entry path: {name!r}')
        if len(parts) < 2 or parts[0] != 'Payload' or not parts[1].lower().endswith('.app'):
            continue

        bundles.add(parts[1])
        normalized = tuple(unicodedata.normalize('NFC', part).casefold() for part in parts)
        if normalized in seen:
            raise ValueError(f'duplicate IPA entry path: {name!r}')
        seen.add(normalized)
        if entry.flag_bits & 1:
            raise ValueError(f'IPA contains a password-protected file: {name!r}')
        mode = entry.external_attr >> 16
        if (stat.S_ISLNK(mode) and parts[2:] == (SIGNATURE_ALIAS,) and
                entry.file_size == len(SIGNATURE_RESOURCES) and
                archive.read(entry) == SIGNATURE_RESOURCES.encode('ascii')):
            signature_alias = True
            continue
        if stat.S_IFMT(mode) not in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG):
            raise ValueError(f'IPA contains a link or unsupported file: {name!r}')
        total += entry.file_size
        if total > MAX_BUNDLE_BYTES or entry.file_size > MAX_FILE_BYTES:
            raise ValueError('IPA application bundle exceeds the extraction size limit')
        selected.append((entry, parts[1:], mode))

    if len(bundles) != 1:
        raise ValueError('expected one .app bundle under the IPA Payload directory')
    for entry, parts, mode in selected:
        out = destination.joinpath(*parts)
        if entry.is_dir():
            out.mkdir(parents=True, exist_ok=True)
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, out.open('xb') as target:
                shutil.copyfileobj(source, target)
            if mode & 0o111:
                out.chmod(0o700)
    bundle = destination / bundles.pop()
    if signature_alias:
        signature = bundle / SIGNATURE_RESOURCES
        if not signature.is_file():
            raise ValueError('IPA signature resource alias has no target')
        shutil.copyfile(signature, bundle / SIGNATURE_ALIAS)
    return bundle


def unpacked_place(source, unpacked):
    """Where `prepare_app` keeps the contents of the archive `source` under `unpacked`."""
    info = source.stat()
    return Path(unpacked) / f'{source.stem}-{info.st_size:x}-{info.st_mtime_ns:x}'


@contextmanager
def prepare_app(path, *, ios_version='5.0', unpacked=None):
    """Yield a local app bundle whose resources remain available until context exit.

    An archive is unpacked to a temporary directory. With `unpacked`, a directory, it is unpacked
    there once and found again by later calls, so that the bundle has the same path every time.
    """
    source = Path(path).expanduser().resolve(strict=True)
    if source.is_dir():
        yield inspect_app(source, ios_version=ios_version)
        return
    if source.suffix.lower() != '.ipa' or not source.is_file():
        raise ValueError('expected an iOS .app directory or .ipa file')
    if source.stat().st_size > MAX_ARCHIVE_BYTES:
        raise ValueError('IPA exceeds the archive size limit')
    if unpacked is not None:
        target = unpacked_place(source, unpacked)
        marker = target / '.unpacked'
        if not marker.exists():
            shutil.rmtree(target, ignore_errors=True)
            target.mkdir(parents=True)
            try:
                with ZipFile(source) as archive:
                    bundle = ipa_bundle(archive, target)
            except (BadZipFile, OSError, RuntimeError, NotImplementedError) as error:
                shutil.rmtree(target, ignore_errors=True)
                raise ValueError(f'could not extract IPA: {error}') from error
            marker.write_text(str(bundle.relative_to(target)))
        app = inspect_app(target / marker.read_text(), ios_version=ios_version)
        app.executable.chmod(0o700)
        yield app
        return
    with TemporaryDirectory(prefix='portquarry-app-') as temporary:
        try:
            with ZipFile(source) as archive:
                bundle = ipa_bundle(archive, Path(temporary))
        except (BadZipFile, OSError, RuntimeError, NotImplementedError) as error:
            raise ValueError(f'could not extract IPA: {error}') from error
        app = inspect_app(bundle, ios_version=ios_version)
        app.executable.chmod(0o700)
        yield app
