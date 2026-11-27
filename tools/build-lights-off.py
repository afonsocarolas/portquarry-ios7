#!/usr/bin/env python3
"""Build the author's 2008 Lights Off port as a local ARMv7 iOS app."""

import argparse
import hashlib
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


# Craig Hockenberry's iPhone 2.0 port: https://furbo.org/2008/09/19/lights-off/
ARCHIVE_URL = "https://furbo.org/stuff/LightsOffTouch_1.0.zip"
ARCHIVE_SHA256 = "ab799e66eeddcbb54a486d6d5e91dfdf365899fa14d0216cb2d1c1e2412b6f23"
ARCHIVE_ROOT = "LightsOffTouch_1.0"
STARTUP = Path(__file__).with_name("ios5-app-start.s")
SOURCES = (
    "main.m",
    "Classes/LightsOffTouchAppDelegate.m",
    "Classes/LOButtonView.m",
    "Classes/LOGlareView.m",
    "Classes/LODoneButtonView.m",
    "Classes/LOInfoButtonView.m",
    "Classes/LOHighlightView.m",
    "Classes/LOResetView.m",
    "Classes/LOButtonGlowView.m",
    "Classes/LOInfoView.m",
    "Classes/LOView.m",
)


def fetch_source(work):
    archive = work / f"{ARCHIVE_ROOT}.zip"
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location", "--max-time", "90",
                    "--output", archive, ARCHIVE_URL], check=True)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("Lights Off source archive checksum mismatch")
    with ZipFile(archive) as source:
        names = ("Info.plist", "LightsOffTouch_Prefix.pch", "puzzles.plist", *SOURCES)
        members = [f"{ARCHIVE_ROOT}/{name}" for name in names]
        members.extend(name for name in source.namelist()
                       if (name.startswith(f"{ARCHIVE_ROOT}/Classes/") and name.endswith(".h"))
                       or (name.startswith(f"{ARCHIVE_ROOT}/Images/") and name.endswith(".png")))
        source.extractall(work, members)
    return work / ARCHIVE_ROOT


def build_app(source, sdk, work, app):
    compiler = ["xcrun", "clang", "-target", "armv7-apple-ios5.0", "-isysroot", sdk]
    start = work / "start.o"
    subprocess.run([*compiler, "-c", STARTUP, "-o", start], check=True)
    compiler.extend(["-marm", "-O1", "-fcommon", "-std=gnu99", "-fno-lto", "-fno-stack-protector",
                     "-I", source / "Classes", "-include", source / "LightsOffTouch_Prefix.pch"])
    objects = [start]
    for name in SOURCES:
        path = source / name
        obj = work / f"{path.stem}.o"
        subprocess.run([*compiler, "-c", path, "-o", obj], check=True)
        objects.append(obj)

    app.mkdir()
    subprocess.run(["xcrun", "ld", "-arch", "armv7", "-platform_version", "ios", "5.0", "5.0",
                    "-syslibroot", sdk, "-o", app / "LightsOffTouch", "-e", "_start", "-lSystem",
                    "-lobjc", "-framework", "UIKit", "-framework", "Foundation",
                    "-framework", "CoreGraphics", *objects], check=True)
    for resource in (*sorted((source / "Images").glob("*.png")), source / "puzzles.plist"):
        shutil.copyfile(resource, app / resource.name)
    plist = plistlib.loads((source / "Info.plist").read_bytes())
    plist.update(CFBundleDisplayName="Lights Off", CFBundleExecutable="LightsOffTouch",
                 CFBundleName="Lights Off", CFBundleIdentifier="org.portquarry.diagnostics.LightsOffTouch",
                 MinimumOSVersion="5.0", CFBundleSupportedPlatforms=["iPhoneOS"])
    (app / "Info.plist").write_bytes(plistlib.dumps(plist))
    subprocess.run(["codesign", "--sign", "-", app], check=True)
    subprocess.run(["codesign", "--verify", app], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path, metavar="iPhoneOS5.0.sdk", help="path to a local iOS 5.0 device SDK")
    parser.add_argument("output", type=Path, metavar="LightsOffTouch.app", help="new app bundle path")
    args = parser.parse_args()
    sdk, output = args.sdk.expanduser().resolve(), args.output.expanduser().absolute()
    if not (sdk / "usr/lib/libSystem.dylib").is_file() or not (
            sdk / "System/Library/Frameworks/UIKit.framework/Headers/UIKit.h").is_file():
        parser.error("provide the full iPhoneOS5.0.sdk containing device libraries and headers")
    if output.suffix != ".app" or os.path.lexists(output):
        parser.error("output must be a new path ending in .app")
    if not output.parent.is_dir():
        parser.error("output directory does not exist")

    try:
        with TemporaryDirectory(prefix=".portquarry-lights-off-", dir=output.parent) as scratch:
            work = Path(scratch)
            app = work / output.name
            build_app(fetch_source(work), sdk, work, app)
            if os.path.lexists(output):
                raise FileExistsError(output)
            app.rename(output)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"build-lights-off: {error}", file=sys.stderr)
        return 1
    print(f"Created {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
