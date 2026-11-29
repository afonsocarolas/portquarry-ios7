# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Run an iOS application using UIKit's standalone mode."""
import argparse
import math
import os
import signal
import sys
import threading
import time
from contextlib import closing, nullcontext
from pathlib import Path

import guest_profile
from emulate import Emulator
from firmware_profile import CAPABILITIES, IOS6, SYSTEM_VERSION, read_firmware_profile
from guest_app_bundle import prepare_app
from guest_files import GuestDataVolume, GuestFiles, app_paths
from guest_input import SYSTEM_EVENT_SERVICE, open_url_event
from guest_installation import GuestInstallation
from guest_photo_privacy import CAMERA_PATH, PHOTOS_PATH
from guest_photos_bridge import PHOTOS_IDENTIFIER
from guest_power import Battery, add_battery_arguments
from guest_status_bar import STATUS_BAR_SERVICE, GuestStatusBar
from guest_trust import read_trust_anchor
from macho import read_image


SPRINGBOARD = '/System/Library/CoreServices/SpringBoard.app/SpringBoard'
SETTINGS = '/Applications/Preferences.app/Preferences'
MAIL = '/Applications/MobileMail.app/MobileMail'
PUBLISHED_CAPABILITIES = b'GSCapabilitiesChanged'


def run_app(root, frame, *, bundle=None, system_app=None, trace=False, stop_on_frame=False, input_fd=None,
            capabilities=None, guest_args=(), guest_environment=(), pid=42, timeout=120,
            network=False, trust_anchors=(), host_gles1=False, open_url=None, host_openal=False, host_audioqueue=False,
            battery=Battery(), data_dir=None, experimental_configd=False, gate=None):
    root = root.resolve(strict=True)
    if bundle is not None and system_app is not None:
        raise ValueError('choose either an imported application or a firmware application')
    profile = read_firmware_profile(root / SYSTEM_VERSION.lstrip('/'))
    initial_event = None
    if open_url is not None:
        if profile != IOS6 or not network:
            raise ValueError('opening a URL requires iOS 6 and guest network access')
        initial_event = open_url_event(open_url)
    home = None
    program = SETTINGS
    if bundle is not None:
        home, bundle_path = app_paths(bundle)
        executable = bundle.executable
        program = f'{bundle_path}/{executable.name}'
    else:
        filesystem = GuestFiles(root)
        if system_app is not None:
            record = GuestInstallation(filesystem).system_applications().get(system_app)
            if record is None:
                raise ValueError(f'firmware application not found: {system_app}')
            program = f"{record['Path']}/{record['CFBundleExecutable']}"
        executable = filesystem.path(program)
    if profile == IOS6 and program == MAIL:
        # Mail asks the system's network configuration store about reachability as it starts and
        # does not survive its absence, so it always runs with the virtual network and that store.
        network = experimental_configd = True
    image = read_image(executable)
    dyld = read_image(root / 'usr/lib/dyld')

    def capture(name):
        nonlocal capabilities
        if name == PUBLISHED_CAPABILITIES:
            capabilities = springboard.shared_memory.snapshot(CAPABILITIES)

    seed_board_capabilities = capabilities is None and profile == IOS6
    if capabilities is None and not seed_board_capabilities:
        springboard = Emulator(root=root, trace=trace, configured=True, timeout=timeout,
                               stop_on_notify=PUBLISHED_CAPABILITIES, on_notification=capture, battery=battery)
        springboard.run(read_image(root / SPRINGBOARD.lstrip('/')), dyld, [SPRINGBOARD], 120_000_000)
    if not seed_board_capabilities and (not capabilities or len(capabilities) > 32 * 1024):
        raise ValueError('missing or invalid SpringBoard device capabilities')

    if system_app == PHOTOS_IDENTIFIER and profile != IOS6:
        raise ValueError('Photos requires iPhone3,1 iOS 6.0 (10A403) firmware')
    settings_assets = profile == IOS6 and program == SETTINGS
    library_client = profile == IOS6 and (program in (PHOTOS_PATH, CAMERA_PATH) or settings_assets)
    if data_dir is not None or library_client:
        volume_context = closing(GuestDataVolume(root, persistent_directory=data_dir))
    else:
        volume_context = nullcontext()
    with volume_context as volume:
        app = Emulator(root=root, trace=trace, configured=True, frame_path=frame, input_fd=input_fd,
                       stop_on_frame=stop_on_frame, pid=pid, timeout=timeout, data_volume=volume,
                       installed_apps=(bundle,) if bundle is not None else (), app_home=home, network=network,
                       trust_anchors=trust_anchors, guest_environment=guest_environment,
                       host_gles1=host_gles1, initial_event=initial_event, host_openal=host_openal,
                       host_audioqueue=host_audioqueue, battery=battery,
                       experimental_configd=experimental_configd, gate=gate)
        if capabilities is not None:
            app.shared_memory.seed(CAPABILITIES, capabilities)
        app.status_bar = GuestStatusBar(profile, battery)
        for service in (b'com.apple.CARenderServer', STATUS_BAR_SERVICE, SYSTEM_EVENT_SERVICE):
            app.bootstrap_services[service] = 0
        # UIKit provides this mode for running without a SpringBoard event server.
        argv = [program, '-RegisterForSystemEvents', 'YES', *guest_args]
        if library_client:
            from guest_photos_session import run_photos_session
            return run_photos_session(app, volume, image, dyld, argv, 120_000_000,
                                      seed_board_capabilities=seed_board_capabilities)
        if volume is not None:
            return run_persistent_app(app, image, dyld, argv, seed_board_capabilities)
        return app.run(image, dyld if image.interpreter else None, argv, 120_000_000,
                       seed_board_capabilities=seed_board_capabilities)


