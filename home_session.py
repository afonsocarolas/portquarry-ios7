"""Run the original SpringBoard and the apps it launches inside one host process.

On a Mac the window starts every guest as a process of its own. iOS allows a single
process, so here each guest is a thread with its own emulator. The session shows the
frames of whichever guest is in front and sends the host's input to it.

Host input uses the lines that window.py writes: `touch down X Y`, `home down`, ... Two more
lines belong to the session itself: `hibernate` saves SpringBoard and keeps it still, `thaw` lets
it run again (see guest_hibernate).
"""
import ctypes
import os
import plistlib
import select
import shutil
import tempfile
import threading
import time
import traceback
from contextlib import ExitStack, nullcontext
from pathlib import Path

import emulate
import guest_hibernate
from firmware_profile import CAPABILITIES, IOS6, SYSTEM_VERSION, read_firmware_profile
from guest_app_bundle import inspect_app, prepare_app, unpacked_place
from guest_files import GuestFiles, app_paths
from guest_installation import GuestInstallation
from guest_power import Battery
from guest_wallpaper_bridge import WallpaperChangeMonitor
from macho import read_image
from system_app import SETTINGS, SPRINGBOARD, run_app

FOREVER = 10 * 365 * 24 * 3600.0
BOARD = 'springboard'
TERMINATED = 15  # wait status of a guest that the session stopped


def display_name(root, info, identifier):
    """The name under an app's icon: its English localisation, else what its Info.plist says."""
    for folder in ('English.lproj', 'en.lproj'):
        try:
            strings = plistlib.loads((root / info['Path'].lstrip('/') / folder / 'InfoPlist.strings').read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        name = strings.get('CFBundleDisplayName') or strings.get('CFBundleName')
        if isinstance(name, str) and name:
            return name
    name = info.get('CFBundleDisplayName') or info.get('CFBundleName')
    if isinstance(name, str) and name:
        return name.partition('~')[0]
    return {'com.apple.mobilephone': 'Phone'}.get(identifier, identifier)  # SpringBoard names Phone itself


class GuestFrame:
    """Keeps the latest frame of one guest; stands in for the PNG transport."""

    def __init__(self, session, path):
        self.session = session
        self.path = path
        self.key = Path(path).stem
        self.last_pixels = None
        self.shape = None
        self.painted = False
        self.gl = None
        if session.deliver_gl is not None:
            self.capture_gl = self.submit_gl
        session.frames[self.key] = self

    def submit_gl(self, pixels, width, height, red_first):
        """An OpenGL readback, shown as it is: rows bottom to top, RGBA or BGRA."""
        self.gl = (pixels, width, height, red_first)
        self.painted = True
        if self.key == self.session.shown:
            self.session.deliver_gl(pixels, width, height, red_first)

    def guest_layout(self):
        """The latest frame as `(BGRA rows from the top, width, height, stride)`."""
        if self.gl is not None:
            from guest_gles import GuestGLES

            pixels, width, height, red_first = self.gl
            return bytes(GuestGLES.retina_pixels(bytes(pixels), width, height, swap=red_first)), width * 2, height * 2, width * 8
        if self.last_pixels is None:
            return None
        return (self.last_pixels, *self.shape)

    def capture(self, surface, read):
        return self.capture_bgra(surface.address, surface.width, surface.height, surface.stride, read)

    def capture_bgra(self, address, width, height, stride, read):
        pixels = bytes(read(address, stride * height))
        if pixels == self.last_pixels:
            return None
        # Looking for the first frame that is not black is the only time every pixel is examined.
        painted = self.painted or any(pixels[0::4]) or any(pixels[1::4]) or any(pixels[2::4])
        if painted or self.last_pixels is not None:
            self.last_pixels = pixels
            self.shape = (width, height, stride)
            self.painted = painted
            self.gl = None
            self.session.submitted(self)
        return painted


class Guest:
    def __init__(self, key):
        self.key = key
        self.read, self.write = os.pipe()
        self.thread = None
        self.code = None
        self.gate = threading.Event()  # clear while the guest is suspended in the background
        self.gate.set()
        self.started = time.monotonic()
        self.drew = False
        # When SpringBoard was last asked to bring the app up, and how many frames it had drawn by then.
        self.launched = None

    def send(self, line):
        try:
            os.write(self.write, line + b'\n')
        except OSError:
            pass

    def interrupt(self):
        """Raise KeyboardInterrupt in the guest's thread and wake it if it is waiting for input."""
        if self.thread is not None and self.thread.is_alive():
            self.gate.set()
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(self.thread.ident),
                                                       ctypes.py_object(KeyboardInterrupt))
            self.send(b'')

    def close(self):
        for descriptor in (self.read, self.write):
            try:
                os.close(descriptor)
            except OSError:
                pass


