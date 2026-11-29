"""Save the original SpringBoard in one host process and go on with it in another.

Usage: check_hibernation.py --root FIRMWARE [--output DIRECTORY]

Needs the interpreter (PYTHONPATH=cpu/python). The first process starts SpringBoard, unlocks it,
opens Settings, has the session save the guest and ends without any cleanup, as an app does that
is removed from memory. The second finds the saved guest, must show the Home screen within a few
seconds, and then opens Settings from its icon and returns with the Home button.
"""
import argparse
import _thread
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from check_home_session import SETTINGS_ICON, Screen, settings_root
from check_springboard_home import shows_home, shows_lock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from home_session import HomeSession  # noqa: E402

RESTORED_WITHIN = 6.0


def drive(args, steps):
    """Runs a session and `steps(session, screen, send, wait, titles)` beside it."""
    screen, titles, failure = Screen(), [], []
    session = HomeSession(args.root, screen.deliver, data_dir=args.data, hibernation=args.saved, network=True,
                          on_title=titles.append)
    read, write = os.pipe()
    started = time.monotonic()

    def send(line):
        os.write(write, line.encode() + b'\n')

    def wait(label, predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rows = screen.rows()
            if rows is not None and predicate(rows):
                screen.save(args.output / f"{args.phase}-{label.replace(' ', '-')}.png", rows)
                return time.monotonic() - started
            time.sleep(0.05)
        rows = screen.rows()
        if rows is not None:
            screen.save(args.output / f'{args.phase}-failed.png', rows)
        raise RuntimeError(f'the session never displayed {label} ({screen.count} frames arrived)')

    def work():
        try:
            steps(session, screen, send, wait, titles)
        except BaseException as error:  # noqa: BLE001 - reported from the main thread
            failure.append(error)
        _thread.interrupt_main()

    threading.Thread(target=work, daemon=True).start()
    try:
        session.run(read)
    except KeyboardInterrupt:
        pass
    if failure:
        raise failure[0]


def tap(send, point):
    send(f'touch down {point[0]} {point[1]}')
    time.sleep(0.24)
    send(f'touch up {point[0]} {point[1]}')


def save_steps(session, screen, send, wait, titles):
    wait('SpringBoard', lambda rows: shows_lock(rows) or shows_home(rows), 270)
    time.sleep(4)
    send('touch down 50 430')
    time.sleep(0.16)
    for x in range(63, 252, 11):
        send(f'touch move {x} 430')
        time.sleep(0.11)
    time.sleep(0.6)
    send('touch up 245 430')
    wait('unlocked Home', shows_home, 90)
    time.sleep(6)
    tap(send, SETTINGS_ICON)
    wait('Settings', lambda rows: bool(titles) and titles[-1] == 'Settings' and settings_root(rows), 120)
    time.sleep(3)
    assert session.hibernate(), 'the session did not save SpringBoard'
    print('PASS: SpringBoard was saved while Settings was open', flush=True)
    sys.stdout.flush()
    os._exit(0)  # no cleanup: the saved guest must be usable as it is


def resume_steps(session, screen, send, wait, titles):
    shown = wait('restored Home', shows_home, 60)
    assert shown <= RESTORED_WITHIN, f'the Home screen took {shown:.1f} s to come back'
    assert not session.hibernation.exists(), 'the saved guest was not used up'
    print(f'PASS: the saved SpringBoard showed the Home screen {shown:.1f} s after the session started', flush=True)
    time.sleep(3)
    # Turn a page and back: the compositor and the touch path are alive.
    before = screen.count
    for x1, x2 in ((260, 60), (60, 260)):
        send(f'touch down {x1} 240')
        for step in range(1, 13):
            time.sleep(0.03)
            send(f'touch move {x1 + (x2 - x1) * step // 12} 240')
        send(f'touch up {x2} 240')
        time.sleep(3)
    assert screen.count - before >= 10, f'turning pages drew only {screen.count - before} frames'
    wait('Home after turning pages', shows_home, 30)
    tap(send, SETTINGS_ICON)
    wait('Settings from the restored Home', lambda rows: bool(titles) and titles[-1] == 'Settings' and settings_root(rows), 120)
    time.sleep(4)
    send('home down')
    time.sleep(0.09)
    send('home up')
    wait('Home after the Home button', lambda rows: titles[-1] is None and shows_home(rows), 60)
    print('PASS: the restored SpringBoard turned pages, launched Settings and came back with the Home button',
          flush=True)
    # Saving again and going on in the same process: the file must disappear when the guest runs on.
    time.sleep(3)
    assert session.hibernate() and session.hibernation.exists(), 'the restored SpringBoard could not be saved again'
    session.thaw()
    assert not session.hibernation.exists(), 'a guest that runs on left its saved file behind'
    time.sleep(2)
    tap(send, SETTINGS_ICON)
    wait('Settings after saving and going on', lambda rows: titles[-1] == 'Settings' and settings_root(rows), 120)
    print('PASS: a saved guest that goes on running discards its file and still works', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, default=Path('build/ios6-hibernation'))
    parser.add_argument('--phase', choices=('save', 'resume'))
    parser.add_argument('--data', type=Path)
    parser.add_argument('--saved', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.phase is not None:
        drive(args, save_steps if args.phase == 'save' else resume_steps)
        return
    with tempfile.TemporaryDirectory(prefix='portquarry-hibernation-') as scratch:
        data, saved = Path(scratch) / 'data', Path(scratch) / 'springboard.saved'
        data.mkdir()
        for phase in ('save', 'resume'):
            command = [sys.executable, __file__, '--root', str(args.root), '--output', str(args.output), '--phase', phase,
                       '--data', str(data), '--saved', str(saved)]
            run = subprocess.run(command, capture_output=True, text=True, timeout=900)
            passed = [line for line in run.stdout.splitlines() if line.startswith(('PASS', '[home] SpringBoard'))]
            print('\n'.join(passed), flush=True)
            if run.returncode:
                raise AssertionError(f'the {phase} phase failed:\n{run.stdout[-1500:]}\n{run.stderr[-3000:]}')
            if phase == 'save':
                assert saved.exists(), 'no saved guest was written'


if __name__ == '__main__':
    main()
