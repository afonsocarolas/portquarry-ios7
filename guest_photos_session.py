"""Run the native Photos app and assetsd on one virtual iOS device."""
import os
import signal
import threading
import time
from contextlib import closing

import guest_profile
from emulate import Emulator
from guest_checkpoint import prepare_checkpoint
from guest_photo_privacy import ASSETSD_PATH
from macho import read_image


class PhotosSessionClosed(Exception):
    pass


def run_photos_session(app, volume, image, dyld, argv, instruction_limit, *, seed_board_capabilities):
    closing_session = False

    def stop(_signal, _frame):
        nonlocal closing_session
        # A Python signal can arrive inside a Unicorn ctypes callback. Detect
        # it at the scheduler boundary so the exception can unwind the guests.
        closing_session = True

    def check_closed():
        if closing_session:
            raise PhotosSessionClosed

    previous = None
    if threading.current_thread() is threading.main_thread():
        previous = signal.signal(signal.SIGTERM, stop)
    try:
        return run_native_photos(app, volume, image, dyld, argv, instruction_limit, seed_board_capabilities,
                                 check_closed)
    except PhotosSessionClosed:
        return 0
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def run_native_photos(app, volume, image, dyld, argv, instruction_limit, seed_board_capabilities, check_closed):
    from guest_photos_bridge import GuestPhotosBridge

    daemon_pid = 43 if app.pid != 43 else 44
    startup_timeout = min(app.timeout, 35)
    checkpoint = Emulator(root=app.root, data_volume=volume, pid=daemon_pid, trace=app.trace, configured=True,
                          battery=app.power.battery, timeout=startup_timeout)
    prepare_checkpoint(checkpoint, dyld, instruction_limit, check_closed)

    bridge = GuestPhotosBridge()
    assetsd = Emulator(root=app.root, data_volume=volume, pid=daemon_pid, trace=app.trace, configured=True,
                       battery=app.power.battery, timeout=app.timeout + startup_timeout)
    daemon_image = read_image(assetsd.guest_path(ASSETSD_PATH))
    assetsd.photos_bridge = app.photos_bridge = bridge
    with closing(assetsd.run_steps(daemon_image, dyld, [ASSETSD_PATH], instruction_limit,
                                   seed_board_capabilities=True)) as daemon:
        deadline = time.monotonic() + startup_timeout
        for active in daemon:
            check_closed()
            if bridge.ready.is_set():
                assetsd.log('original assetsd registered its Photos services')
                break
            if time.monotonic() >= deadline:
                raise ValueError('the original assetsd did not register its Photos services in time')
            if not active:
                time.sleep(0.005)
        else:
            raise ValueError('the original assetsd exited before registering its Photos services')

        # The profile counts the app and assetsd together: they take turns on this thread.
        with closing(app.run_steps(image, dyld, argv, instruction_limit,
                                   seed_board_capabilities=seed_board_capabilities)) as photos, \
                guest_profile.start(lambda: os.fsdecode(app.process_name)) as profile:
            daemon_active = False
            while True:
                check_closed()
                if profile is not None:
                    profile.tick()
                if daemon_active:
                    app.refresh_readonly_file_views()
                try:
                    photos_active = next(photos)
                except StopIteration as result:
                    return result.value
                if photos_active:
                    assetsd.refresh_readonly_file_views()
                try:
                    daemon_active = next(daemon)
                except StopIteration as result:
                    raise ValueError(f'the original assetsd exited while Photos was running ({result.value})') from None
                if not photos_active and not daemon_active:
                    app.pause_until_wake(0.005)
