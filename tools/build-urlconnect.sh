#!/bin/bash
# Compile Apple's SimpleURLConnections 1.2 for the iOS 5 ARMv7 guest.
set -euo pipefail

if [[ $# != 1 || "$1" != *.app || -e "$1" ]]; then
    printf 'Usage: %s <new output path ending in .app>\n' "$0" >&2
    exit 2
fi

scratch=$(mktemp -d "${TMPDIR:-/tmp}/portquarry-urlconnect.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
tools_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
sdk=$(xcrun --sdk iphoneos --show-sdk-path)
source="$scratch/SimpleURLConnections"
out="$scratch/URLConnect.app"
mkdir -p "$out" "$scratch/objects" "$scratch/link"

curl --fail --silent --show-error --location \
    https://developer.apple.com/library/archive/samplecode/SimpleURLConnections/SimpleURLConnections.zip \
    -o "$scratch/source.zip"
printf 'de933bcf5c256ee00b9d7f32b999058cc121f5d47c89bdc950b230d306be93e7  %s\n' \
    "$scratch/source.zip" | shasum -a 256 -c -
unzip -oq "$scratch/source.zip" -d "$scratch"

for source_file in "$source"/*.m "$source/Ancillary Code"/*.m; do
    object=$(basename "$source_file" .m)
    xcrun clang -target armv7-apple-ios5.0 -isysroot "$sdk" -I "$source/Ancillary Code" \
        -marm -fobjc-arc -c "$source_file" -o "$scratch/objects/$object.o"
done

xcrun clang -target armv7-apple-ios5.0 -isysroot / -c "$tools_dir/ios5-app-start.s" \
    -o "$scratch/objects/start.o"

# Xcode's current SDK provides the headers but its dylib stubs omit 32-bit iOS.
# These are link-time symbol lists. dyld loads the real guest libraries at runtime.
python3 - "$scratch/link" <<'PY'
import json
from pathlib import Path
import sys

location = Path(sys.argv[1])
base = "/System/Library/Frameworks"
symbols = {
    f"{base}/CoreFoundation.framework/CoreFoundation": """
        _CFRelease _CFStreamCreateBoundPair _CFUUIDCreate _CFUUIDCreateString
        _NSDefaultRunLoopMode
        _OBJC_CLASS_$_NSData _OBJC_CLASS_$_NSInputStream _OBJC_CLASS_$_NSObject
        _OBJC_CLASS_$_NSOutputStream _OBJC_CLASS_$_NSRunLoop _OBJC_CLASS_$_NSSet
        _OBJC_CLASS_$_NSStream _OBJC_CLASS_$_NSURL _OBJC_CLASS_$_NSUserDefaults
        _OBJC_METACLASS_$_NSObject ___CFConstantStringClassReference
    """,
    f"{base}/Foundation.framework/Foundation": """
        _NSFileSize _NSLog _NSTemporaryDirectory
        _OBJC_CLASS_$_NSBundle _OBJC_CLASS_$_NSCharacterSet _OBJC_CLASS_$_NSFileManager
        _OBJC_CLASS_$_NSHTTPURLResponse _OBJC_CLASS_$_NSMutableURLRequest
        _OBJC_CLASS_$_NSNumber _OBJC_CLASS_$_NSString _OBJC_CLASS_$_NSThread
        _OBJC_CLASS_$_NSURLConnection _OBJC_CLASS_$_NSURLRequest
    """,
    f"{base}/UIKit.framework/UIKit": """
        _OBJC_CLASS_$_UIApplication _OBJC_CLASS_$_UIImage _OBJC_CLASS_$_UIView
        _OBJC_CLASS_$_UIViewController _OBJC_METACLASS_$_UIViewController _UIApplicationMain
    """,
    "/usr/lib/libSystem.B.dylib": """
        __NSConcreteGlobalBlock ___assert_rtn ___divsi3 _dispatch_once _exit
        _free _malloc _memset _pow dyld_stub_binder
    """,
    "/usr/lib/libobjc.A.dylib": """
        __objc_empty_cache _objc_autorelease _objc_autoreleasePoolPop
        _objc_autoreleasePoolPush _objc_autoreleaseReturnValue _objc_msgSend
        _objc_msgSendSuper2 _objc_msgSend_stret _objc_release _objc_retain
        _objc_retainAutorelease _objc_retainAutoreleaseReturnValue
        _objc_retainAutoreleasedReturnValue _objc_setProperty _objc_storeStrong
    """,
}
for install_name, names in symbols.items():
    name = Path(install_name).stem
    (location / f"{name}.tbd").write_text(
        "--- !tapi-tbd\ntbd-version: 4\ntargets: [ armv7-ios ]\n"
        f"install-name: {install_name}\nexports:\n"
        f"  - targets: [ armv7-ios ]\n    symbols: {json.dumps(names.split())}\n...\n"
    )
PY
xcrun ld -arch armv7 -ios_version_min 5.0 -bind_at_load -e _start \
    "$scratch/objects/"*.o "$scratch/link/"*.tbd -o "$out/URLConnect"

xcrun ibtool --compile "$scratch/MainWindow.nib" --minimum-deployment-target 5.0 \
    --target-device iphone "$source/MainWindow.xib"
python3 "$tools_dir/legacy_nib.py" "$scratch/MainWindow.nib"
cp "$scratch/MainWindow.nib" "$out/"
python3 - "$source/Resources/Info.plist" "$out" <<'PYTHON'
from pathlib import Path
import plistlib
import sys

info, bundle = map(Path, sys.argv[1:])
plist = plistlib.loads(info.read_bytes())
plist.update(
    CFBundleDisplayName="URLConnect",
    CFBundleName="URLConnect",
    CFBundleExecutable="URLConnect",
    CFBundleIdentifier="com.apple.dts.URLConnect",
    MinimumOSVersion="5.0",
    UIDeviceFamily=[1],
    CFBundleSupportedPlatforms=["iPhoneOS"],
)
(bundle / "Info.plist").write_bytes(plistlib.dumps(plist, sort_keys=False))
PYTHON
cp "$source/Resources/"*.png "$out/"
codesign --sign - --identifier com.apple.dts.URLConnect "$out"
ditto "$out" "$1"
