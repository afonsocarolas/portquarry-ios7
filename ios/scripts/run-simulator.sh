#!/bin/sh
# Build the app for the iOS Simulator, install it and launch it.
# Usage: run-simulator.sh <simulator UDID or name> [PQ_NAME=value ...]
set -e
cd "$(dirname "$0")/.."
DEVICE="$1"
shift
if [ "${PQ_IOS_NATIVE_ONLY:-1}" = "1" ]; then
    SPEC=project-native.yml
    PROJECT=PortQuarryNative.xcodeproj
    DERIVED=../build/ios-derived-native
else
    SPEC=project.yml
    PROJECT=PortQuarry.xcodeproj
    DERIVED=../build/ios-derived
fi
xcodegen generate --spec "$SPEC" >/dev/null
xcodebuild -project "$PROJECT" -scheme PortQuarry -sdk iphonesimulator -configuration Debug \
    -destination 'generic/platform=iOS Simulator' -derivedDataPath "$DERIVED" build > ../build/ios-build.log 2>&1 \
    || { grep -E 'error' ../build/ios-build.log | head -20; exit 1; }
xcrun simctl install "$DEVICE" "$DERIVED/Build/Products/Debug-iphonesimulator/PortQuarry.app"
for assignment in "$@"; do
    export "SIMCTL_CHILD_$assignment"
done
xcrun simctl launch --terminate-running-process "$DEVICE" dev.portquarry.ios
