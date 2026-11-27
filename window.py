# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Show the original SpringBoard framebuffer and forward mouse and button input."""
import argparse
import json
import socket
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tempfile import TemporaryDirectory
from tkinter import ttk

from system_app import SETTINGS, SPRINGBOARD


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--frame', required=True, type=Path)
    parser.add_argument('--timeout', type=int, default=3600)
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--configured', action='store_true', help='start with a configured virtual device profile')
    parser.add_argument('--settings', action='store_true', help='run Settings in UIKit’s standalone mode')
    args = parser.parse_args()
    firmware = args.root.resolve(strict=True)
    frame = args.frame.absolute()
    frame.parent.mkdir(parents=True, exist_ok=True)
    temporary = TemporaryDirectory(prefix='portquarry-app-')
    app_directory = Path(temporary.name)
    app_frame = app_directory / 'settings.png'
    app = None
    app_visible = False
    app_pid = 42

    root = tk.Tk()
    root.title('PortQuarry')
    root.resizable(False, False)
    screen = tk.Canvas(root, width=320, height=480, bg='black', highlightthickness=0)
    screen.grid()
    screen_image = screen.create_image(0, 0, anchor='nw')
    status = tk.StringVar(value='Starting iOS 5.0…')
    toolbar = ttk.Frame(root, padding=(8, 6))
    toolbar.grid(sticky='ew')
    toolbar.columnconfigure(1, weight=1)
    ttk.Label(toolbar, textvariable=status, anchor='center').grid(row=0, column=1, padx=8)

    control, control_guest = socket.socketpair()
    control.setblocking(False)
    common_args = ['--root', str(firmware), '--frame', str(frame), '--input-stdin', '--timeout', str(args.timeout)]
    if args.settings:
        command = [sys.executable, str(Path(__file__).with_name('system_app.py')), *common_args]
    else:
        command = [sys.executable, str(Path(__file__).with_name('emulate.py')), *common_args,
                   '--argv0', SPRINGBOARD, '--dyld', str(firmware / 'usr/lib/dyld'),
                   '--launch-control-fd', str(control_guest.fileno()),
                   '--limit', '120000000', str(firmware / SPRINGBOARD.lstrip('/'))]
        if args.configured:
            command.append('--configured')
    if args.trace:
        command.append('--trace')
    seen = (frame, frame.stat().st_mtime_ns) if frame.exists() else None
    with control_guest:
        guest = subprocess.Popen(command, stdin=subprocess.PIPE,
                                 pass_fds=() if args.settings else (control_guest.fileno(),))
    active_photo = None
    requests = bytearray()

    def launch(request):
        nonlocal app, app_pid, app_visible
        if (request.get('program') != SETTINGS
                or not request.get('label', '').startswith('UIKitApplication:com.apple.Preferences[')):
            return 0
        capabilities = bytes.fromhex(request['capabilities'])
        if not 0 < len(capabilities) <= 32 * 1024:
            return 0
        reap_app()
        if app is None:
            if app_pid >= 32767:
                return 0
            pid = app_pid + 1
            seed = app_directory / 'capabilities.bin'
            seed.write_bytes(capabilities)
            app_frame.unlink(missing_ok=True)
            app_command = [sys.executable, str(Path(__file__).with_name('system_app.py')), '--root', str(firmware),
                           '--capabilities', str(seed), '--frame', str(app_frame), '--guest-pid', str(pid),
                           '--input-stdin', '--timeout', str(args.timeout)]
            if args.trace:
                app_command.append('--trace')
            app = subprocess.Popen(app_command, stdin=subprocess.PIPE)
            app_pid = pid
        app_visible = True
        return app_pid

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

    def reap_app():
        nonlocal app, app_visible
        if app is not None and (code := app.poll()) is not None:
            status = (code & 0xff) << 8 if code >= 0 else -code
            send(f'app_exit {app_pid} {status}\n', guest)
            app = None
            app_visible = False

    def button(name):
        nonlocal app_visible
        if app_visible:
            app_visible = False
        send(f'{name} down\n', guest)
        root.after(90, lambda: send(f'{name} up\n', guest))

    def touch(phase, event):
        x = min(319, max(0, event.x))
        y = min(479, max(0, event.y))
        process = app if app_visible and app_frame.exists() else guest
        send(f'touch {phase} {x} {y}\n', process)

    ttk.Button(toolbar, text='Home', command=lambda: button('home')).grid(row=0, column=0)
    ttk.Button(toolbar, text='Power', command=lambda: button('power')).grid(row=0, column=2)
    screen.bind('<ButtonPress-1>', lambda event: touch('down', event))
    screen.bind('<B1-Motion>', lambda event: touch('move', event))
    screen.bind('<ButtonRelease-1>', lambda event: touch('up', event))
    root.bind('<Home>', lambda _event: button('home'))
    root.bind('<Escape>', lambda _event: button('power'))

    def refresh_frame():
        nonlocal active_photo, app_visible, seen
        if not args.settings:
            try:
                poll_launches()
            except OSError:
                pass
        reap_app()
        source = app_frame if app_visible and app_frame.exists() else frame
        if source.exists() and (stamp := (source, source.stat().st_mtime_ns)) != seen:
            try:
                active_photo = tk.PhotoImage(file=str(source)).subsample(2, 2)
            except tk.TclError:
                pass
            else:
                screen.itemconfigure(screen_image, image=active_photo)
                status.set('Settings' if args.settings or source == app_frame else 'iOS 5.0 · 9A334')
                seen = stamp
        if (code := guest.poll()) is None or app_visible:
            root.after(80, refresh_frame)
        else:
            status.set(f'Guest exited · {code}')

    root.after(80, refresh_frame)
    try:
        root.mainloop()
    finally:
        control.close()
        for process in (app, guest):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        temporary.cleanup()


if __name__ == '__main__':
    main()
