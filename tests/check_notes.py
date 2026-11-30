"""Add a note in the original iOS 6 Notes and find it in Notes' own database.

Usage: check_notes.py --root FIRMWARE

Taps the + button, types "Hi" on the original keyboard and taps Done. Saving asks the kernel
layer for the process's resource usage (getrusage), which once stopped the app.
"""
import argparse
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STEPS = (
    (14, 'touch down 300 41', 'touch up 300 41'),  # + in the list's navigation bar
    (5, 'touch down 192 349', 'touch up 192 349'),  # h
    (1, 'touch down 240 295', 'touch up 240 295'),  # i
    (2, 'touch down 290 41', 'touch up 290 41'),  # Done
)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--root', type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='portquarry-notes-') as scratch:
        scratch = Path(scratch)
        data = scratch / 'data'
        command = [sys.executable, str(REPO / 'system_app.py'), '--root', str(args.root), '--frame', str(scratch / 'frame.png'),
                   '--system-app', 'com.apple.mobilenotes', '--input-stdin', '--data-dir', str(data), '--timeout', '45']
        with open(scratch / 'log.txt', 'w+') as log:
            # The session ends at its time limit with a non-zero status: Notes never quits by itself.
            notes = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, text=True)
            for delay, down, up in STEPS:
                time.sleep(delay)
                notes.stdin.write(down + '\n')
                notes.stdin.flush()
                time.sleep(0.1)
                notes.stdin.write(up + '\n')
                notes.stdin.flush()
            time.sleep(6)
            stopped_early = notes.poll() is not None
            notes.stdin.close()
            notes.wait(timeout=120)
            log.seek(0)
            output = log.read()
        if stopped_early or 'unsupported' in output:
            lines = [line for line in output.splitlines() if 'unsupported' in line or 'Error' in line]
            raise AssertionError(f'Notes stopped while saving: {lines[-3:] or output[-1500:]}')
        database = data / 'private/var/mobile/Library/Notes/notes.sqlite'
        with sqlite3.connect(database) as connection:
            titles = [row[0] for row in connection.execute('select ZTITLE from ZNOTE')]
            bodies = [row[0] for row in connection.execute('select ZCONTENT from ZNOTEBODY')]
        if titles != ['Hi'] or not any('Hi' in (body or '') for body in bodies):
            raise AssertionError(f'the new note is not in the Notes database: titles {titles}, bodies {bodies}')
    print('PASS: original Notes saved a new note typed on its keyboard; it is in notes.sqlite')


if __name__ == '__main__':
    main()
