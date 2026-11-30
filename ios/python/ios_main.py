"""Run PortQuarry guests inside the iOS app.

The host app starts this module on a dedicated thread and talks to it through
two pipes and two C callbacks whose addresses arrive in the environment:

* PQ_COMMAND_FD  one JSON object per line: what to run next
* PQ_INPUT_FD    touch and button lines: `touch down X Y`, `home down`, ...
* PQ_FRAME_CALLBACK   void (*)(const void *bgra, int width, int height, int stride)
* PQ_STATUS_CALLBACK  void (*)(const char *json)

A running guest is stopped by raising KeyboardInterrupt in this thread.
"""
import ctypes
import json
import os
import shutil
import sys
import tarfile
import tempfile
import time
import traceback
from contextlib import nullcontext
from pathlib import Path

_STATUS = ctypes.CFUNCTYPE(None, ctypes.c_char_p)(int(os.environ['PQ_STATUS_CALLBACK']))
_FRAME = ctypes.CFUNCTYPE(None, ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int)(
    int(os.environ['PQ_FRAME_CALLBACK']))
_FRAME_GL = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)(
    int(os.environ['PQ_FRAME_GL_CALLBACK']))
FOREVER = 10 * 365 * 24 * 3600.0
_CAMERA = None
if os.environ.get('PQ_CAMERA_CALLBACK'):
    _CAMERA = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int)(int(os.environ['PQ_CAMERA_CALLBACK']))
    _camera_frame = ctypes.create_string_buffer(480 * 640 * 4)
_camera_count = [0]


def camera_source():
    """The device camera's newest frame for the guest's Camera app, or None."""
    if _CAMERA is not None and _CAMERA(ctypes.addressof(_camera_frame), len(_camera_frame)):
        frame = _camera_frame.raw
        _camera_count[0] += 1
        if _camera_count[0] in (1, 10, 100):
            sample = frame[1::4 * 251]  # the green of scattered pixels
            print(f'[camera] device frame {_camera_count[0]}: mean green {sum(sample) // len(sample)}, '
                  f'range {min(sample)}-{max(sample)}', flush=True)
        return frame
    return None


if os.environ.get('PQ_CAPTURE'):
    # For unattended checks: log how many frames reached the screen in each second that had any.
    _show, _second = _FRAME, [0, 0]

    def _FRAME(pixels, width, height, stride):  # noqa: N802 - replaces the callback of the same name
        now = int(time.monotonic())
        if now != _second[0]:
            if _second[1]:
                print(f'frames: {_second[1]} in one second', flush=True)
            _second[0], _second[1] = now, 0
        _second[1] += 1
        _show(pixels, width, height, stride)


if os.environ.get('PQ_PROFILE'):
    # Time spent handing frames to the host app counts as 'deliver' in the guest's profile.
    import guest_profile

    _frame_now, _frame_gl_now = _FRAME, _FRAME_GL

    def _FRAME(*args):  # noqa: N802 - replaces the callback of the same name
        with guest_profile.section('deliver'):
            _frame_now(*args)
        if guest_profile.current() is not None:
            guest_profile.current().frame_shown()

    def _FRAME_GL(*args):  # noqa: N802 - replaces the callback of the same name
        with guest_profile.section('deliver'):
            _frame_gl_now(*args)
        if guest_profile.current() is not None:
            guest_profile.current().frame_shown()


def deliver_gl(pixels, width, height, red_first):
    """Show an OpenGL readback: rows bottom to top, RGBA or BGRA."""
    _FRAME_GL(ctypes.addressof(pixels), width, height, width * 4, 2 | bool(red_first))


def status(state, **fields):
    _STATUS(json.dumps({'state': state, **fields}).encode())


