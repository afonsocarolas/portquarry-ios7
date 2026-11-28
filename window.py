# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Show the iOS framebuffer and forward mouse and button input."""
import argparse
import base64
import json
import math
import signal
import socket
import struct
import subprocess
import tkinter as tk
import zlib
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from tkinter import ttk

from firmware_profile import IOS6, SYSTEM_VERSION, read_firmware_profile
from guest_app_bundle import prepare_app
from guest_files import GuestFiles, app_paths
from guest_installation import GuestInstallation
from guest_photos_bridge import PHOTOS_IDENTIFIER
from guest_power import add_battery_arguments
from guest_wallpaper_bridge import WallpaperChangeMonitor
from host_firmware import open_firmware
from host_process import portquarry_command
from system_app import SETTINGS, SPRINGBOARD, guest_env_assignment


def brightness_overlay(alpha):
    """A black RGBA PNG that dims the guest canvas without changing its framebuffer."""
    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))

    scanline = bytes(1) + bytes((0, 0, 0, alpha)) * 320
    header = b'\x89PNG\r\n\x1a\n'
    png = (header + chunk(b'IHDR', struct.pack('>2I5B', 320, 480, 8, 6, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(scanline * 480)) + chunk(b'IEND', b''))
    return base64.b64encode(png).decode('ascii')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path, help='mounted firmware directory or root disk image')
    parser.add_argument('--frame', required=True, type=Path)
    parser.add_argument('--timeout', type=int, default=3600)
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--configured', action='store_true', help='start with a configured virtual device profile')
    add_battery_arguments(parser)
    parser.add_argument('--network', action='store_true', help='let guest apps use host TCP and UDP')
    parser.add_argument('--data-dir', type=Path, help='keep guest app and system data between launches')
    parser.add_argument('--open-url', metavar='URL', help='send an HTTP or HTTPS URL to the iOS 6 app at launch')
    parser.add_argument('--host-gles', '--host-gles1', dest='host_gles1', action='store_true',
                        help='translate supported OpenGL ES calls for local iOS 6 apps')
    parser.add_argument('--host-openal', action='store_true', help='play supported local iOS 6 OpenAL sound effects')
    parser.add_argument('--host-audioqueue', action='store_true', help='stream supported local iOS 6 AudioQueue output')
    parser.add_argument('--trust-anchor', type=Path, action='append', default=[], metavar='CA',
                        help='add a PEM or DER trust anchor to guest apps (repeatable)')
    parser.add_argument('--guest-arg', action='append', default=[], help='append an argument to the standalone app')
    parser.add_argument('--guest-env', action='append', default=[], type=guest_env_assignment, metavar='NAME=VALUE',
                        help='set an environment variable only in the standalone iOS process')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--settings', action='store_true', help='run Settings in UIKit’s standalone mode')
    mode.add_argument('--system-app', metavar='BUNDLE_ID', help='open an application from the firmware')
    mode.add_argument('--run-app', type=Path, metavar='PATH', help='launch a local IPA or app bundle directly')
    mode.add_argument('--app', type=Path, action='append', default=[], metavar='PATH',
                      help='add a local IPA or app bundle to the SpringBoard home screen (repeatable)')
    args = parser.parse_args()
    if (args.guest_arg or args.guest_env) and not (args.run_app or args.settings or args.system_app):
        parser.error('--guest-arg and --guest-env require a standalone application')
    if args.open_url is not None and (not args.system_app or not args.network):
        parser.error('--open-url requires --system-app and --network')
    wants_host_audio_or_graphics = args.host_gles1 or args.host_openal or args.host_audioqueue
    if wants_host_audio_or_graphics and not (args.run_app or args.app):
        parser.error('host graphics and audio options require a local app')
    if args.trust_anchor and not args.network:
        parser.error('--trust-anchor requires --network')

    try:
        with ExitStack() as stack:
            firmware = stack.enter_context(open_firmware(args.root))
            profile = read_firmware_profile(firmware / SYSTEM_VERSION.lstrip('/'))
            if wants_host_audio_or_graphics and profile != IOS6:
                raise ValueError('host graphics and audio require iPhone3,1 iOS 6.0 firmware (10A403)')
            bundles = [stack.enter_context(prepare_app(path, ios_version=profile.version)) for path in args.app]
            direct = (stack.enter_context(prepare_app(args.run_app, ios_version=profile.version))
                      if args.run_app else None)
            app_directory = Path(stack.enter_context(TemporaryDirectory(prefix='portquarry-window-')))
            simulate(args, firmware, profile, bundles, direct, app_directory)
    except (OSError, ValueError) as error:
        parser.exit(125, f'window: {error}\n')


