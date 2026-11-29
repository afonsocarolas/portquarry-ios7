#!/bin/sh
# Launch the installed app on a device with automation variables and collect its diagnostics.
# Usage: device-run.sh <device UDID> <seconds to wait> <output directory> NAME=value ...
set -e
DEVICE="$1"; WAIT="$2"; OUTPUT="$3"
shift 3
mkdir -p "$OUTPUT"
# Results of an earlier run must not pass for this one when the app cannot be started or read.
rm -f "$OUTPUT/status.json" "$OUTPUT/frame.png" "$OUTPUT/python.log"
JSON='{"PQ_CAPTURE":"1"'
for assignment in "$@"; do
    JSON="$JSON,\"${assignment%%=*}\":\"${assignment#*=}\""
done
JSON="$JSON}"
if ! xcrun devicectl device process launch --device "$DEVICE" --terminate-existing \
    --environment-variables "$JSON" dev.portquarry.ios >/dev/null 2>"$OUTPUT/launch.log"; then
    echo "the app could not be started; is the device unlocked? ($OUTPUT/launch.log)" >&2
    exit 1
fi
sleep "$WAIT"
for name in status.json frame.png python.log; do
    xcrun devicectl device copy from --device "$DEVICE" --domain-type appDataContainer \
        --domain-identifier dev.portquarry.ios --source "Documents/Diagnostics/$name" \
        --destination "$OUTPUT/$name" >/dev/null 2>&1 || true
done
cat "$OUTPUT/status.json" 2>/dev/null; echo