class FlappyPilot:
    """Plays Flappy Bird from the frames, for demonstrations and unattended checks.

    Each frame it finds the bird and the gap in the nearest pipe by colour, and taps
    when the bird sinks below a line near the bottom of that gap.
    """
    STEP = 8  # rows between samples

    def __init__(self, descriptor):
        self.descriptor = descriptor
        self.release_at = None
        self.last_flap = 0.0
        self.previous = None

    def column(self, pixels, stride, x, rows):
        start = 4 * x
        jump = stride * self.STEP
        return (pixels[start:rows * stride:jump], pixels[start + 1:rows * stride:jump],
                pixels[start + 2:rows * stride:jump])

    def bird(self, pixels, stride, rows):
        found = []
        for x in range(168, 236, 10):
            blue, green, red = self.column(pixels, stride, x, rows)
            found.extend(index * self.STEP for index, (b, g, r) in enumerate(zip(blue, green, red))
                         if r > 200 and 90 < g < 200 and b < 90 and r > g + 40)
        return sum(found) / len(found) if len(found) >= 3 else None

    def gap_bottom(self, pixels, stride, rows):
        for x in range(150, 620, 12):
            blue, green, red = self.column(pixels, stride, x, rows)
            pipe = [b < 100 and g > 110 and g > r + 20 for b, g, r in zip(blue, green, red)]
            if sum(pipe) < 12:
                continue
            # The gap is the longest run of sky between the upper and the lower pipe.
            best = (0, 0)
            run_start = None
            for index, solid in enumerate(pipe + [True]):
                if not solid and run_start is None:
                    run_start = index
                elif solid and run_start is not None:
                    if index - run_start > best[1] - best[0]:
                        best = (run_start, index)
                    run_start = None
            if best[1] - best[0] >= 12:
                return best[1] * self.STEP
        return None

    def frame(self, pixels, width, height, stride):
        now = time.monotonic()
        if self.release_at is not None:
            if now >= self.release_at:
                os.write(self.descriptor, b'touch up 150 219\n')
                self.release_at = None
            return
        rows = int(height * 0.8)  # the ground below this line has its own greens
        bird = self.bird(pixels, stride, rows)
        if bird is None:
            self.previous = None
            return
        # Input takes a few frames to act, so aim with the current falling speed.
        falling = max(bird - self.previous, 0.0) if self.previous is not None else 0.0
        self.previous = bird
        if now - self.last_flap < 0.14:
            return
        bottom = self.gap_bottom(pixels, stride, rows)
        line = bottom - 50 if bottom is not None else height * 0.48
        if os.environ.get('PQ_AUTOPLAY_LOG'):
            with open(os.environ['PQ_AUTOPLAY_LOG'], 'a') as log:
                log.write(f'{now:.3f} bird={bird:.0f} fall={falling:.0f} bottom={bottom} line={line:.0f}\n')
        if bird + 3 * falling > line:
            os.write(self.descriptor, b'touch down 150 219\n')
            self.release_at = now + 0.05
            self.last_flap = now


class NativeFrame:
    """Hands submitted guest frames to the host app; replaces the PNG transport."""

    def __init__(self, path):
        self.path = path
        self.last_pixels = None
        self.painted = False
        self.started = time.monotonic()
        self.pilot = None
        if os.environ.get('PQ_AUTOPLAY') == 'flappy' and os.environ.get('PQ_INPUT_WRITE_FD'):
            self.pilot = FlappyPilot(int(os.environ['PQ_INPUT_WRITE_FD']))
        elif not os.environ.get('PQ_FRAME_LEGACY'):
            # Game frames go to the screen as the GPU hands them back; the pilot needs them in guest layout.
            self.capture_gl = deliver_gl

    def capture(self, surface, read):
        return self.capture_bgra(surface.address, surface.width, surface.height, surface.stride, read)

    def capture_bgra(self, address, width, height, stride, read):
        pixels = bytes(read(address, stride * height))
        if pixels == self.last_pixels:
            return None
        # Looking for the first frame that is not black is the only time every pixel is examined.
        painted = self.painted or any(pixels[0::4]) or any(pixels[1::4]) or any(pixels[2::4])
        if painted and not self.painted:
            print(f'first frame {time.monotonic() - self.started:.1f} s after the guest was created', flush=True)
        self.painted = painted
        if self.pilot is not None and painted:
            self.pilot.frame(pixels, width, height, stride)
        if painted or self.last_pixels is not None:
            _FRAME(pixels, width, height, stride)
            self.last_pixels = pixels
        return painted