def simulate(args, firmware, profile, bundles, direct, app_directory):
    frame = args.frame.absolute()
    frame.parent.mkdir(parents=True, exist_ok=True)
    app_catalog = {SETTINGS: ('com.apple.Preferences', 'Settings', None)}
    identifiers = {'com.apple.Preferences'}
    if profile == IOS6:
        filesystem = GuestFiles(firmware)
        try:
            system_apps = GuestInstallation(filesystem).system_applications()
        finally:
            filesystem.close()
        for identifier, info in system_apps.items():
            if identifier in identifiers:
                continue
            program = f"{info['Path']}/{info['CFBundleExecutable']}"
            name = info.get('CFBundleDisplayName') or info.get('CFBundleName')
            app_catalog[program] = (identifier, name if isinstance(name, str) else identifier, None)
            identifiers.add(identifier)
    for bundle in bundles:
        if bundle.identifier in identifiers:
            raise ValueError(f'duplicate app identifier {bundle.identifier}')
        identifiers.add(bundle.identifier)
        _, path = app_paths(bundle)
        app_catalog[f'{path}/{bundle.executable.name}'] = (bundle.identifier, bundle.name, bundle.path)
    apps = {}
    pending_app_frames = set()
    displayed_app_pids = set()
    visible_app = None
    last_pid = 42

    root = tk.Tk()
    root.title('PortQuarry')
    root.resizable(False, False)
    screen = tk.Canvas(root, width=320, height=480, bg='black', highlightthickness=0)
    screen.grid()
    screen_image = screen.create_image(0, 0, anchor='nw')
    brightness_image = screen.create_image(0, 0, anchor='nw', state='hidden')
    brightness_photo = None
    brightness_alpha = 0
    brightness_stamp = None
    brightness_path = (args.data_dir.expanduser().resolve() / '.portquarry-brightness'
                       if args.data_dir is not None else None)
    status = tk.StringVar(value=f'Starting iOS {profile.version}…')
    toolbar = ttk.Frame(root, padding=(8, 6))
    toolbar.grid(sticky='ew')
    toolbar.columnconfigure(1, weight=1)
    ttk.Label(toolbar, textvariable=status, anchor='center').grid(row=0, column=1, padx=8)

    control, control_guest = socket.socketpair()
    control.setblocking(False)
    common_args = ['--root', str(firmware), '--frame', str(frame), '--input-stdin', '--timeout', str(args.timeout)]
    battery_args = ['--battery-level', str(args.battery_level), '--battery-state', args.battery_state]
    if args.battery_percentage:
        battery_args.append('--battery-percentage')
    common_args.extend(battery_args)
    standalone = args.settings or args.system_app or direct is not None
    wallpaper_monitor = (WallpaperChangeMonitor(args.data_dir) if profile == IOS6 and args.data_dir is not None
                         and not standalone else None)
    network_args = ['--network', *(f'--trust-anchor={path}' for path in args.trust_anchor)] if args.network else []
    app_options = []
    if args.host_gles1:
        app_options.append('--host-gles')
    if args.host_openal:
        app_options.append('--host-openal')
    if args.host_audioqueue:
        app_options.append('--host-audioqueue')
    if standalone:
        command = portquarry_command('system-app', *common_args)
        if args.data_dir is not None:
            command.extend(['--data-dir', str(args.data_dir)])
        if direct is not None:
            command.extend(['--app', str(direct.path), *app_options])
        if args.system_app:
            command.extend(['--system-app', args.system_app])
        if args.open_url is not None:
            command.extend(['--open-url', args.open_url])
        command.extend(f'--guest-arg={argument}' for argument in args.guest_arg)
        command.extend(f'--guest-env={assignment}' for assignment in args.guest_env)
        command.extend(network_args)
    else:
        command = portquarry_command(
            'emulate', *common_args, '--argv0', SPRINGBOARD, '--dyld', str(firmware / 'usr/lib/dyld'),
            '--launch-control-fd', str(control_guest.fileno()), '--limit', '120000000',
            str(firmware / SPRINGBOARD.lstrip('/')),
        )
        if args.configured:
            command.append('--configured')
        if profile == IOS6:
            command.extend(['--workspace-frame-directory', str(app_directory)])
            if args.data_dir is not None:
                command.extend(['--wallpaper-directory', str(args.data_dir)])
        for bundle in bundles:
            command.extend(['--installed-app', str(bundle.path)])
    if args.trace:
        command.append('--trace')
    seen = (frame, frame.stat().st_mtime_ns) if frame.exists() else None
    with control_guest:
        guest = subprocess.Popen(command, stdin=subprocess.PIPE,
                                 pass_fds=() if standalone else (control_guest.fileno(),))
    active_photo = None
    requests = bytearray()
    shutting_down = False

    def launch(request):
        nonlocal last_pid, visible_app
        program = request['program']
        target = app_catalog.get(program)
        if target is None or not request.get('label', '').startswith(f'UIKitApplication:{target[0]}['):
            return 0
        capabilities = bytes.fromhex(request['capabilities'])
        if not 0 < len(capabilities) <= 32 * 1024:
            return 0
        reap_apps()
        if program not in apps:
            if args.data_dir is not None:
                for _, _, process in tuple(apps.values()):
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=8)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                reap_apps()
            if last_pid >= 32767:
                return 0
            pid = last_pid + 1
            seed = app_directory / f'{pid}.bin'
            seed.write_bytes(capabilities)
            app_frame = app_directory / f'{pid}.png'
            app_command = portquarry_command(
                'system-app', '--root', str(firmware), '--capabilities', str(seed), '--frame', str(app_frame),
                '--guest-pid', str(pid), '--input-stdin', '--timeout', str(args.timeout),
                *battery_args,
            )
            if args.data_dir is not None:
                app_command.extend(['--data-dir', str(args.data_dir)])
            if target[2] is not None:
                app_command.extend(['--app', str(target[2]), *app_options])
            elif program != SETTINGS:
                app_command.extend(['--system-app', target[0]])
            app_command.extend(network_args)
            if args.trace:
                app_command.append('--trace')
            process = subprocess.Popen(app_command, stdin=subprocess.PIPE)
            apps[program] = (pid, app_frame, process)
            last_pid = pid
        visible_app = program
        pid = apps[program][0]
        if profile == IOS6:
            pending_app_frames.add(pid)
        return pid

    def poll_launches():
        try:
            chunk = control.recv(8192)
        except BlockingIOError:
            return
        if not chunk:
            return
        requests.extend(chunk)
        if len(requests) > 8192:
            requests.clear()
            control.sendall(b'0\n')
        while (end := requests.find(b'\n')) >= 0:
            payload = bytes(requests[:end])
            del requests[:end + 1]
            try:
                pid = launch(json.loads(payload))
            except (OSError, ValueError, TypeError, AttributeError, KeyError):
                pid = 0
            control.sendall(f'{pid}\n'.encode())

    def send(events, process):
        if process.poll() is not None:
            return
        try:
            process.stdin.write(events.encode('ascii'))
            process.stdin.flush()
        except BrokenPipeError:
            pass

    def reap_apps():
        nonlocal visible_app
        for program, (pid, _, process) in tuple(apps.items()):
            if (code := process.poll()) is None:
                continue
            exit_status = (code & 0xff) << 8 if code >= 0 else -code
            send(f'app_exit {pid} {exit_status}\n', guest)
            pending_app_frames.discard(pid)
            displayed_app_pids.discard(pid)
            del apps[program]
            if visible_app == program:
                visible_app = None

    def button(name):
        nonlocal visible_app
        if visible_app is not None:
            pid, _, process = apps[visible_app]
            if pid in pending_app_frames and pid not in displayed_app_pids:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
        visible_app = None
        send(f'{name} down\n', guest)
        root.after(90, lambda: send(f'{name} up\n', guest))

    def touch(phase, event):
        x = min(319, max(0, event.x))
        y = min(479, max(0, event.y))
        if visible_app is None:
            send(f'touch {phase} {x} {y}\n', guest)
        else:
            _, app_frame, process = apps[visible_app]
            if app_frame.exists():
                send(f'touch {phase} {x} {y}\n', process)

    ttk.Button(toolbar, text='Home', command=lambda: button('home')).grid(row=0, column=0)
    ttk.Button(toolbar, text='Power', command=lambda: button('power')).grid(row=0, column=2)
    screen.bind('<ButtonPress-1>', lambda event: touch('down', event))
    screen.bind('<B1-Motion>', lambda event: touch('move', event))
    screen.bind('<ButtonRelease-1>', lambda event: touch('up', event))
    root.bind('<Home>', lambda _event: button('home'))
    root.bind('<Escape>', lambda _event: button('power'))

    def refresh_frame():
        nonlocal active_photo, seen, brightness_photo, brightness_alpha, brightness_stamp
        if shutting_down:
            root.destroy()
            return
        if not standalone:
            try:
                poll_launches()
            except OSError:
                pass
        reap_apps()
        if wallpaper_monitor is not None and wallpaper_monitor.poll():
            send('wallpaper_changed\n', guest)
        source = frame
        title = f'iOS {profile.version} · {profile.build}'
        if direct is not None:
            title = direct.name
        elif args.settings:
            title = 'Settings'
        elif args.system_app:
            title = {'com.apple.mobilesafari': 'Safari', PHOTOS_IDENTIFIER: 'Photos'}.get(args.system_app, args.system_app)
        if visible_app is not None:
            _, app_frame, _ = apps[visible_app]
            if app_frame.exists():
                source = app_frame
                title = app_catalog[visible_app][1]
        if source.exists() and (stamp := (source, source.stat().st_mtime_ns)) != seen:
            try:
                active_photo = tk.PhotoImage(file=str(source)).subsample(2, 2)
            except tk.TclError:
                pass
            else:
                screen.itemconfigure(screen_image, image=active_photo)
                status.set(title)
                seen = stamp
        if brightness_path is not None:
            try:
                stamp = brightness_path.stat().st_mtime_ns
            except OSError:
                stamp = None
            if stamp != brightness_stamp:
                try:
                    level = float(brightness_path.read_text()) if stamp is not None else 1.0
                    if not math.isfinite(level) or not 0 <= level <= 1:
                        raise ValueError('invalid brightness')
                except (OSError, ValueError):
                    level = 1.0
                alpha = round(220 * (1 - level))
                if alpha != brightness_alpha:
                    if alpha:
                        brightness_photo = tk.PhotoImage(data=brightness_overlay(alpha), format='png')
                        screen.itemconfigure(brightness_image, image=brightness_photo, state='normal')
                    else:
                        screen.itemconfigure(brightness_image, state='hidden')
                        brightness_photo = None
                    brightness_alpha = alpha
                brightness_stamp = stamp
        if visible_app is not None:
            pid, app_frame, _ = apps[visible_app]
            if pid in pending_app_frames and seen is not None and seen[0] == app_frame:
                send(f'app_ready {pid}\n', guest)
                pending_app_frames.remove(pid)
                displayed_app_pids.add(pid)
        if (code := guest.poll()) is not None and visible_app is None:
            status.set(f'Guest exited · {code}')
        root.after(80, refresh_frame)

    def stop(_signal, _frame):
        nonlocal shutting_down
        shutting_down = True

    root.after(80, refresh_frame)
    previous_sigterm = signal.signal(signal.SIGTERM, stop)
    try:
        root.mainloop()
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        control.close()
        for process in [guest, *(process for _, _, process in apps.values())]:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8 if args.data_dir is not None else 2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == '__main__':
    main()