class HomeSession:
    def __init__(self, root, deliver, *, deliver_gl=None, apps=(), data_dir=None, network=False, sound=False,
                 battery=Battery(), timeout=FOREVER, on_title=None, trace=False, hibernation=None, on_saved=None):
        self.root = Path(root).resolve(strict=True)
        self.deliver = deliver
        self.deliver_gl = deliver_gl
        self.app_sources = tuple(Path(path) for path in apps)
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.network = network
        self.sound = sound
        self.battery = battery
        self.timeout = timeout
        self.on_title = on_title
        self.trace = trace
        self.profile = read_firmware_profile(self.root / SYSTEM_VERSION.lstrip('/'))
        if self.profile != IOS6:
            raise ValueError('the Home screen session requires iPhone3,1 iOS 6.0 firmware (10A403)')
        self.lock = threading.RLock()
        self.frames = {}
        self.catalog = {}
        self.apps = {}
        self.pending = set()
        self.displayed = set()
        self.visible = None
        self.shown = BOARD
        self.last_pid = 42
        self.board = None
        self.scratch = None
        # Where SpringBoard is saved when the session is put away, so that the next session can go
        # on from there instead of starting it; see guest_hibernate. None: always start it.
        self.hibernation = Path(hibernation) if hibernation is not None else None
        self.on_saved = on_saved  # told whether each `hibernate` line led to a saved guest
        self.board_emulator = None
        self.standing_still = threading.Event()
        self.standing_still.set()
        # SpringBoard's frames, counted, and when the last one came: its animations between the Home
        # screen and an app are shown in full before the app's own frames take over.
        self.board_frames = 0
        self.board_at = 0.0
        # After the Home button, the app's last frame stays up until SpringBoard draws its first new one.
        self.hold = None

    @staticmethod
    def log(message):
        print(f'[home] {message}', flush=True)

    # Frames, called on guest threads.

    def frame_sink(self, path):
        return GuestFrame(self, path)

    def read_frame(self, pid, width, height):
        """The latest frame of an app, for SpringBoard's animation back to the Home screen."""
        frame = self.frames.get(str(pid))
        latest = frame.guest_layout() if frame is not None else None
        if latest is None or latest[1:3] != (width, height):
            raise ValueError(f'guest {pid} has no {width} × {height} frame')
        pixels, stride = latest[0], latest[3]
        if stride == width * 4:
            return pixels
        return b''.join(pixels[row * stride:row * stride + width * 4] for row in range(height))

    def submitted(self, frame):
        if frame.key == BOARD:
            self.board_frames += 1
            self.board_at = time.monotonic()
            if self.hold is not None:
                with self.lock:
                    self.hold = None
                    self.refresh()
                return
        if frame.key == self.shown:
            self.deliver(frame.last_pixels, *frame.shape)

    # SpringBoard zooms an app open: from its launch image when the app starts, from its last frame
    # when it comes back from the background. The app's frames take over once that has played: after
    # SpringBoard has drawn a few frames and then stood still, or after REVEAL_LIMIT at the latest.
    REVEAL_LIMIT = 1.2
    REVEAL_FRAMES = 3
    REVEAL_QUIET = 0.08

    def revealed(self, entry):
        if entry.launched is None:
            return True
        began, mark = entry.launched
        now = time.monotonic()
        if (now - began > self.REVEAL_LIMIT
                or (self.board_frames - mark >= self.REVEAL_FRAMES and now - self.board_at > self.REVEAL_QUIET)):
            entry.launched = None
            return True
        return False

    # Launching, called on SpringBoard's thread.

    def launch_job(self, emulator, label, program, memory):
        settings = label.startswith('UIKitApplication:com.apple.Preferences[') and program == SETTINGS
        if not settings and (emulator.installation is None or not emulator.installation.may_launch(label, program)):
            return 0
        target = self.catalog.get(program)
        if target is None or not label.startswith(f'UIKitApplication:{target[0]}['):
            return 0
        try:
            capabilities = memory.snapshot(CAPABILITIES)
        except (OSError, ValueError):
            return 0
        if not 0 < len(capabilities) <= 32 * 1024:
            return 0
        with self.lock:
            self.reap()
            entry = self.apps.get(program)
            if entry is None:
                # The apps share one data volume, so only one of them runs at a time.
                others = list(self.apps.values())
        if entry is None:
            for other in others:
                self.stop(other, 8)
            with self.lock:
                self.reap()
                if self.last_pid >= 32767:
                    return 0
                self.last_pid += 1
                entry = Guest(str(self.last_pid))
                entry.pid = self.last_pid
                entry.program = program
                entry.thread = threading.Thread(target=self.run_application, name=f'guest-{entry.pid}',
                                                args=(entry, target, capabilities), daemon=True)
                self.apps[program] = entry
                entry.thread.start()
        with self.lock:
            self.visible = program
            self.pending.add(entry.pid)
            self.hold = None
            entry.launched = (time.monotonic(), self.board_frames)
            entry.gate.set()
        self.log(f'launch {label} as guest {entry.pid}')
        return entry.pid

    def run_application(self, entry, target, capabilities):
        identifier, _, source = target
        try:
            with (prepare_app(source, ios_version=self.profile.version, unpacked=self.unpacked_apps) if source
                  else nullcontext()) as bundle:
                system_app = None if bundle is not None or entry.program == SETTINGS else identifier
                entry.code = run_app(
                    self.root, self.scratch / f'{entry.key}.png', bundle=bundle, system_app=system_app,
                    capabilities=capabilities, pid=entry.pid, input_fd=entry.read, timeout=self.timeout, trace=self.trace,
                    network=self.network, host_gles1=bundle is not None, gate=entry.gate,
                    host_openal=bundle is not None and self.sound, host_audioqueue=bundle is not None and self.sound,
                    battery=self.battery, data_dir=self.data_dir)
        except KeyboardInterrupt:
            entry.code = -TERMINATED
        except BaseException:  # noqa: BLE001 - a failing app must not take SpringBoard down
            traceback.print_exc()
            entry.code = 1
        if entry.code is None:
            entry.code = 0

    # Putting SpringBoard away and taking it up again.

    def saved_for(self):
        """What a saved SpringBoard must have been saved with to be usable by this session."""
        cache = (self.root / guest_hibernate.CACHE).stat()
        apps = []
        for source in self.app_sources:
            info = source.stat()
            apps.append((str(source.resolve()), info.st_size, info.st_mtime_ns))
        return {'build': guest_hibernate.build_identity(), 'root': str(self.root), 'data': str(self.data_dir),
                'cache': (cache.st_size, cache.st_mtime_ns), 'apps': apps, 'network': self.network, 'sound': self.sound}

    def can_hibernate(self):
        # Without a data directory the apps' files do not outlive the session.
        return self.hibernation is not None and self.data_dir is not None

    @property
    def unpacked_apps(self):
        """Where app archives are unpacked when SpringBoard may be saved: it remembers their paths."""
        return self.hibernation.with_name(self.hibernation.name + '.apps') if self.can_hibernate() else None

    def hibernate(self, patience=20.0):
        """Stops the apps, saves SpringBoard and keeps it still until `thaw`. Returns whether it was saved.

        Called from the host when the session is put away. If the process ends while the guest is
        still, the next session finds the file and goes on from it.
        """
        emulator = self.board_emulator
        if emulator is None or not self.can_hibernate() or not self.standing_still.is_set():
            return False
        with self.lock:
            in_front = self.apps.get(self.visible) is not None
        if in_front:
            # Back to the Home screen the way the user would go, so that SpringBoard is saved there.
            for line in (b'home down', b'home up'):
                self.handle(line)
                time.sleep(0.1)
            time.sleep(2.5)
        with self.lock:
            running = list(self.apps.values())
        for guest in running:
            self.stop(guest, 8)
        with self.lock:
            self.reap()
        if running:
            time.sleep(1.0)  # SpringBoard takes in that its apps are gone
        saved = []
        done = threading.Event()

        def between_steps(board):
            board.between_steps = None
            try:
                board.recall_second_core()
                board.session_state = {'last_pid': self.last_pid}
                guest_hibernate.save(board, self, self.hibernation, self.saved_for())
                saved.append(True)
            except Exception as error:  # noqa: BLE001 - the session goes on without a saved guest
                self.log(f'SpringBoard was not saved: {error}')
                saved.append(False)
            done.set()
            if saved[0]:
                self.standing_still.wait()

        started = time.monotonic()
        self.standing_still.clear()
        emulator.between_steps = between_steps
        self.board.send(b'')  # wake its scheduler if it is waiting for input
        if not done.wait(patience) or not saved[0]:
            emulator.between_steps = None
            self.standing_still.set()
            return False
        self.log(f'SpringBoard saved in {time.monotonic() - started:.1f} s '
                 f'({self.hibernation.stat().st_size / 1e6:.0f} MB)')
        return True

    def thaw(self):
        """Lets a guest that `hibernate` stopped run again. The saved file is no longer valid."""
        if self.hibernation is not None:
            guest_hibernate.discard(self.hibernation)
        self.standing_still.set()

    def restore_board(self):
        """Returns SpringBoard as it was saved, or None if there is nothing usable."""
        path = self.hibernation
        if path is None:
            return None
        try:
            if not self.can_hibernate() or guest_hibernate.read_identity(path) != self.saved_for():
                return None
            started = time.monotonic()
            board = guest_hibernate.restore(path, self, lambda: emulate.Uc(emulate.UC_ARCH_ARM, emulate.UC_MODE_ARM))
        except Exception:  # noqa: BLE001 - start SpringBoard the long way instead
            traceback.print_exc()
            return None
        finally:
            # The file is used up, whether or not the guest came back from it.
            guest_hibernate.discard(path)
        board.between_steps = None
        if board.host_input is not None:
            board.host_input.descriptor = self.board.read
        self.last_pid = max(self.last_pid, board.session_state['last_pid'])
        self.frames[BOARD] = board.frame
        self.log(f'SpringBoard restored in {time.monotonic() - started:.1f} s')
        return board

    def run_springboard(self, bundles):
        try:
            emulator = self.board_emulator = self.restore_board()
            if emulator is not None:
                self.board.drew = True
                if emulator.frame.last_pixels is not None:
                    self.deliver(emulator.frame.last_pixels, *emulator.frame.shape)
                self.board.code = emulator.resume()
                return
            emulator = self.board_emulator = emulate.Emulator(
                root=self.root, configured=True, trace=self.trace, frame_path=self.scratch / f'{BOARD}.png',
                input_fd=self.board.read,
                timeout=self.timeout, battery=self.battery, installed_apps=tuple(bundles),
                launch_job=lambda label, program, memory: self.launch_job(emulator, label, program, memory),
                workspace_frame_directory=self,
                **({'wallpaper_directory': self.data_dir} if self.data_dir is not None else {}))
            self.board.code = emulator.run(read_image(self.root / SPRINGBOARD.lstrip('/')),
                                           read_image(self.root / 'usr/lib/dyld'), [SPRINGBOARD], 120_000_000)
        except KeyboardInterrupt:
            self.board.code = 0
        except BaseException:  # noqa: BLE001 - reported through the exit code
            traceback.print_exc()
            self.board.code = 1
        if self.board.code is None:
            self.board.code = 0

    # Bookkeeping, called with the lock held.

    def reap(self):
        for program, entry in tuple(self.apps.items()):
            if entry.thread.is_alive():
                continue
            code = entry.code or 0
            status = (code & 0xff) << 8 if code >= 0 else -code
            self.board.send(f'app_exit {entry.pid} {status}'.encode())
            self.log(f'guest {entry.pid} exited with wait status {status}')
            self.pending.discard(entry.pid)
            self.displayed.discard(entry.pid)
            self.frames.pop(entry.key, None)
            entry.close()
            del self.apps[program]
            if self.visible == program:
                self.visible = None

    def refresh(self):
        self.reap()
        entry = self.apps.get(self.visible)
        frame = self.frames.get(entry.key) if entry is not None else None
        ready = frame is not None and frame.painted
        if ready and entry.pid in self.pending:
            self.board.send(f'app_ready {entry.pid}'.encode())
            if entry.drew:
                self.log(f'guest {entry.pid} is on screen')
            else:
                entry.drew = True
                self.log(f'guest {entry.pid} is on screen {time.monotonic() - entry.started:.1f} s after its launch')
            self.pending.discard(entry.pid)
            self.displayed.add(entry.pid)
        board = self.frames.get(BOARD)
        if not self.board.drew and board is not None and board.painted:
            self.board.drew = True
            self.log(f'SpringBoard drew its first frame after {time.monotonic() - self.board.started:.1f} s')
        showable = ready and self.revealed(entry)
        shown = entry.key if showable else BOARD
        if shown == BOARD and self.hold is not None:
            if self.hold in self.frames:
                shown = self.hold
            else:
                self.hold = None
        if shown != self.shown:
            self.shown = shown
            if self.on_title is not None:
                self.on_title(self.catalog[self.visible][1] if showable else None)
            frame = self.frames.get(shown)
            if frame is not None and frame.gl is not None:
                self.deliver_gl(*frame.gl)
            elif frame is not None and frame.last_pixels is not None:
                self.deliver(frame.last_pixels, *frame.shape)

    def stop(self, guest, patience):
        guest.interrupt()
        guest.thread.join(patience)

    # Host input, called on the session's own thread.

    def handle(self, line):
        fields = line.split()
        if not fields:
            return
        if fields in ([b'hibernate'], [b'thaw']):
            # The host puts the session away, or takes it up again.
            if fields[0] == b'thaw':
                self.thaw()
            else:
                saved = self.hibernate()
                if self.on_saved is not None:
                    self.on_saved(saved)
            return
        with self.lock:
            entry = self.apps.get(self.visible)
            if fields[0] in (b'home', b'power'):
                if entry is not None and fields[-1] == b'down':
                    abandoned = entry.pid in self.pending and entry.pid not in self.displayed
                    self.visible = None
                    self.hold = None if abandoned or self.shown != entry.key else entry.key
                    self.refresh()
                    if abandoned:
                        entry.interrupt()
                    else:
                        # SpringBoard animates from the app's last frame; the app itself stands
                        # still until its icon is tapped again, as a suspended app does.
                        entry.gate.clear()
                self.board.send(line)
            elif fields[0] == b'touch':
                # Until an app has drawn something the Home screen is still what the user sees and touches;
                # SpringBoard also starts apps on its own, in the background.
                (entry if entry is not None and self.shown == entry.key else self.board).send(line)

    def catalogue(self, bundles):
        self.catalog = {SETTINGS: ('com.apple.Preferences', 'Settings', None)}
        identifiers = {'com.apple.Preferences'}
        filesystem = GuestFiles(self.root)
        try:
            system_apps = GuestInstallation(filesystem).system_applications()
        finally:
            filesystem.close()
        for identifier, info in system_apps.items():
            if identifier in identifiers:
                continue
            self.catalog[f"{info['Path']}/{info['CFBundleExecutable']}"] = (
                identifier, display_name(self.root, info, identifier), None)
            identifiers.add(identifier)
        for bundle in bundles:
            if bundle.identifier in identifiers:
                raise ValueError(f'duplicate app identifier {bundle.identifier}')
            identifiers.add(bundle.identifier)
            _, path = app_paths(bundle)
            self.catalog[f'{path}/{bundle.executable.name}'] = (bundle.identifier, bundle.name, bundle.path)

    def run(self, input_fd):
        """Run until SpringBoard exits or KeyboardInterrupt arrives. Returns SpringBoard's exit code."""
        previous_sink = emulate.DisplayFrame
        with ExitStack() as stack:
            unpacked = self.unpacked_apps
            if unpacked is not None and unpacked.is_dir():
                # Archives that are no longer among the apps.
                kept = {unpacked_place(path.expanduser().resolve(), unpacked) for path in self.app_sources if path.is_file()}
                for leftover in unpacked.iterdir():
                    if leftover not in kept:
                        shutil.rmtree(leftover, ignore_errors=True)
            if not self.can_hibernate() and self.hibernation is not None:
                guest_hibernate.discard(self.hibernation)
            bundles = [stack.enter_context(prepare_app(path, ios_version=self.profile.version, unpacked=unpacked))
                       for path in self.app_sources]
            self.catalogue(bundles)
            self.scratch = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='portquarry-home-')))
            monitor = WallpaperChangeMonitor(self.data_dir) if self.data_dir is not None else None
            emulate.DisplayFrame = self.frame_sink
            self.board = Guest(BOARD)
            self.board.thread = threading.Thread(target=self.run_springboard, name='guest-springboard', daemon=True,
                                                 args=([inspect_app(bundle.path, ios_version=self.profile.version)
                                                        for bundle in bundles],))
            self.board.thread.start()
            buffer = b''
            try:
                while self.board.thread.is_alive():
                    if input_fd is not None and select.select([input_fd], [], [], 0.04)[0]:
                        data = os.read(input_fd, 4096)
                        if not data:
                            input_fd = None
                            continue
                        lines = (buffer + data).split(b'\n')
                        buffer = lines.pop()
                        for line in lines:
                            self.handle(line)
                    elif input_fd is None:
                        self.board.thread.join(0.04)
                    with self.lock:
                        self.refresh()
                        if monitor is not None and monitor.poll():
                            self.board.send(b'wallpaper_changed')
                return self.board.code
            finally:
                with self.lock:
                    running = list(self.apps.values())
                for guest in running:
                    self.stop(guest, 8)
                self.stop(self.board, 8)
                with self.lock:
                    for guest in running:
                        guest.close()
                    self.apps.clear()
                self.board.close()
                emulate.DisplayFrame = previous_sink
