#!/bin/sh
# Build an unsigned PortQuarry.ipa for physical devices.
# Sign it with your own identity (Xcode, AltStore, SideStore, ...) before installing.
# Usage: build-ipa.sh [output.ipa]
set -e
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
OUTPUT="${1:-$REPO/build/dist/PortQuarry-iOS-arm64-unsigned.ipa}"
case "$OUTPUT" in
    /*) ;;
    *) OUTPUT="$PWD/$OUTPUT" ;;
esac
cd "$REPO/ios"
DERIVED=../build/ios-derived-device
xcodegen generate >/dev/null
xcodebuild -project PortQuarry.xcodeproj -scheme PortQuarry -sdk iphoneos -configuration Release \
    -destination 'generic/platform=iOS' -derivedDataPath "$DERIVED" \
    CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY="" build > ../build/ios-device-build.log 2>&1 \
    || { grep -E 'error' ../build/ios-device-build.log | head -20; exit 1; }
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
mkdir "$STAGE/Payload"
cp -R "$DERIVED/Build/Products/Release-iphoneos/PortQuarry.app" "$STAGE/Payload/"
mkdir -p "$(dirname "$OUTPUT")"
rm -f "$OUTPUT"
(cd "$STAGE" && zip -qry "$OUTPUT" Payload)
(cd "$(dirname "$OUTPUT")" && shasum -a 256 "$(basename "$OUTPUT")" > "$(basename "$OUTPUT").sha256")
echo "$OUTPUT"
