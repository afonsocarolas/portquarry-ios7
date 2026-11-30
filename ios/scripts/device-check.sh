#!/bin/sh
# Run the scripted scenarios on a connected device and report each as PASS or FAIL.
# The app must be installed and hold a firmware; a game is optional (Documents/Apps).
# Usage: device-check.sh <device UDID> [output directory]
set -u
DEVICE="${1:?usage: device-check.sh <device UDID> [output directory]}"
OUTPUT="${2:-$(mktemp -d)}"
HERE="$(cd "$(dirname "$0")" && pwd)"
FAILED=0

# check <name> <seconds> <python expression over status `s` and log text `log`> NAME=value ...
check() {
    name="$1"; seconds="$2"; expectation="$3"
    shift 3
    "$HERE/device-run.sh" "$DEVICE" "$seconds" "$OUTPUT/$name" "$@" >/dev/null 2>&1
    if python3 - "$OUTPUT/$name" "$expectation" <<'PY'
import json, re, sys
from pathlib import Path


def most_frames(log):
    """The most frames that reached the screen in any one second."""
    return max([int(line.split()[1]) for line in log.splitlines() if line.startswith('frames:')] or [0])


def camera_range(log):
    """The brightest sample the device camera delivered, or 0 without a frame."""
    return max([int(value) for value in re.findall(r'device frame \d+: mean green \d+, range \d+-(\d+)', log)] or [0])


folder = Path(sys.argv[1])
try:
    s = json.loads((folder / 'status.json').read_text())
    log = (folder / 'python.log').read_text(errors='replace')
except (OSError, ValueError) as error:
    print(f'       no diagnostics: {error}')
    sys.exit(1)
sys.exit(0 if eval(sys.argv[2]) else 1)
PY
    then
        echo "PASS: $name"
    else
        echo "FAIL: $name (see $OUTPUT/$name)"
        FAILED=1
    fi
}

check settings 16 "s['phase'] == 'running Settings' and 'first frame' in log" \
    PQ_AUTORUN=settings "PQ_SCRIPT=wait:8;tap:160,361"
check settings-scroll 20 "s['phase'] == 'running Settings' and most_frames(log) >= 3" \
    PQ_AUTORUN=settings "PQ_SCRIPT=wait:8;swipe:160,400,160,120"
# General > About > Name: the keyboard slides in, drawn by the guest's own compositor like the rest.
check keyboard 60 "s['phase'] == 'running Settings' and most_frames(log) >= 5 and 'window capture' not in log" \
    PQ_AUTORUN=settings "PQ_SCRIPT=wait:8;tap:160,361;wait:6;tap:160,97;wait:6;tap:160,97;wait:16;tap:191,350;wait:6;tap:240,296"
# Stock apps without a button of their own in the launcher; each must start and draw.
check calculator 18 "s['phase'].startswith('running') and 'first frame' in log" \
    PQ_AUTORUN=system:com.apple.calculator "PQ_SCRIPT=wait:8;tap:43,264;wait:2;tap:277,325;wait:2;tap:120,264;wait:2;tap:277,420"
# Add a note, type on the original keyboard, save it with Done.
check notes 36 "s['phase'].startswith('running') and 'first frame' in log and 'unsupported BSD syscall' not in log" \
    PQ_AUTORUN=system:com.apple.mobilenotes "PQ_SCRIPT=wait:8;tap:300,41;wait:6;tap:192,349;wait:1;tap:240,295;wait:2;tap:290,41;wait:4"
check contacts 22 "s['phase'].startswith('running') and 'first frame' in log" \
    PQ_AUTORUN=system:com.apple.MobileAddressBook "PQ_SCRIPT=wait:8;tap:300,41"
check mail 26 "s['phase'].startswith('running') and 'first frame' in log" \
    PQ_AUTORUN=system:com.apple.mobilemail "PQ_SCRIPT=wait:16;tap:160,380"
# The torch is on because a phone lying on a desk sees only black through its back camera; the
# first run on a device waits for someone to allow the camera.
check camera 50 "s['phase'].startswith('running') and 'viewfinder layer installed' in log and camera_range(log) > 32 and 'handed to the photo library' in log" \
    PQ_AUTORUN=system:com.apple.camera PQ_CAMERA=torch "PQ_SCRIPT=wait:22;tap:160,455;wait:20"
check photos 20 "s['phase'] == 'running Photos' and s['frames'] >= 1" PQ_AUTORUN=photos
check safari 22 "s['phase'] == 'running Safari' and s['frames'] >= 1" PQ_AUTORUN=safari
# Unlocking and opening an app are animated: several frames must arrive within one second.
check home 70 "'SpringBoard drew its first frame' in log and 'Preferences[backboard] as guest' in log and 'is on screen' in log and s['phase'] == 'running iOS 6' and most_frames(log) >= 5" \
    PQ_AUTORUN=home "PQ_SCRIPT=wait:30;swipe:50,430,245,430;wait:14;tap:274,327;wait:12;home"
check game 26 "s['phase'].startswith('running') and s['fps'] >= 30" PQ_AUTORUN=app "PQ_SCRIPT=wait:14;tap:160,240"
check buzzbee 30 "s['phase'] == 'running BuzzBee' and s['fps'] >= 30 and 'BuzzBee: score 5' in log" PQ_AUTORUN=buzzbee PQ_AUTOPLAY=buzzbee
echo "diagnostics: $OUTPUT"
exit $FAILED
