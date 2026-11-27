#!/usr/bin/env python3
"""Build the 2009 upstream iNetHack 1.3 source as a local iOS 5 ARMv7 app."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from legacy_nib import convert_nib


UPSTREAM = "https://github.com/dirkz/iNetHack.git"
REVISION = "b4b99f22c7cd65315b3d88df8748996e21382f48"
STARTUP = Path(__file__).with_name("ios5-app-start.s")


def fetch_source(source):
    subprocess.run(["git", "init", "--quiet", source], check=True)
    git = ["git", "-C", source]
    subprocess.run([*git, "fetch", "--quiet", "--depth", "1", UPSTREAM, REVISION], check=True)
    subprocess.run([*git, "checkout", "--quiet", "--detach", "FETCH_HEAD"], check=True)
    actual = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if actual != REVISION:
        raise ValueError(f"unexpected upstream revision {actual}")


def project_files(source):
    raw = subprocess.check_output([
        "plutil", "-convert", "json", "-o", "-", source / "iNetHack.xcodeproj/project.pbxproj",
    ])
    project = json.loads(raw)
    objects = project["objects"]
    target = next(obj for obj in objects.values()
                  if obj.get("isa") == "PBXNativeTarget" and obj.get("name") == "iNetHack")
    files = {}

    def collect(identifier, prefix):
        entry = objects[identifier]
        name = entry.get("path", "")
        if entry.get("sourceTree") == "<group>":
            prefix = prefix / name
        elif name:
            prefix = Path(name)
        if entry["isa"] in ("PBXGroup", "PBXVariantGroup"):
            for child in entry["children"]:
                collect(child, prefix)
        else:
            files[identifier] = prefix

    collect(objects[project["rootObject"]]["mainGroup"], source)
    return {
        phase["isa"]: [files[objects[key]["fileRef"]] for key in phase["files"]]
        for ident in target["buildPhases"]
        if (phase := objects[ident])["isa"] in (
            "PBXSourcesBuildPhase", "PBXFrameworksBuildPhase", "PBXResourcesBuildPhase",
        )
    }


def build_app(source, sdk, work, app):
    phases = project_files(source)
    compiler = [
        "xcrun", "clang", "-target", "armv7-apple-ios5.0", "-isysroot", sdk,
        "-marm", "-O1", "-fcommon", "-std=gnu99", "-fno-lto", "-fno-stack-protector",
        "-Wno-error=implicit-function-declaration",
        "-Wno-error=incompatible-function-pointer-types",
        "-Wno-error=int-conversion", "-Wno-error=implicit-int", "-Wno-error=return-type",
        "-I", source / "nethack/include", "-I", source / "Classes",
        "-I", source / "nethack/win/iphone", "-include", source / "iNethack_Prefix.pch",
    ]
    objects = work / "objects"
    objects.mkdir()

    def compile_source(job):
        index, path = job
        destination = objects / f"{index}-{path.name}.o"
        result = subprocess.run([*compiler, "-c", path, "-o", destination],
                                capture_output=True, text=True)
        if result.returncode:
            raise ValueError(f"failed to compile {path.name}\n{result.stderr}")
        return destination

    sources = phases["PBXSourcesBuildPhase"]
    with ThreadPoolExecutor(max_workers=8) as pool:
        compiled = list(pool.map(compile_source, enumerate(sources)))
    print(f"Compiled {len(compiled)} sources at {REVISION[:7]}", flush=True)

    start_object = objects / "start.o"
    subprocess.run(["xcrun", "clang", "-target", "armv7-apple-ios5.0", "-isysroot",
                    sdk, "-c", STARTUP, "-o", start_object], check=True)

    app.mkdir()
    linker = [
        "xcrun", "ld", "-arch", "armv7", "-platform_version", "ios", "5.0", "5.0",
        "-syslibroot", sdk, "-o", app / "iNetHack", "-e", "_start", "-lSystem", "-lobjc",
    ]
    for framework in phases["PBXFrameworksBuildPhase"]:
        linker += ["-framework", framework.stem]
    subprocess.run([*linker, start_object, *compiled], check=True)

    for path in phases["PBXResourcesBuildPhase"]:
        if path.suffix == ".xib":
            nib = app / f"{path.stem}.nib"
            subprocess.run(["xcrun", "ibtool", "--minimum-deployment-target", "5.0",
                            "--target-device", "iphone", "--compile", nib, path], check=True)
            convert_nib(nib)
        elif path.is_dir():
            shutil.copytree(path, app / path.name)
        else:
            shutil.copy2(path, app / path.name)
    shutil.copy2(source / "COPYING", app / "COPYING")

    plist = plistlib.loads((source / "Info.plist").read_bytes())
    for key in ("CFBundleDisplayName", "CFBundleName", "CFBundleExecutable"):
        if plist.get(key) in ("${PRODUCT_NAME}", "${EXECUTABLE_NAME}"):
            plist[key] = "iNetHack"
    plist["MinimumOSVersion"] = "5.0"
    (app / "Info.plist").write_bytes(plistlib.dumps(plist))
    subprocess.run(["codesign", "--sign", "-", app], check=True)
    subprocess.run(["codesign", "--verify", app], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path, metavar="iPhoneOS5.0.sdk",
                        help="path to your local iOS 5.0 device SDK")
    parser.add_argument("output", type=Path, metavar="iNetHack.app",
                        help="new app bundle path")
    args = parser.parse_args()
    sdk = args.sdk.expanduser().resolve()
    if not (sdk / "usr/lib/libSystem.dylib").is_file() or not (
            sdk / "System/Library/Frameworks/UIKit.framework/Headers/UIKit.h").is_file():
        parser.error("provide the full iPhoneOS5.0.sdk containing device libraries and headers")
    output = args.output.expanduser().absolute()
    if output.suffix != ".app" or os.path.lexists(output):
        parser.error("output must be a new path ending in .app")
    if not output.parent.is_dir():
        parser.error("output directory does not exist")

    try:
        with TemporaryDirectory(prefix=".portquarry-inethack-", dir=output.parent) as scratch:
            work = Path(scratch)
            source, app = work / "upstream", work / "iNetHack.app"
            fetch_source(source)
            build_app(source, sdk, work, app)
            if os.path.lexists(output):
                raise FileExistsError(output)
            app.rename(output)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"build-inethack: {error}", file=sys.stderr)
        return 1
    print(f"Created {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
