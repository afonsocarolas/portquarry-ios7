# /// script
# requires-python = "==3.14.7"
# dependencies = ["pyinstaller==6.22.3", "pycryptodome==3.23.0"]
# ///
"""Build an Apple Silicon disk image with the standalone PortQuarry app."""
import argparse
import hashlib
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
THIRD_PARTY = {
    'Tcl-license.terms': (
        'https://raw.githubusercontent.com/tcltk/tcl/core-9-0-4/license.terms',
        'c0a69a2bfd757361ec7e6143973b103c90409316b49e9c88db26ad6388e79f16',
    ),
    'Tk-license.terms': (
        'https://raw.githubusercontent.com/tcltk/tk/core-9-0-4/license.terms',
        '2cde822b93ca16ae535c954b7dfe658b4ad10df2a193628d1b358f1765e8b198',
    ),
}
MACHO_MAGIC = {bytes.fromhex(word) for word in (
    'feedface', 'cefaedfe', 'feedfacf', 'cffaedfe', 'cafebabe', 'cafebabf', 'bebafeca', 'bfbafeca',
)}


def run(*command):
    subprocess.run(command, cwd=ROOT, check=True)


def include_notices(destination, notices_dir):
    destination.mkdir()
    stdlib = Path(sys.base_prefix) / 'lib' / f'python{sys.version_info.major}.{sys.version_info.minor}'
    shutil.copyfile(stdlib / 'LICENSE.txt', destination / 'Python-LICENSE.txt')
    for package, filename, target in (
        ('pyinstaller', 'COPYING.txt', 'PyInstaller-COPYING.txt'),
        ('pycryptodome', 'LICENSE.rst', 'PyCryptodome-LICENSE.rst'),
    ):
        info = distribution(package)
        path = next(path for path in info.files if path.name == filename and '.dist-info/' in path.as_posix())
        shutil.copyfile(info.locate_file(path), destination / target)
    for filename, (url, digest) in THIRD_PARTY.items():
        if notices_dir is None:
            source = urlopen(url, timeout=30)
        else:
            source = (notices_dir / filename).open('rb')
        with source:
            data = source.read(4 * 1024 * 1024 + 1)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f'third-party source or license did not match its checksum: {filename}')
        (destination / filename).write_bytes(data)


def sign_application(app, workspace, identity):
    contents = app / 'Contents'
    emulator = contents / 'MacOS' / 'PortQuarry'
    if not identity:
        run('/usr/bin/codesign', '--force', '--sign', '-', emulator)
        run('/usr/bin/codesign', '--force', '--sign', '-', app)
        return

    signing = ('/usr/bin/codesign', '--force', '--sign', identity, '--timestamp')
    for item in sorted((contents / 'Frameworks').rglob('*')):
        if item.is_symlink() or not item.is_file():
            continue
        with item.open('rb') as source:
            if source.read(4) not in MACHO_MAGIC:
                continue
        run(*signing, item)
    # The interpreter generates no code, so the hardened runtime needs no exception.
    run(*signing, '--options', 'runtime', emulator)
    run(*signing, '--options', 'runtime', app)


