"""Validate installable local app bundles and reject unsafe IPA contents."""
import plistlib
import stat
import sys
from pathlib import Path
from struct import pack, unpack_from
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from firmware_profile import ios6_board_capabilities
from guest_app_bundle import inspect_app, prepare_app
from guest_files import GuestFiles
from guest_installation import GuestInstallation
from macho import ARM_STATE, ARM_V7, CPU_ARM, HEADER, LC_MAIN, MH_EXECUTE, SEGMENT, read_image
from mobile_display import MobileDisplay


BUNDLE_PREFIX = 'Payload/Old Timer.app/'
INFO = {
    'CFBundleExecutable': 'Old Timer',
    'CFBundleIdentifier': 'org.example.old-timer',
    'CFBundleName': 'Old Timer',
    'CFBundleSupportedPlatforms': ['iPhoneOS'],
    'MinimumOSVersion': '4.3',
}


def executable(*extra, cpu=CPU_ARM, subtype=ARM_V7):
    code = pack('<I', 0xE12FFF1E)  # bx lr
    command_size = 8 + SEGMENT.size + 16 + ARM_STATE.size + sum(map(len, extra))
    entry = HEADER.size + command_size
    filesize = entry + len(code)
    return (HEADER.pack(0xFEEDFACE, cpu, subtype, MH_EXECUTE, 2 + len(extra), command_size, 0)
            + pack('<2I', 1, 8 + SEGMENT.size)
            + SEGMENT.pack(b'__TEXT', 0x1000, 4096, 0, filesize, 5, 5, 0, 0)
            + pack('<4I', 5, 16 + ARM_STATE.size, 1, 17)
            + ARM_STATE.pack(*([0] * 15), 0x1000 + entry, 0)
            + b''.join(extra) + code)


def dynamic_executable(*, bad_entry=False):
    linker = pack('<3I', 0xe, 28, 12) + b'/usr/lib/dyld\0\0\0'
    code = pack('<H', 0x4770)  # Thumb bx lr
    command_size = 8 + SEGMENT.size + len(linker) + 24
    entry = HEADER.size + command_size
    filesize = entry + len(code)
    return (HEADER.pack(0xFEEDFACE, CPU_ARM, ARM_V7, MH_EXECUTE, 3, command_size, 0)
            + pack('<2I', 1, 8 + SEGMENT.size)
            + SEGMENT.pack(b'__TEXT', 0x1000, 4096, 0, filesize, 5, 5, 0, 0)
            + linker + pack('<2I2Q', LC_MAIN, 24, (filesize if bad_entry else entry) | 1, 0) + code)


def assert_rejected(action, expected):
    try:
        action()
    except ValueError as exc:
        assert expected in str(exc), (expected, str(exc))
    else:
        raise AssertionError(f'expected rejection containing {expected!r}')


def write_ipa(path, entries=(), program=None, **values):
    with ZipFile(path, 'w') as archive:
        archive.writestr(BUNDLE_PREFIX + 'Info.plist', plistlib.dumps(dict(INFO, **values)))
        archive.writestr(BUNDLE_PREFIX + 'Old Timer', program if program is not None else executable())
        archive.writestr(BUNDLE_PREFIX + 'Resources/Notes.txt', 'bundle resources')
        archive.writestr('iTunesMetadata.plist', b'outside the app')
        for name, contents in entries:
            archive.writestr(name, contents)


def open_ipa(path):
    with prepare_app(path) as app:
        return app.path


