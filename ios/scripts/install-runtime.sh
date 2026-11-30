#!/bin/sh
# Xcode build phase: install bundled games and the resources for the selected runtime.
set -e

REPO="$PROJECT_DIR/.."

if [ "$PQ_IOS_NATIVE_ONLY" != "1" ]; then
PYTHON_XCFRAMEWORK="../build/ios-python/support/Python.xcframework"

if [ ! -d "$PROJECT_DIR/$PYTHON_XCFRAMEWORK" ]; then
    echo "error: unpack the BeeWare Python iOS support package into build/ios-python/support" >&2
    exit 1
fi

# Unsigned builds (for re-signing by a sideloading tool) still need ad-hoc signatures on nested code.
if [ -z "$EXPANDED_CODE_SIGN_IDENTITY" ]; then
    EXPANDED_CODE_SIGN_IDENTITY=-
    EXPANDED_CODE_SIGN_IDENTITY_NAME="ad-hoc"
fi

if [ "$EFFECTIVE_PLATFORM_NAME" = "-iphonesimulator" ]; then
    RUST_TARGET=aarch64-apple-ios-sim
else
    RUST_TARGET=aarch64-apple-ios
fi

# The interpreter is loaded with ctypes, so it ships as a framework of its own.
export PATH="$HOME/.cargo/bin:/opt/homebrew/bin:$PATH"
(cd "$REPO/cpu" && env -u MACOSX_DEPLOYMENT_TARGET IPHONEOS_DEPLOYMENT_TARGET="$IPHONEOS_DEPLOYMENT_TARGET" \
    cargo build --release --target "$RUST_TARGET")
FRAMEWORK="$CODESIGNING_FOLDER_PATH/Frameworks/pqcpu.framework"
mkdir -p "$FRAMEWORK"
cp "$REPO/cpu/target/$RUST_TARGET/release/libpqcpu.dylib" "$FRAMEWORK/pqcpu"
install_name_tool -id @rpath/pqcpu.framework/pqcpu "$FRAMEWORK/pqcpu"
cat > "$FRAMEWORK/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key><string>en</string>
    <key>CFBundleExecutable</key><string>pqcpu</string>
    <key>CFBundleIdentifier</key><string>$PRODUCT_BUNDLE_IDENTIFIER.pqcpu</string>
    <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
    <key>CFBundleName</key><string>pqcpu</string>
    <key>CFBundlePackageType</key><string>FMWK</string>
    <key>CFBundleShortVersionString</key><string>$MARKETING_VERSION</string>
    <key>CFBundleVersion</key><string>$CURRENT_PROJECT_VERSION</string>
    <key>MinimumOSVersion</key><string>$IPHONEOS_DEPLOYMENT_TARGET</string>
</dict>
</plist>
PLIST
plutil -convert binary1 "$FRAMEWORK/Info.plist"
/usr/bin/codesign --force --sign "$EXPANDED_CODE_SIGN_IDENTITY" ${OTHER_CODE_SIGN_FLAGS:-} --timestamp=none "$FRAMEWORK"

# Python standard library and its extension modules.
. "$PROJECT_DIR/$PYTHON_XCFRAMEWORK/build/utils.sh"
install_python "$PYTHON_XCFRAMEWORK"
rm -rf "$CODESIGNING_FOLDER_PATH/python/lib/python3.14/test" \
       "$CODESIGNING_FOLDER_PATH/python/lib/python3.14/idlelib" \
       "$CODESIGNING_FOLDER_PATH/python/lib/python3.14/tkinter" \
       "$CODESIGNING_FOLDER_PATH/python/lib/python3.14/turtledemo" \
       "$CODESIGNING_FOLDER_PATH/python/lib/python3.14/ensurepip"

# PortQuarry itself: the kernel layer, the Unicorn-compatible front end and the iOS entry point.
APP="$CODESIGNING_FOLDER_PATH/app"
mkdir -p "$APP"
rsync -a --delete --include='*.py' --exclude='*' "$REPO/" "$APP/"
rsync -a --delete --exclude='__pycache__' "$REPO/cpu/python/unicorn" "$APP/"
cp "$PROJECT_DIR/python/"*.py "$APP/"
fi

# PortQuarry's license and the licenses of the third-party software above (CPython and its libraries).
cp "$REPO/LICENSE" "$REPO/THIRD-PARTY-NOTICES.txt" "$CODESIGNING_FOLDER_PATH/"

# Games that come with the app, built from source for the guest's iOS 6 (games/buzzbee/README.md).
mkdir -p "$CODESIGNING_FOLDER_PATH/Games"
env -u SDKROOT -u IPHONEOS_DEPLOYMENT_TARGET -u MACOSX_DEPLOYMENT_TARGET \
    "$REPO/games/buzzbee/build.sh" "$CODESIGNING_FOLDER_PATH/Games/BuzzBee.ipa" >/dev/null

# Optional: ship a firmware archive inside the app so one package is all a tester installs.
rm -rf "$CODESIGNING_FOLDER_PATH/firmware"
if [ -n "$PQ_BUNDLED_FIRMWARE" ]; then
    [ -f "$PQ_BUNDLED_FIRMWARE" ] || { echo "error: $PQ_BUNDLED_FIRMWARE does not exist" >&2; exit 1; }
    mkdir -p "$CODESIGNING_FOLDER_PATH/firmware"
    cp "$PQ_BUNDLED_FIRMWARE" "$CODESIGNING_FOLDER_PATH/firmware/"
fi