def run_persistent_app(app, image, dyld, argv, seed_board_capabilities):
    closing_session = False

    def stop(_signal, _frame):
        nonlocal closing_session
        # Finish the current Unicorn slice, then close files and save the
        # data volume at a Python scheduler boundary.
        closing_session = True

    # Signal handlers belong to the main thread; a guest on another thread is stopped by its host.
    main_thread = threading.current_thread() is threading.main_thread()
    previous = signal.signal(signal.SIGTERM, stop) if main_thread else None
    try:
        with closing(app.run_steps(image, dyld if image.interpreter else None, argv, 120_000_000,
                                   seed_board_capabilities=seed_board_capabilities)) as guest, \
                guest_profile.start(lambda: os.fsdecode(app.process_name)) as profile:
            while not closing_session:
                if profile is not None:
                    profile.tick()
                try:
                    active = next(guest)
                except StopIteration as result:
                    return result.value
                if not active:
                    app.pause_until_wake(0.005)
        return 0
    finally:
        if main_thread:
            signal.signal(signal.SIGTERM, previous)


def guest_env_assignment(value):
    name, separator, _ = value.partition('=')
    if not separator or not name.isascii() or not name.isidentifier():
        raise argparse.ArgumentTypeError('expected a guest environment variable in NAME=VALUE form')
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--frame', type=Path, required=True)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--app', type=Path, help='launch a local IPA or app bundle instead of Settings')
    source.add_argument('--system-app', metavar='BUNDLE_ID', help='launch an application from the firmware')
    parser.add_argument('--guest-arg', action='append', default=[], help='append an argument to the iOS app')
    parser.add_argument('--guest-env', action='append', default=[], type=guest_env_assignment, metavar='NAME=VALUE',
                        help='set an environment variable only in the iOS process')
    parser.add_argument('--network', action='store_true', help='let the iOS app use host TCP and UDP')
    parser.add_argument('--experimental-configd', action='store_true',
                        help='try the unfinished iOS 6 network dynamic store')
    parser.add_argument('--data-dir', type=Path, help='keep guest app and system data between launches')
    parser.add_argument('--host-gles', '--host-gles1', dest='host_gles1', action='store_true',
                        help='translate supported iOS 6 OpenGL ES calls through macOS CGL')
    parser.add_argument('--host-openal', action='store_true', help='play supported iOS 6 OpenAL effects through macOS')
    parser.add_argument('--host-audioqueue', action='store_true', help='play supported iOS 6 AudioQueue buffers through macOS')
    parser.add_argument('--open-url', metavar='URL', help='send an HTTP or HTTPS URL to the iOS 6 app at launch')
    parser.add_argument('--trust-anchor', type=Path, action='append', default=[], metavar='CA',
                        help='add a PEM or DER trust anchor to the guest app (repeatable)')
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--stop-on-frame', action='store_true')
    parser.add_argument('--input-stdin', action='store_true')
    parser.add_argument('--capabilities', type=Path, help='device capabilities from a running SpringBoard')
    parser.add_argument('--guest-pid', type=int, default=42)
    parser.add_argument('--timeout', type=float, default=120)
    add_battery_arguments(parser)
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error('--timeout must be finite and positive')
    if not 1 <= args.guest_pid <= 32767:
        parser.error('--guest-pid must be a positive Darwin process ID')
    if args.trust_anchor and not args.network:
        parser.error('--trust-anchor requires --network')
    if args.experimental_configd and not args.network:
        parser.error('--experimental-configd requires --network')
    if args.open_url is not None and not args.network:
        parser.error('--open-url requires --network')
    args.frame.parent.mkdir(parents=True, exist_ok=True)
    try:
        capabilities = None
        trust_anchors = tuple(cert for path in args.trust_anchor for cert in read_trust_anchor(path))
        if args.capabilities is not None:
            with args.capabilities.open('rb') as source:
                capabilities = source.read(32 * 1024 + 1)
        profile = read_firmware_profile(args.root / SYSTEM_VERSION.lstrip('/'))
        with (prepare_app(args.app, ios_version=profile.version) if args.app else nullcontext()) as bundle:
            return run_app(args.root, args.frame, bundle=bundle, system_app=args.system_app, trace=args.trace,
                           stop_on_frame=args.stop_on_frame,
                           input_fd=sys.stdin.fileno() if args.input_stdin else None, capabilities=capabilities,
                           guest_args=args.guest_arg, guest_environment=(item.split('=', 1) for item in args.guest_env),
                           pid=args.guest_pid, timeout=args.timeout, network=args.network,
                           trust_anchors=trust_anchors, host_gles1=args.host_gles1, open_url=args.open_url,
                           host_openal=args.host_openal, host_audioqueue=args.host_audioqueue,
                           battery=Battery(args.battery_level, args.battery_state, args.battery_percentage),
                           data_dir=args.data_dir, experimental_configd=args.experimental_configd)
    except (OSError, ValueError) as exc:
        print(f'app: {exc}', file=sys.stderr)
        return 125


if __name__ == '__main__':
    sys.exit(main())
