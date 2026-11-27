# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Run the original iOS 5 Settings app using UIKit's standalone mode."""
import argparse
import math
import sys
from pathlib import Path

from emulate import Emulator
from guest_input import SYSTEM_EVENT_SERVICE
from macho import read_image


SPRINGBOARD = '/System/Library/CoreServices/SpringBoard.app/SpringBoard'
SETTINGS = '/Applications/Preferences.app/Preferences'
CAPABILITIES = 'GSCapabilities'
PUBLISHED_CAPABILITIES = b'GSCapabilitiesChanged'


def settings(root, frame, *, trace=False, stop_on_frame=False, input_fd=None, capabilities=None,
             pid=42, timeout=120):
    root = root.resolve(strict=True)
    dyld = read_image(root / 'usr/lib/dyld')
    def capture(name):
        nonlocal capabilities
        if name == PUBLISHED_CAPABILITIES:
            capabilities = springboard.shared_memory.snapshot(CAPABILITIES)

    if capabilities is None:
        springboard = Emulator(root=root, trace=trace, configured=True, timeout=timeout,
                               stop_on_notify=PUBLISHED_CAPABILITIES, on_notification=capture)
        springboard.run(read_image(root / SPRINGBOARD.lstrip('/')), dyld, [SPRINGBOARD], 120_000_000)
    if not capabilities or len(capabilities) > 32 * 1024:
        raise ValueError('missing or invalid SpringBoard device capabilities')

    app = Emulator(root=root, trace=trace, configured=True, frame_path=frame, input_fd=input_fd,
                   stop_on_frame=stop_on_frame, pid=pid, timeout=timeout)
    app.shared_memory.seed(CAPABILITIES, capabilities)
    for service in (b'com.apple.CARenderServer', b'com.apple.UIKit.statusbarserver', SYSTEM_EVENT_SERVICE):
        app.bootstrap_services[service] = 0
    # UIKit provides this mode for running without a SpringBoard event server.
    argv = [SETTINGS, '-RegisterForSystemEvents', 'YES']
    return app.run(read_image(root / SETTINGS.lstrip('/')), dyld, argv, 120_000_000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--frame', type=Path, required=True)
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--stop-on-frame', action='store_true')
    parser.add_argument('--input-stdin', action='store_true')
    parser.add_argument('--capabilities', type=Path, help='device capabilities from a running SpringBoard')
    parser.add_argument('--guest-pid', type=int, default=42)
    parser.add_argument('--timeout', type=float, default=120)
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error('--timeout must be finite and positive')
    if not 1 <= args.guest_pid <= 32767:
        parser.error('--guest-pid must be a positive Darwin process ID')
    args.frame.parent.mkdir(parents=True, exist_ok=True)
    try:
        capabilities = None
        if args.capabilities is not None:
            with args.capabilities.open('rb') as source:
                capabilities = source.read(32 * 1024 + 1)
        return settings(args.root, args.frame, trace=args.trace, stop_on_frame=args.stop_on_frame,
                        input_fd=sys.stdin.fileno() if args.input_stdin else None, capabilities=capabilities,
                        pid=args.guest_pid, timeout=args.timeout)
    except (OSError, ValueError) as exc:
        print(f'settings: {exc}', file=sys.stderr)
        return 125


if __name__ == '__main__':
    sys.exit(main())