def report_sound():
    """Log whether sources that the guest starts actually reach the playing state on the host."""
    import ctypes as ct
    import guest_openal

    if getattr(guest_openal.GuestOpenAL, 'reports_sound', False):
        return
    original = guest_openal.GuestOpenAL.play
    counts = {'started': 0, 'playing': 0}

    def play(self, source):
        original(self, source)
        state = ct.c_int()
        self.al.alGetSourcei(source, guest_openal.SOURCE_STATE, ct.byref(state))
        counts['started'] += 1
        counts['playing'] += state.value == guest_openal.PLAYING
        print(f"sound: {counts['playing']} of {counts['started']} started sources are playing on the host")

    guest_openal.GuestOpenAL.play = play
    guest_openal.GuestOpenAL.reports_sound = True

    import guest_audio_queue

    start, enqueue = guest_audio_queue.GuestAudioQueue.start, guest_audio_queue.GuestAudioQueue.enqueue
    buffers = [0]

    def started(self, token, timestamp):
        status = start(self, token, timestamp)
        print(f'music: the audio queue started on the host with status {status}')
        return status

    def enqueued(self, token, address, count, descriptions):
        status = enqueue(self, token, address, count, descriptions)
        buffers[0] += not status
        if buffers[0] in (1, 2, 3, 5, 10, 50) and not status:
            print(f'music: {buffers[0]} buffers handed to the host audio queue')
        return status

    guest_audio_queue.GuestAudioQueue.start = started
    guest_audio_queue.GuestAudioQueue.enqueue = enqueued


def drain(descriptor):
    """Drop input that was queued for an earlier guest."""
    os.set_blocking(descriptor, False)
    try:
        while os.read(descriptor, 4096):
            pass
    except BlockingIOError:
        pass
    finally:
        os.set_blocking(descriptor, True)


def run_guest(command, input_fd):
    import emulate
    from firmware_profile import SYSTEM_VERSION, read_firmware_profile
    from guest_app_bundle import prepare_app
    from system_app import run_app

    emulate.DisplayFrame = NativeFrame
    emulate.Emulator.camera_source = staticmethod(camera_source)
    if os.environ.get('PQ_CAPTURE'):
        report_sound()
    root = Path(command['firmware'])
    profile = read_firmware_profile(root / SYSTEM_VERSION.lstrip('/'))
    app = command.get('app')
    data_dir = command.get('data_dir')
    if data_dir:
        Path(data_dir).mkdir(parents=True, exist_ok=True)
    drain(input_fd)
    status('running', title=command.get('title', 'Guest'))
    if command.get('home'):
        from home_session import HomeSession

        home_title = command.get('title', 'Guest')
        show_gl = deliver_gl
        if os.environ.get('PQ_AUTOPLAY') == 'flappy' and os.environ.get('PQ_INPUT_WRITE_FD'):
            # The pilot reads frames in the guest's layout; games opened from the Home screen hand over
            # OpenGL readbacks, so each one is turned around for it first.
            from guest_gles import GuestGLES

            pilot = FlappyPilot(int(os.environ['PQ_INPUT_WRITE_FD']))

            def show_gl(pixels, width, height, red_first):
                rows = bytes(GuestGLES.retina_pixels(bytes(pixels), width, height, swap=red_first))
                pilot.frame(rows, width * 2, height * 2, width * 8)
                deliver_gl(pixels, width, height, red_first)
        session = HomeSession(root, _FRAME, deliver_gl=show_gl, apps=command.get('apps', ()), data_dir=data_dir,
                              network=bool(command.get('network')), sound=bool(command.get('sound')),
                              on_title=lambda title: status('running', title=title or home_title),
                              hibernation=command.get('hibernation'),
                              on_saved=lambda saved: status('saved', saved=bool(saved)))
        return session.run(input_fd)
    with tempfile.TemporaryDirectory(prefix='portquarry-frame-') as scratch:
        frame = Path(scratch) / 'frame.png'
        with (prepare_app(Path(app), ios_version=profile.version) if app else nullcontext()) as bundle:
            # BuzzBee flies by itself for unattended checks.
            guest_environment = (('BUZZBEE_AUTOPLAY', '1'),) if os.environ.get('PQ_AUTOPLAY') == 'buzzbee' else ()
            return run_app(root, frame, bundle=bundle, system_app=command.get('system_app'), input_fd=input_fd,
                           guest_environment=guest_environment,
                           timeout=FOREVER, network=bool(command.get('network')),
                           host_gles1=bool(app), host_openal=bool(app) and bool(command.get('sound')),
                           host_audioqueue=bool(app) and bool(command.get('sound')),
                           open_url=command.get('url'), data_dir=Path(data_dir) if data_dir else None)


def firmware_member(member, destination):
    """Keep entries inside the destination and readable; symbolic links stay as stored."""
    member = tarfile.tar_filter(member, destination)
    if member.isdir():
        member = member.replace(mode=(member.mode or 0) | 0o700, deep=False)
    elif member.isreg():
        member = member.replace(mode=(member.mode or 0) | 0o600, deep=False)
    return member