def build(workspace, version, identity, *, notices_dir=None, ios6_root_image=None):
    notices = workspace / 'Third-Party Notices'
    include_notices(notices, notices_dir)
    dist = workspace / 'dist'
    # The CPU is the project's own interpreter behind a front end that is imported as `unicorn`.
    engine = workspace / 'cpu'
    subprocess.run(['cargo', 'build', '--release', '--target-dir', engine], cwd=ROOT / 'cpu', check=True,
                   env={**os.environ, 'MACOSX_DEPLOYMENT_TARGET': '13.0'})
    run(sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed', '--onedir',
        '--name', 'PortQuarry', '--osx-bundle-identifier', 'org.portquarry.PortQuarry',
        '--target-architecture', 'arm64', '--paths', ROOT / 'cpu' / 'python',
        '--add-binary', f'{engine / "release" / "libpqcpu.dylib"}:unicorn', '--distpath', dist,
        '--workpath', workspace / 'work', '--specpath', workspace, ROOT / 'portquarry.py')
    staging = workspace / 'image'
    staging.mkdir()
    app = staging / 'PortQuarry.app'
    (dist / app.name).rename(app)
    contents = app / 'Contents'
    info = contents / 'Info.plist'
    metadata = plistlib.loads(info.read_bytes())
    launcher = contents / 'MacOS' / 'PortQuarryLauncher'
    run('/usr/bin/xcrun', 'swiftc', '-O', '-parse-as-library', '-target', 'arm64-apple-macos13.0',
        ROOT / 'macos' / 'Launcher.swift', '-o', launcher)
    metadata.update(CFBundleShortVersionString=version, CFBundleVersion=version,
                    CFBundleExecutable=launcher.name, LSMinimumSystemVersion='13.0')
    info.write_bytes(plistlib.dumps(metadata))
    notices.rename(contents / 'Resources' / notices.name)
    # Games that come with the app, built from source for the guest's iOS 6 (games/buzzbee/README.md).
    games = contents / 'Resources' / 'Games'
    games.mkdir()
    run('/bin/sh', ROOT / 'games' / 'buzzbee' / 'build.sh', games / 'BuzzBee.ipa')
    if ios6_root_image is not None:
        firmware = contents / 'Resources' / 'Firmware'
        firmware.mkdir()
        shutil.copyfile(ios6_root_image, firmware / 'iPhone3,1_6.0_10A403-root.dmg')
    sign_application(app, workspace, identity)
    run('/usr/bin/codesign', '--verify', '--deep', '--strict', app)
    run(launcher, '--package-check')
    (staging / 'Applications').symlink_to('/Applications')
    suffix = '-with-ios6' if ios6_root_image is not None else ''
    image = workspace / f'PortQuarry-{version}-macOS-arm64{suffix}.dmg'
    run('/usr/bin/hdiutil', 'create', '-format', 'UDZO', '-volname', 'PortQuarry', '-srcfolder', staging, image)
    if identity:
        run('/usr/bin/codesign', '--force', '--sign', identity, '--timestamp',
            '--identifier', 'org.portquarry.PortQuarry.dmg', image)
        run('/usr/bin/codesign', '--verify', '--strict', image)
    run('/usr/bin/hdiutil', 'verify', image)
    return image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True, help='bundle version as major.minor.patch')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--notices-dir', type=Path, metavar='PATH',
                        help='read the four checksum-pinned third-party files from this local directory')
    parser.add_argument('--sign-identity', metavar='IDENTITY', help='Developer ID Application signing identity')
    parser.add_argument('--ios6-root-image', type=Path, metavar='DMG',
                        help='embed a local iPhone 4 GSM iOS 6.0 (10A403) root image in the app')
    args = parser.parse_args()
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        parser.error('build on an Apple Silicon Mac with an ARM64 Python')
    if re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', args.version) is None:
        parser.error('--version must be a numeric major.minor.patch version')
    if args.sign_identity == '-':
        parser.error('omit --sign-identity to build a local ad hoc test package')
    if args.ios6_root_image is not None and not args.ios6_root_image.is_file():
        parser.error('--ios6-root-image must point to an existing root DMG')
    output_directory = args.output or ROOT / 'build' / ('dist-signed' if args.sign_identity else 'dist')

    # Build outside synced folders, which can add Finder metadata to unsigned bundles.
    with TemporaryDirectory(prefix='portquarry-package-', dir='/tmp') as temporary:
        try:
            image = build(Path(temporary).resolve(), args.version, args.sign_identity,
                          notices_dir=args.notices_dir, ios6_root_image=args.ios6_root_image)
        except (OSError, ValueError) as error:
            parser.exit(1, f'package-macos: {error}\n')
        output_directory.mkdir(parents=True, exist_ok=True)
        output = output_directory.resolve() / image.name
        shutil.copyfile(image, output)
        with output.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        output.with_suffix('.dmg.sha256').write_text(f'{digest}  {output.name}\n', encoding='ascii')
    print(output)


if __name__ == '__main__':
    main()
