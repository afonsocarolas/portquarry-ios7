# /// script
# requires-python = ">=3.10"
# dependencies = ["unicorn==2.1.4"]
# ///
"""Show the original SpringBoard framebuffer and forward mouse and button input."""
import argparse
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk


SPRINGBOARD = '/System/Library/CoreServices/SpringBoard.app/SpringBoard'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--frame', required=True, type=Path)
    parser.add_argument('--timeout', type=int, default=3600)
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--configured', action='store_true', help='start with a configured virtual device profile')
    args = parser.parse_args()
    firmware = args.root.resolve(strict=True)
    frame = args.frame.absolute()
    frame.parent.mkdir(parents=True, exist_ok=True)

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

    command = [sys.executable, str(Path(__file__).with_name('emulate.py')), '--root', str(firmware),
               '--argv0', SPRINGBOARD, '--dyld', str(firmware / 'usr/lib/dyld'),
               '--frame', str(frame), '--input-stdin', '--timeout', str(args.timeout),
               '--limit', '120000000', str(firmware / SPRINGBOARD.lstrip('/'))]
    if args.trace:
        command.append('--trace')
    if args.configured:
        command.append('--configured')
    seen = frame.stat().st_mtime_ns if frame.exists() else None
    guest = subprocess.Popen(command, stdin=subprocess.PIPE)
    active_photo = None

    def send(events):
        if guest.poll() is not None:
            return
        try:
            guest.stdin.write(events.encode('ascii'))
            guest.stdin.flush()
        except BrokenPipeError:
            pass

    def button(name):
        send(f'{name} down\n')
        root.after(90, lambda: send(f'{name} up\n'))

    def touch(phase, event):
        x = min(319, max(0, event.x))
        y = min(479, max(0, event.y))
        send(f'touch {phase} {x} {y}\n')

    ttk.Button(toolbar, text='Home', command=lambda: button('home')).grid(row=0, column=0)
    ttk.Button(toolbar, text='Power', command=lambda: button('power')).grid(row=0, column=2)
    screen.bind('<ButtonPress-1>', lambda event: touch('down', event))
    screen.bind('<B1-Motion>', lambda event: touch('move', event))
    screen.bind('<ButtonRelease-1>', lambda event: touch('up', event))
    root.bind('<Home>', lambda _event: button('home'))
    root.bind('<Escape>', lambda _event: button('power'))

    def refresh_frame():
        nonlocal active_photo, seen
        if frame.exists() and (stamp := frame.stat().st_mtime_ns) != seen:
            try:
                active_photo = tk.PhotoImage(file=str(frame)).subsample(2, 2)
            except tk.TclError:
                pass
            else:
                screen.itemconfigure(screen_image, image=active_photo)
                status.set('iOS 5.0 · 9A334')
                seen = stamp
        if (code := guest.poll()) is None:
            root.after(80, refresh_frame)
        else:
            status.set(f'Guest exited · {code}')

    root.after(80, refresh_frame)
    try:
        root.mainloop()
    finally:
        if guest.poll() is None:
            guest.terminate()
            try:
                guest.wait(timeout=2)
            except subprocess.TimeoutExpired:
                guest.kill()
                guest.wait()


if __name__ == '__main__':
    main()