def import_firmware(command):
    """Unpack a root file system archive made by tools/pack-ios-firmware.py."""
    archive = Path(command['archive'])
    target = Path(command['target'])
    partial = target.with_name(target.name + '.partial')
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    total = archive.stat().st_size
    last = 0.0
    with archive.open('rb') as source, tarfile.open(fileobj=source, mode='r|*') as tar:
        for member in tar:
            tar.extract(member, partial, filter=firmware_member)
            now = time.monotonic()
            if now - last > 0.25:
                last = now
                status('importing', progress=source.tell() / max(total, 1))
    shutil.rmtree(target, ignore_errors=True)
    partial.rename(target)
    status('imported', firmware=str(target))


def capture_output(directory):
    """Send Python and guest output to a log file, for checks on devices without a console."""
    Path(directory).mkdir(parents=True, exist_ok=True)
    log = open(Path(directory) / 'python.log', 'w', buffering=1, errors='replace')
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)
    sys.stdout = sys.stderr = log


def network_probe(host):
    """Report whether this app can resolve and reach a host, to tell host problems from guest ones."""
    import socket
    try:
        addresses = sorted({item[4][0] for item in socket.getaddrinfo(host, 80, type=socket.SOCK_STREAM)})
        print(f'network probe: {host} resolves to {addresses}')
        with socket.create_connection((host, 80), timeout=8) as connection:
            connection.sendall(f'HEAD / HTTP/1.0\r\nHost: {host}\r\n\r\n'.encode())
            print(f'network probe: {connection.recv(64).splitlines()[0]!r}')
    except OSError as error:
        print(f'network probe: {host} failed: {error!r}')


def install_firmware(command):
    """Verify, decrypt and unpack an IPSW that the app downloaded or the user supplied."""
    import firmware_setup

    last = [None, 0.0]

    def progress(stage, done, total):
        now = time.monotonic()
        if stage != last[0] or now - last[1] > 0.2:
            last[0], last[1] = stage, now
            status('installing', stage=stage, progress=done / max(total, 1))

    target = command['target']
    try:
        firmware_setup.install(command['ipsw'], firmware_setup.parse_key(command['key']), target,
                               progress=progress, scratch=command.get('scratch'))
    except firmware_setup.DamagedDownload:
        if command.get('remove'):
            os.unlink(command['ipsw'])  # so that the next attempt downloads it again
        raise
    if command.get('remove'):
        os.unlink(command['ipsw'])
    status('imported', firmware=target)


def clear_scratch():
    """Remove what an earlier run left in the temporary directory when the app was killed."""
    import glob
    import shutil
    import tempfile
    for leftover in glob.glob(os.path.join(tempfile.gettempdir(), 'portquarry-*')):
        shutil.rmtree(leftover, ignore_errors=True)


def main():
    clear_scratch()
    if os.environ.get('PQ_CAPTURE'):
        capture_output(os.environ['PQ_CAPTURE'])
    if os.environ.get('PQ_NETWORK_PROBE'):
        network_probe(os.environ['PQ_NETWORK_PROBE'])
    command_fd = int(os.environ['PQ_COMMAND_FD'])
    input_fd = int(os.environ['PQ_INPUT_FD'])
    status('ready', python=sys.version.split()[0])
    with os.fdopen(command_fd, 'rb', buffering=0) as commands:
        buffer = b''
        while True:
            try:
                chunk = commands.read(4096)
                if not chunk:
                    return 0
                buffer += chunk
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    command = json.loads(line)
                    try:
                        if command['action'] == 'run':
                            try:
                                code = run_guest(command, input_fd)
                            finally:
                                if _CAMERA is not None:
                                    _CAMERA(None, 0)  # the camera goes off with the guest that used it
                            status('stopped', code=code)
                        elif command['action'] == 'import':
                            import_firmware(command)
                        elif command['action'] == 'install':
                            install_firmware(command)
                    except KeyboardInterrupt:
                        status('stopped', code=0)
                    except BaseException as error:  # noqa: BLE001 - reported to the app
                        traceback.print_exc()
                        status('failed', message=f'{type(error).__name__}: {error}')
            except KeyboardInterrupt:
                continue


if __name__ == '__main__':
    sys.exit(main())