def main():
    with TemporaryDirectory(prefix='portquarry-bundle-test-') as temporary:
        directory = Path(temporary)
        archive_path = directory / 'Old Timer.ipa'
        write_ipa(archive_path, CFBundleDisplayName='A Vintage Timer')
        with prepare_app(archive_path) as app:
            staged = app.path
            assert staged.name == 'Old Timer.app'
            assert app.identifier == INFO['CFBundleIdentifier']
            assert app.name == 'A Vintage Timer'
            assert app.executable.read_bytes() == executable()
            assert app.executable.stat().st_mode & stat.S_IXUSR
            assert (staged / 'Resources/Notes.txt').read_text() == 'bundle resources'
            assert not (staged.parent / 'iTunesMetadata.plist').exists()
            assert inspect_app(staged) == app

            firmware = directory / 'firmware'
            system = firmware / 'Applications/Safari.app'
            system.mkdir(parents=True)
            (firmware / 'private/var/mobile/Applications').mkdir(parents=True)
            (firmware / 'var').symlink_to('private/var')
            safari = 'com.apple.mobilesafari'
            (system / 'Info.plist').write_bytes(plistlib.dumps(dict(INFO, CFBundleIdentifier=safari)))
            (system / INFO['CFBundleExecutable']).write_bytes(executable())
            board = firmware / 'N90AP.plist'
            board.write_bytes(plistlib.dumps({'capabilities': {'wifi': True}}))
            files = GuestFiles(firmware)
            try:
                inventory = GuestInstallation(files)
                inventory.install(app)
                blob = ios6_board_capabilities(board, MobileDisplay, inventory.all_applications())
                assert unpack_from('<I', blob)[0] == len(blob) - 4
                assert plistlib.loads(blob[4:])['application-display-identifiers'] == [safari, app.identifier]
            finally:
                files.close()
        assert not staged.exists()

        write_ipa(archive_path, MinimumOSVersion='5.0.1')
        assert_rejected(lambda: open_ipa(archive_path), 'Info.plist requires iOS 5.0.1')
        write_ipa(archive_path, CFBundleExecutable='../Outside')
        assert_rejected(lambda: open_ipa(archive_path), 'invalid CFBundleExecutable')
        write_ipa(archive_path, program=executable(pack('<4I', 0x25, 16, 0x00060000, 0)))
        assert_rejected(lambda: open_ipa(archive_path), 'Mach-O requires iOS 6.0')
        binary = dynamic_executable()
        write_ipa(archive_path, program=binary)
        assert_rejected(lambda: open_ipa(archive_path), 'LC_MAIN requires iOS 6.0')
        with prepare_app(archive_path, ios_version='6.0') as modern:
            assert read_image(modern.executable).entry == (0x1000 + len(binary) - 2) | 1
        write_ipa(archive_path, program=dynamic_executable(bad_entry=True))
        assert_rejected(lambda: open_ipa(archive_path), 'LC_MAIN entry is outside')
        write_ipa(archive_path, program=executable(pack('<5I', 0x21, 20, 0, 1, 1)))
        assert_rejected(lambda: open_ipa(archive_path), 'encrypted code')
        write_ipa(archive_path, program=executable(cpu=7, subtype=3))
        assert_rejected(lambda: open_ipa(archive_path), 'ARM')

        malicious_paths = ('Payload/../escaped', '/tmp/escaped', 'Payload\\..\\escaped',
                           BUNDLE_PREFIX + 'resources/NOTES.txt', BUNDLE_PREFIX + 'x/' * 65 + 'file')
        for malicious_path in malicious_paths:
            write_ipa(archive_path, [(malicious_path, b'discard')])
            assert_rejected(lambda: open_ipa(archive_path), 'IPA entry path')
        write_ipa(archive_path, [('Payload/Extra.app/Info.plist', b'other bundle')])
        assert_rejected(lambda: open_ipa(archive_path), 'expected one .app bundle')

        symlink = ZipInfo(BUNDLE_PREFIX + 'Link')
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        write_ipa(archive_path, [(symlink, '/tmp/escaped')])
        assert_rejected(lambda: open_ipa(archive_path), 'contains a link')

        signature_alias = ZipInfo(BUNDLE_PREFIX + 'CodeResources')
        signature_alias.create_system = 3
        signature_alias.external_attr = (stat.S_IFLNK | 0o777) << 16
        signature = '_CodeSignature/CodeResources'
        write_ipa(archive_path, [(signature_alias, '/tmp/escaped')])
        assert_rejected(lambda: open_ipa(archive_path), 'contains a link')
        write_ipa(archive_path, [(signature_alias, signature)])
        assert_rejected(lambda: open_ipa(archive_path), 'signature resource alias has no target')
        write_ipa(archive_path, [(signature_alias, signature), (BUNDLE_PREFIX + signature, b'signature metadata')])
        with prepare_app(archive_path) as app:
            assert (app.path / 'CodeResources').read_bytes() == b'signature metadata'
            assert not (app.path / 'CodeResources').is_symlink()

        bundle = directory / 'Old Timer.app'
        bundle.mkdir()
        (bundle / 'Info.plist').write_bytes(plistlib.dumps(INFO))
        (bundle / 'Old Timer').write_bytes(executable())
        (bundle / '_CodeSignature').mkdir()
        (bundle / signature).write_bytes(b'signature metadata')
        (bundle / 'CodeResources').symlink_to(signature)
        with prepare_app(bundle) as app:
            assert app.path == bundle.resolve()
        assert bundle.exists()
        (bundle / 'Link').symlink_to(directory)
        assert_rejected(lambda: inspect_app(bundle), 'contains a link')
    print('validated app imports, supported Mach-O headers, and safe IPA staging')


if __name__ == '__main__':
    main()
